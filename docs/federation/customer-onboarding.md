# NIMA Federation — Customer Onboarding Runbook

End-to-end checklist for bringing a new leaf node into an existing
NIMA federation. Intended for the operator running the leaf machine.
Assumes the hub is already running and reachable over Tailscale.

---

## Prerequisites

On the leaf machine:

- Python 3.11+ with the `nima_core` package installed (`pip install -e .`
  from a checkout, or the equivalent wheel from your internal registry).
- [Ollama](https://ollama.com) installed and running, with the
  `nomic-embed-text` model pulled:
  ```bash
  ollama pull nomic-embed-text
  ollama serve &
  ```
- [Tailscale](https://tailscale.com) up and authenticated on the same
  tailnet as the hub.
- Network reachability to the hub base URL (try `curl <hub-url>`).

On the hub machine:

- An admin shell with `python3 scripts/federation_mint_admission_token.py`
  available (shipped in this repo).

---

## Step 1 — Agree on a leaf identifier

Pick a stable, human-readable `node_id` for the new leaf
(e.g., `leaf-alice`, `leaf-ops-box`). This is the identity every
memory pushed by this leaf will carry in its `origin_node` field, so
it should not change after provisioning.

Hub admin and leaf operator must use the same string.

---

## Step 2 — Hub admin mints an admission token

On the hub machine:

```bash
python3 scripts/federation_mint_admission_token.py \
  --node-id leaf-alice \
  --ttl 3600
```

The token is printed to stdout. It is single-use, expires after the
TTL (default 1 hour), and is persisted in the hub's `admission_tokens`
SQLite table so the running hub server can consume it.

**Share the token with the leaf operator over a secure channel**
(Signal, 1Password shared item, encrypted email). Do not paste into a
shared terminal or chat where it lands in history.

---

## Step 3 — Leaf operator runs the provisioning script

On the leaf machine:

```bash
python3 scripts/federation_provision_leaf.py \
  --hub-url https://hub.example.ts.net \
  --node-id leaf-alice \
  --admission-token-file -   # or: --admission-token-file /tmp/tok
```

When `--admission-token-file -` is used, the script reads the token
from stdin; interactively it will also accept a hidden `getpass`
prompt. Avoid passing `--admission-token <token>` directly on the
command line — it leaks into shell history.

The script walks through seven phases:

1. **Hub reachability** — plain HTTP GET on the base URL.
2. **Ollama** — `GET /api/tags` on `http://localhost:11434`.
3. **nomic-embed-text model** — verified present in the tag list.
4. **Keypair** — Ed25519 private/public bytes created at
   `~/.nima/federation/hub.key` with chmod 0600.
5. **Admission** — `POST /federation/admit` with the public key +
   admission token; hub returns a signed JWT.
6. **JWT storage** — saved to `~/.nima/federation/hub.jwt` via
   atomic tempfile + `os.replace` so broad perms never exist.
7. **First sync round-trip** — pushes a probe memory tagged with a
   UUID marker, then calls `/federation/retrieve` to confirm it
   lands on the hub.

Each step prints `[ok]` / `[warn]` / `[fail]` lines so failures are
obvious.

---

## Step 4 — Export env vars and start the leaf

The script's final output prints the env vars the leaf needs:

```bash
export NIMA_FEDERATION_ROLE=leaf
export NIMA_FEDERATION_HUB_URL=https://hub.example.ts.net
export NIMA_FEDERATION_NODE_ID=leaf-alice
export NIMA_FEDERATION_KEY_PATH=/home/alice/.nima/federation/hub.key
```

Start the leaf's NIMA API process. The lifespan manager reads
`NIMA_FEDERATION_ROLE=leaf` and starts the sync daemon
automatically — you should see these log lines within one sync
interval:

```text
NIMA startup: federation sync daemon started
[sync_daemon] push: 0 pending rows
[sync_daemon] pull: no new memories beyond cursor 0
```

---

## Step 5 — Verify with hub metrics

On any machine with a valid leaf JWT:

```bash
curl -H "Authorization: Bearer $(cat ~/.nima/federation/hub.jwt)" \
  https://hub.example.ts.net/federation/metrics
```

Expected payload shape:

```json
{
  "federation_hub_rows_by_origin": {"leaf-alice": 42, "leaf-bob": 158, "<local>": 3},
  "federation_retrieve_latency_ms": {
    "samples": 12, "p50_ms": 8.1, "p95_ms": 24.5, "max_ms": 41.2
  },
  "federation_auth_failures_total": {"invalid": 2}
}
```

`federation_hub_rows_by_origin` is the total non-ghost row count on
the hub grouped by the leaf that pushed them. Rows ingested directly
on the hub itself (not via `/federation/ingest`) roll up under
`"<local>"`. The operator signal: scrape twice, a few minutes apart,
and compare. A leaf that's actively writing should see its entry
grow between scrapes; a leaf that's flat across scrapes is either
idle or its local sync daemon has stopped pushing — in the latter
case check the leaf process logs for push errors or
`federation_auth_failures_total` climbing on the hub side.

Backlog *pending on the leaf itself* is not visible from the hub —
that state lives on the leaf, and you'd check it with a local SQL
query against its `memory_nodes` table filtered on
`federation_sync_status='pending'`.

---

## Step 6 — Sanity check: local write → hub visibility

On the leaf, write a memory via the usual API. Within one
`NIMA_FEDERATION_SYNC_INTERVAL_SECS` window (default 10 s), the row
should appear on the hub:

```bash
# On the hub machine:
sqlite3 ~/.nima/memory/nima.db \
  "SELECT origin_node, text FROM memory_nodes WHERE origin_node='leaf-alice' ORDER BY id DESC LIMIT 5"
```

---

## Step 7 — Optional: tune dedup and narrative on the hub

Both features are on by default with sensible thresholds. The
operator only needs to touch these env vars on the hub if dogfood
feedback asks for different behavior.

### Dedup knobs (PR #272)

| Env var | Default | Effect |
|---|---|---|
| `NIMA_FEDERATION_DEDUP_ENABLED` | `1` (on) | Kill switch. Set to `0` to disable read-path collapse entirely; `/retrieve` returns all ranked rows without merging. |
| `NIMA_FEDERATION_DEDUP_COSINE_THRESHOLD` | `0.92` | Cosine similarity at or above which two rows collapse. Raise to be stricter, lower to be more aggressive. |
| `NIMA_FEDERATION_DEDUP_WINDOW_MULTIPLIER` | `2` | How many extra rows to fetch per request (`fetch_k = top_k * multiplier`, clamped to 100) so the post-collapse trim can still return `top_k` results under heavy collision. |

All three are read per-request through `nima_core.config` — a hub
process picks up env changes on restart only.

### Narrative endpoint (PR #273)

```bash
curl -X POST \
  -H "Authorization: Bearer $(cat ~/.nima/federation/hub.jwt)" \
  -H "Content-Type: application/json" \
  -d '{"window_days": 7, "query": ""}' \
  https://hub.example.ts.net/federation/narrative
```

`window_days` is clamped to `[1, 90]`; pathological values clamp
silently. An empty `query` yields a recency slice (newest 500 rows
in the window); a non-empty `query` runs the hub RRF retriever and
filters to rows within the window. The response carries a
`NarrativeArc` with `beats`, `beats_by_origin` (per-leaf counts),
and a `federation_status` field that the caller uses to detect
degraded paths without differentiating HTTP codes.

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `hub unreachable: ...` | Tailscale down or hub process not running | `tailscale status` / restart hub |
| `ollama not reachable` | Ollama daemon not started | `ollama serve` |
| `nomic-embed-text not pulled` | Model missing | `ollama pull nomic-embed-text` |
| `/admit → HTTP 403 "Invalid or expired admission token"` | Token TTL elapsed or already consumed | Mint a new one |
| `/admit → HTTP 403 "Node ID mismatch"` | Hub and leaf disagree on `node_id` | Reissue the token with the correct `--node-id` |
| Leaf writes never reach hub | `NIMA_FEDERATION_ROLE` not `leaf`, or JWT path wrong | Check env vars and `ls -la ~/.nima/federation/hub.jwt` |
| `federation_auth_failures_total{expired}` climbing on the hub | Leaf JWT aged out without refresh | Sync daemon auto-refreshes via `/token/refresh` on 401 — check leaf logs for refresh errors |

---

## See also

- [`rollback.md`](./rollback.md) — detaching a leaf and preserving
  its local data as a standalone backup.
- [`../FEDERATION_RFC.md`](../FEDERATION_RFC.md) — full architecture.
