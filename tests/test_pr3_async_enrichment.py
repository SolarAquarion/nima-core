"""Tests for PR3: async enrichment split.

PR3 moves embedding generation onto the critical /memorize path
(so a newly-written memory is immediately vec-searchable) while
keeping LLM extraction asynchronous via a background worker.

These tests exercise:
- Sync embedding at write time (the core UX change for the Claude
  Desktop customer, whose nima_memorize → nima_recall cycle can
  happen in the same turn).
- Lifespan's ollama dependency check + its NIMA_REQUIRE_OLLAMA=0
  escape hatch.
- Enrichment worker tunables.

Any test that requires a live Ollama server is guarded with
`skipif(not is_ollama_available)` so the suite still runs on CI
boxes that don't have a local model server.
"""

from __future__ import annotations

from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from nima_core.api.server import (
    _ENRICHMENT_WORKER_BATCH_SIZE,
    _ENRICHMENT_WORKER_INTERVAL,
    _embed_nodes_sync,
    app,
)
from nima_core.config import NIMA_DB_PATH
from nima_core.embeddings import is_ollama_available
from nima_core.storage.unified_db import get_unified_conn


OLLAMA_UP = is_ollama_available()
NEEDS_OLLAMA = pytest.mark.skipif(
    not OLLAMA_UP,
    reason="ollama + nomic-embed-text must be running locally",
)

# Test namespace — kept distinct so cleanup can target only our rows.
PR3_NS = "pr3-enrichment-test"


@pytest.fixture
def cleanup_pr3_rows() -> Iterator[None]:
    """Drop any pr3-test rows before and after each test."""
    def _cleanup():
        # Use get_unified_conn so vec0 is loaded and we can clean
        # orphaned `memories_vec` rows. The vec0 virtual table has
        # no foreign-key relationship with memory_nodes, so a bare
        # DELETE on memory_nodes leaves vector rows behind — those
        # would cause stale-embedding hits on subsequent runs when
        # SQLite reuses a freed memory_id (coderabbit PR #257
        # minor).
        from nima_core.storage.unified_db import get_unified_conn
        conn = get_unified_conn(str(NIMA_DB_PATH))
        try:
            # Collect the ids we're about to delete so we can also
            # drop their vec0 rows.
            rows = conn.execute(
                "SELECT id FROM memory_nodes WHERE namespace = ?",
                (PR3_NS,),
            ).fetchall()
            ids = [row[0] for row in rows]
            if ids:
                placeholders = ",".join("?" * len(ids))
                try:
                    conn.execute(
                        f"DELETE FROM memories_vec WHERE memory_id IN ({placeholders})",
                        ids,
                    )
                except Exception:
                    # memories_vec may not exist on very fresh installs — non-fatal.
                    pass
                # Delete non-cascade FK dependents before memory_nodes
                try:
                    conn.execute(
                        f"DELETE FROM memory_edges WHERE source_id IN ({placeholders}) OR target_id IN ({placeholders})",
                        ids + ids,
                    )
                except Exception:
                    pass
                try:
                    conn.execute(
                        f"DELETE FROM bayes_scores WHERE node_id IN ({placeholders})",
                        ids,
                    )
                except Exception:
                    pass
                try:
                    conn.execute(
                        f"DELETE FROM recent_recalls WHERE memory_id IN ({placeholders})",
                        ids,
                    )
                except Exception:
                    pass
                try:
                    conn.execute(
                        f"DELETE FROM memory_turns WHERE input_node_id IN ({placeholders})"
                        f" OR contemplation_node_id IN ({placeholders})"
                        f" OR output_node_id IN ({placeholders})",
                        ids + ids + ids,
                    )
                except Exception:
                    pass
            conn.execute(
                "DELETE FROM memory_nodes WHERE namespace = ?",
                (PR3_NS,),
            )
            conn.commit()
        finally:
            conn.close()
    _cleanup()
    yield
    _cleanup()


def test_store_turn_honors_message_who_for_assistant_row(
    cleanup_pr3_rows: None,
) -> None:
    """Assistant rows must adopt the message-level `who` the plugin
    stamps (post-PR #355). Pre-fix this column was hardcoded to
    'self' regardless of what the request carried, so a subagent
    `who="korben"` payload still landed as `who="self"` and drift
    accumulated turn-by-turn until the operator re-ran the
    canonicalize backfill. Mirrors the input side, which has always
    honored `last_user.who`.
    """
    with TestClient(app) as client:
        r = client.post(
            "/memorize",
            json={
                "messages": [
                    {"role": "user", "content": "who-attribution probe — user side", "who": "david"},
                    {"role": "assistant", "content": "who-attribution probe — assistant side", "who": "korben"},
                ],
                "userId": PR3_NS,
                "sessionKey": "agent:korben:probe",
            },
        )
    assert r.status_code == 200
    memory_id = r.json()["memory_id"]
    assert memory_id is not None

    # Join by turn_id rather than assuming memory_id+1 for the output
    # row. SQLite reuses freed rowids and triggers/extra inserts could
    # land between the input and output writes; turn_id is the stable
    # linkage `_store_turn` writes for both layers in the same call.
    raw = get_unified_conn(str(NIMA_DB_PATH))
    try:
        turn_id_row = raw.execute(
            "SELECT turn_id FROM memory_nodes WHERE id = ?",
            (memory_id,),
        ).fetchone()
        assert turn_id_row and turn_id_row[0], "input row should have turn_id"
        rows = raw.execute(
            "SELECT layer, who FROM memory_nodes WHERE turn_id = ?",
            (turn_id_row[0],),
        ).fetchall()
    finally:
        raw.close()
    rows_by_layer = {layer: who for layer, who in rows}
    assert rows_by_layer.get("input") == "david", (
        f"user row should preserve who=david, got {rows_by_layer}"
    )
    assert rows_by_layer.get("output") == "korben", (
        f"assistant row should preserve who=korben (the plugin-stamped "
        f"slot), got {rows_by_layer}"
    )


def test_store_turn_promotes_to_pending_on_leaf(
    cleanup_pr3_rows: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On a leaf-role install with a configured hub, `_store_turn` must
    write rows with federation_sync_status='pending' so sync_daemon
    picks them up.

    Pre-fix the INSERT relied on the column DEFAULT of 'local' and
    nothing promoted rows to 'pending', so sync_daemon's
    `WHERE federation_sync_status='pending'` query was always empty
    and every fresh conversation turn stayed leaf-local forever.
    """
    from nima_core.api import server as srv
    monkeypatch.setattr(srv, "NIMA_FEDERATION_ROLE", "leaf")
    monkeypatch.setattr(srv, "NIMA_FEDERATION_HUB_URL", "http://hub.example:8766")

    with TestClient(app) as client:
        r = client.post(
            "/memorize",
            json={
                "messages": [
                    {"role": "user", "content": "leaf-promotion probe", "who": "david"},
                    {"role": "assistant", "content": "leaf-promotion ack", "who": "lilu"},
                ],
                "userId": PR3_NS,
                "sessionKey": "agent:main:leaf-probe",
            },
        )
    assert r.status_code == 200
    memory_id = r.json()["memory_id"]
    assert memory_id is not None

    raw = get_unified_conn(str(NIMA_DB_PATH))
    try:
        turn_id = raw.execute(
            "SELECT turn_id FROM memory_nodes WHERE id = ?", (memory_id,)
        ).fetchone()[0]
        rows = raw.execute(
            "SELECT layer, federation_sync_status FROM memory_nodes WHERE turn_id = ?",
            (turn_id,),
        ).fetchall()
    finally:
        raw.close()
    by_layer = dict(rows)
    # The TestClient lifespan starts sync_daemon, which immediately
    # attempts to push pending rows. Against the unreachable test hub
    # those pushes 5xx and the row transitions 'pending' → 'failed'.
    # Either is a valid post-promotion state — what we're locking
    # against is the pre-fix bug where the row stayed 'local' (i.e.
    # never got picked up by sync_daemon at all).
    promoted = {"pending", "failed"}
    assert by_layer.get("input") in promoted, (
        f"leaf-role input row must promote out of 'local' (pending or failed), "
        f"got {by_layer!r}"
    )
    assert by_layer.get("output") in promoted, (
        f"leaf-role output row must promote out of 'local' (pending or failed), "
        f"got {by_layer!r}"
    )
    assert "local" not in by_layer.values(), (
        f"no row should remain 'local' on a leaf-role install with a "
        f"hub URL configured — got {by_layer!r}"
    )


def test_store_turn_keeps_local_when_no_federation(
    cleanup_pr3_rows: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Standalone install (or hub role) must NOT promote rows. Pending
    rows on a host without a hub URL would queue forever and confuse
    the federation gauges. Locks the gate so the leaf-only promotion
    in _store_turn doesn't drift into firing on every install.
    """
    from nima_core.api import server as srv
    # Three negative scenarios — none should produce 'pending' rows.
    # The third (leaf + whitespace-only hub URL) regresses the bare-
    # truthy bug coderabbit flagged: pre-fix, "   " counted as truthy
    # so rows queued as 'pending' against an unreachable destination.
    for role, hub_url in [
        ("hub", "http://hub.example:8766"),
        ("leaf", ""),
        ("leaf", "   "),
    ]:
        monkeypatch.setattr(srv, "NIMA_FEDERATION_ROLE", role)
        monkeypatch.setattr(srv, "NIMA_FEDERATION_HUB_URL", hub_url)
        with TestClient(app) as client:
            r = client.post(
                "/memorize",
                json={
                    "messages": [
                        {"role": "user", "content": f"no-fed probe {role}/{hub_url!r}", "who": "david"},
                    ],
                    "userId": PR3_NS,
                    "sessionKey": f"agent:main:no-fed-{role}",
                },
            )
        assert r.status_code == 200
        memory_id = r.json()["memory_id"]
        assert memory_id is not None
        raw = get_unified_conn(str(NIMA_DB_PATH))
        try:
            status = raw.execute(
                "SELECT federation_sync_status FROM memory_nodes WHERE id = ?",
                (memory_id,),
            ).fetchone()[0]
        finally:
            raw.close()
        assert status == "local", (
            f"role={role!r} hub_url={hub_url!r} should keep status='local', "
            f"got {status!r}"
        )


@NEEDS_OLLAMA
def test_embedding_present_synchronously_after_memorize(
    cleanup_pr3_rows: None,
) -> None:
    """The main PR3 promise: /memorize returns with the embedding
    already persisted to memory_nodes AND memories_vec, so the very
    next /retrieve call can hit it via vec search without waiting
    for a background task to drain."""
    with TestClient(app) as client:
        r = client.post(
            "/memorize",
            json={
                "messages": [{
                    "role": "user",
                    "content": "PR3 sync-embedding sentinel — this text should be immediately vec-searchable",
                    "who": "pr3-test",
                }],
                "userId": PR3_NS,
            },
        )
    assert r.status_code == 200
    body = r.json()
    memory_id = body["memory_id"]
    assert memory_id is not None, "memory_id must be returned"

    # 1. memory_nodes.embedding is populated (3072 bytes = 768 float32)
    # Use get_unified_conn (sqlean) not raw sqlite3.connect — after other tests
    # have written sqlite_vec shadow pages, stdlib sqlite3 misreads the file.
    raw = get_unified_conn(str(NIMA_DB_PATH))
    try:
        row = raw.execute(
            "SELECT embedding IS NOT NULL, length(embedding) "
            "FROM memory_nodes WHERE id = ?",
            (memory_id,),
        ).fetchone()
    finally:
        raw.close()
    assert row[0] == 1, "embedding column must be populated synchronously"
    assert row[1] == 768 * 4, f"expected 3072-byte blob, got {row[1]}"

    # 2. memories_vec has the row (requires sqlite-vec / unified conn)
    conn = get_unified_conn(str(NIMA_DB_PATH))
    try:
        hit = conn.execute(
            "SELECT 1 FROM memories_vec WHERE memory_id = ?",
            (memory_id,),
        ).fetchone()
    finally:
        conn.close()
    assert hit is not None, "memories_vec row must be present synchronously"


@NEEDS_OLLAMA
def test_lifespan_passes_when_ollama_is_available() -> None:
    """With ollama up (the common case) lifespan runs cleanly."""
    with TestClient(app) as client:
        r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_lifespan_skips_check_with_opt_out_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """NIMA_REQUIRE_OLLAMA=0 must let the app start even when
    ollama is unavailable. Used by CI environments that don't
    have a model server and by tests that mock the embedding path."""
    monkeypatch.setenv("NIMA_REQUIRE_OLLAMA", "0")
    # Even when we stub ollama to "unavailable", startup proceeds.
    monkeypatch.setattr(
        "nima_core.embeddings.is_ollama_available",
        lambda: False,
    )
    with TestClient(app) as client:
        r = client.get("/health")
    assert r.status_code == 200


def test_enrichment_worker_tunables_are_positive_defaults() -> None:
    """Sanity check on the module-level wiring. The env-var-driven
    constants must be positive integers after import.

    Renamed from `test_enrichment_worker_tunables_respected_from_env`
    per coderabbit PR #257 minor — the original name promised to
    verify env-driven behavior but the body only asserted positivity.
    The broader env-parsing contract is tested directly in
    `test_safe_env_int_*` below.
    """
    assert _ENRICHMENT_WORKER_INTERVAL > 0
    assert _ENRICHMENT_WORKER_BATCH_SIZE > 0


def test_safe_env_int_falls_back_on_invalid_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_safe_env_int` must never crash on a malformed env value;
    it should log a warning and return the caller's default.

    PR #257 review (sourcery bug_risk): a bare `int()` cast at
    import time would crash the server with ValueError for any
    non-numeric env value like 'fast' or '60s'. The helper
    wraps the cast so misconfiguration produces a log warning,
    not a hard startup failure.
    """
    from nima_core.api.server import _safe_env_int

    monkeypatch.setenv("NIMA_TEST_BAD_INT_VALUE", "not-a-number")
    assert _safe_env_int("NIMA_TEST_BAD_INT_VALUE", 99) == 99

    monkeypatch.setenv("NIMA_TEST_BAD_INT_VALUE", "60s")
    assert _safe_env_int("NIMA_TEST_BAD_INT_VALUE", 42) == 42


def test_safe_env_int_uses_default_when_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nima_core.api.server import _safe_env_int
    monkeypatch.delenv("NIMA_TEST_ABSENT", raising=False)
    assert _safe_env_int("NIMA_TEST_ABSENT", 7) == 7


def test_safe_env_int_parses_valid_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nima_core.api.server import _safe_env_int
    monkeypatch.setenv("NIMA_TEST_VALID", "120")
    assert _safe_env_int("NIMA_TEST_VALID", 60) == 120


@pytest.mark.asyncio
async def test_embed_nodes_sync_is_noop_on_empty_input() -> None:
    """_embed_nodes_sync is called with [None, None] when both
    input and output texts are empty. It should return cleanly
    without hitting ollama."""
    # All-None input → no work, no error, no network call
    await _embed_nodes_sync([None, None])
    # (If this reaches the network, the test would hang or fail.)


@pytest.mark.asyncio
async def test_embed_nodes_sync_soft_fails_on_ollama_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If embed_batch raises (ollama unreachable mid-write), the
    function must log and return without propagating — the
    background enrichment worker retries later."""
    import nima_core.api.server as api_server

    def _boom(texts):  # noqa: ARG001
        raise RuntimeError("simulated ollama outage")

    monkeypatch.setattr("nima_core.embeddings.embed_batch", _boom)
    # Nothing should raise. Nothing should persist either, but
    # that's fine — the point is the write path stays up.
    await api_server._embed_nodes_sync([(999_999, "simulated-failure test text")])


@pytest.mark.asyncio
async def test_embed_nodes_sync_filters_none_nodes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #257 review (sourcery testing): `_embed_nodes_sync` is
    called from `_store_turn` with mixed lists like
    `[None, (id, text)]` and `[(id, text), None]`. Verify None
    entries are filtered and `embed_batch` sees only the
    non-None texts."""
    import nima_core.api.server as api_server

    captured_batches: list = []

    def fake_batch(texts):
        captured_batches.append(list(texts))
        return [[0.1] * 768 for _ in texts]

    monkeypatch.setattr("nima_core.embeddings.embed_batch", fake_batch)

    # Stub out the persist path so we don't write to the real DB
    async def fake_persist(*args, **kwargs):  # noqa: ARG001
        return

    async def captured_to_thread(fn, *args, **kwargs):
        # embed_batch path — call the real fake
        if fn is fake_batch:
            return fn(*args, **kwargs)
        # persist path — no-op
        return None

    monkeypatch.setattr("asyncio.to_thread", captured_to_thread)

    # Call with leading None
    await api_server._embed_nodes_sync([None, (42, "leading-none-text")])
    # Call with trailing None
    await api_server._embed_nodes_sync([(43, "trailing-none-text"), None])

    assert captured_batches == [
        ["leading-none-text"],
        ["trailing-none-text"],
    ], f"embed_batch saw unexpected texts: {captured_batches}"


@pytest.mark.asyncio
async def test_embed_nodes_sync_drops_batch_on_cardinality_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR #257 review (coderabbit major): if `embed_batch` returns
    fewer (or more) vectors than input texts, `_embed_nodes_sync`
    must drop the entire batch rather than silently half-persist.
    The background worker's `embedding IS NULL` scan will pick
    the rows back up on the next pass.
    """
    import nima_core.api.server as api_server

    persist_called = False

    async def captured_to_thread(fn, *args, **kwargs):
        nonlocal persist_called
        # Return a short response — 1 vector for 2 texts
        if getattr(fn, "__name__", "") == "embed_batch" or "embed" in repr(fn):
            return [[0.1] * 768]  # only 1 vector
        # Anything else would be the persist path — must not be called
        persist_called = True
        return None

    monkeypatch.setattr(
        "nima_core.embeddings.embed_batch",
        lambda texts: [[0.1] * 768],  # deliberately short
    )
    monkeypatch.setattr("asyncio.to_thread", captured_to_thread)

    await api_server._embed_nodes_sync([
        (1, "first text"),
        (2, "second text"),
    ])
    # Persist must NOT have been called — the batch was dropped
    assert not persist_called, (
        "_embed_nodes_sync should have dropped the batch on "
        "cardinality mismatch, but _persist ran anyway"
    )
