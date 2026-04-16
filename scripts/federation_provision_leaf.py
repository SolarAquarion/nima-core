#!/usr/bin/env python3
"""
Provision a new NIMA federation leaf node.

Run on the leaf machine. Walks through the preflight checks, key
generation, admission against the hub, and a first end-to-end sync test.

Usage:
    python3 scripts/federation_provision_leaf.py \
        --hub-url https://hub.example.ts.net \
        --node-id leaf-alice \
        --admission-token <token from hub admin> \
        [--key-path ~/.nima/federation/hub.key] \
        [--skip-preflight] \
        [--skip-sync-test]

Preflight steps:
    1. Hub reachable (HTTP GET on the base URL)
    2. Ollama running on http://localhost:11434
    3. nomic-embed-text model pulled

Admission:
    4. Load or create an Ed25519 keypair at --key-path (chmod 0600)
    5. POST /federation/admit with the keypair + admission token
    6. Save the returned JWT to <key-path>.jwt (chmod 0600)

Sync test (optional):
    7. POST /federation/ingest with a tiny probe memory
    8. POST /federation/retrieve and confirm the probe round-trips

Finally, print the env-vars the leaf operator should export to switch
their NIMA instance into `leaf` mode.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Optional

import httpx

from nima_core.federation.jwt import load_or_create_ed25519_keypair


# ── CLI arg parsing ─────────────────────────────────────────────────────

def _parse_args() -> argparse.Namespace:
    default_key_path = Path.home() / ".nima" / "federation" / "hub.key"
    parser = argparse.ArgumentParser(
        description="Provision a new NIMA federation leaf node.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--hub-url", required=True,
        help="Base URL of the federation hub (e.g., https://hub.example.ts.net).",
    )
    parser.add_argument(
        "--node-id", required=True,
        help="Stable leaf identifier — must match the node-id given to the hub admin.",
    )
    parser.add_argument(
        "--admission-token", default=None,
        help=(
            "Single-use admission token minted on the hub. Prefer "
            "--admission-token-file, stdin, or the interactive prompt "
            "— passing the token here leaks it into argv and shell "
            "history."
        ),
    )
    parser.add_argument(
        "--admission-token-file", type=Path, default=None,
        help=(
            "Path to a file containing the admission token (single line). "
            "Use '-' to read from stdin."
        ),
    )
    parser.add_argument(
        "--key-path", type=Path, default=default_key_path,
        help=f"Ed25519 keypair path (default: {default_key_path}).",
    )
    parser.add_argument(
        "--skip-preflight", action="store_true",
        help="Skip the Tailscale/Ollama/nomic preflight checks.",
    )
    parser.add_argument(
        "--skip-sync-test", action="store_true",
        help="Skip the post-admission ingest/retrieve round-trip.",
    )
    parser.add_argument(
        "--ollama-url", default=os.environ.get("NIMA_OLLAMA_BASE_URL", "http://localhost:11434"),
        help="Ollama base URL (env: NIMA_OLLAMA_BASE_URL, default: http://localhost:11434)",
    )
    return parser.parse_args()


# ── Pretty output helpers ───────────────────────────────────────────────

def _ok(msg: str) -> None:
    print(f"  [ok]   {msg}")


def _warn(msg: str) -> None:
    print(f"  [warn] {msg}", file=sys.stderr)


def _fail(msg: str) -> None:
    print(f"  [fail] {msg}", file=sys.stderr)


def _step(n: int, total: int, msg: str) -> None:
    print(f"\n[{n}/{total}] {msg}")


def _resolve_admission_token(args: argparse.Namespace) -> str:
    """Resolve the admission token from the user's chosen input path.

    Priority order:
      1. --admission-token (argv; discouraged, leaks into shell history)
      2. --admission-token-file (path, or '-' for stdin)
      3. interactive getpass() prompt when stdin is a TTY
    Raises SystemExit if none of the above yield a non-empty token.
    """
    if args.admission_token is not None:
        token = args.admission_token.strip()
        if not token:
            sys.exit("--admission-token was empty after stripping whitespace")
        return token
    if args.admission_token_file is not None:
        if str(args.admission_token_file) == "-":
            token = sys.stdin.readline().strip()
        else:
            try:
                token = (
                    Path(args.admission_token_file)
                    .read_text(encoding="utf-8")
                    .strip()
                )
            except OSError as exc:
                sys.exit(f"failed to read --admission-token-file: {exc}")
        if not token:
            sys.exit("admission-token-file is empty")
        return token
    if sys.stdin.isatty():
        token = getpass.getpass("Admission token: ").strip()
        if not token:
            sys.exit("admission token is required")
        return token
    # Non-interactive with no explicit input — give the operator a clear hint.
    sys.exit(
        "no admission token supplied. Pass --admission-token-file <path>, "
        "pipe it on stdin via --admission-token-file -, or run interactively "
        "to use the hidden prompt."
    )


# ── Preflight ──────────────────────────────────────────────────────────

def check_hub_reachable(hub_url: str) -> bool:
    try:
        resp = httpx.get(hub_url, timeout=5.0)
        # Any response (even 404) means we reached the host.
        _ok(f"hub reachable: {hub_url} -> HTTP {resp.status_code}")
        return True
    except httpx.ConnectError as exc:
        _fail(
            f"hub unreachable: {hub_url} — {exc}. "
            "Is Tailscale up? Is the hub process running?"
        )
        return False
    except Exception as exc:
        _fail(f"hub reachability check failed: {exc}")
        return False


def check_ollama(ollama_url: str) -> Optional[list]:
    try:
        resp = httpx.get(f"{ollama_url}/api/tags", timeout=5.0)
        resp.raise_for_status()
        tags = resp.json().get("models", [])
        _ok(f"ollama reachable: {len(tags)} model(s) loaded")
        return tags
    except Exception as exc:
        _fail(
            f"ollama not reachable at {ollama_url} — {exc}. "
            "Install from https://ollama.com and run `ollama serve`."
        )
        return None


def check_nomic_embed(tags: list) -> bool:
    for m in tags:
        name = m.get("name", "") if isinstance(m, dict) else ""
        if name.startswith("nomic-embed-text"):
            _ok(f"nomic-embed-text present: {name}")
            return True
    _fail(
        "nomic-embed-text model not pulled. "
        "Run: `ollama pull nomic-embed-text`"
    )
    return False


# ── Admission ──────────────────────────────────────────────────────────

def admit(
    hub_url: str, node_id: str, admission_token: str, pub_bytes: bytes
) -> Optional[dict]:
    pub_b64 = base64.b64encode(pub_bytes).decode()
    payload = {
        "node_id": node_id,
        "ed25519_public_key": pub_b64,
        "admission_token": admission_token,
    }
    try:
        resp = httpx.post(
            f"{hub_url}/federation/admit", json=payload, timeout=10.0
        )
        if resp.status_code != 200:
            _fail(f"/federation/admit -> HTTP {resp.status_code}: {resp.text}")
            return None
        data = resp.json()
        _ok(f"admitted: hub issued JWT (length={len(data.get('jwt', ''))})")
        return data
    except Exception as exc:
        _fail(f"/federation/admit failed: {exc}")
        return None


def save_jwt(jwt_token: str, key_path: Path) -> Path:
    """Atomically write the JWT to ``<key_path>.jwt`` with mode 0600.

    Writes to a temp file in the same directory, fchmod's it 0600
    before any data lands, fsyncs, and then os.replace()s it into
    place. That gives us three guarantees the prior in-place
    ``O_TRUNC`` path couldn't:

      1. No observer ever sees a partial / empty file during update.
      2. An existing ``.jwt`` with broader permissions is atomically
         replaced by a 0600 file instead of being truncated in place
         while keeping its old mode.
      3. Crash-safety: either the old file survives or the new file
         is fully on disk, never a truncated version of either.
    """
    jwt_path = key_path.with_suffix(".jwt")
    jwt_path.parent.mkdir(parents=True, exist_ok=True)

    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{jwt_path.name}.", dir=str(jwt_path.parent)
    )
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(jwt_token)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, jwt_path)  # atomic within the same filesystem
        # Belt-and-suspenders re-chmod: os.replace preserves dest inode
        # on some platforms but not the temp's mode in all scenarios.
        os.chmod(jwt_path, 0o600)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)

    _ok(f"JWT saved to {jwt_path} (mode 0600, atomic replace)")
    return jwt_path


# ── Sync test ──────────────────────────────────────────────────────────

def sync_test(hub_url: str, node_id: str, jwt_token: str) -> bool:
    # Capture `now` once so probe_text, memory_id_local, and created_at
    # stay consistent even if the clock ticks mid-function.
    now = int(time.time())
    probe_marker = uuid.uuid4().hex
    probe_text = (
        f"federation_provision probe from {node_id} at {now} "
        f"marker={probe_marker}"
    )
    headers = {"Authorization": f"Bearer {jwt_token}"}

    try:
        ingest_resp = httpx.post(
            f"{hub_url}/federation/ingest",
            json={
                "memory_id_local": now,
                "user_id": node_id,
                "namespace": node_id,
                "text": probe_text,
                "embedding_b64": "",
                "created_at": now,
            },
            headers=headers,
            timeout=10.0,
        )
        if ingest_resp.status_code != 200:
            _fail(
                f"/federation/ingest -> HTTP {ingest_resp.status_code}: "
                f"{ingest_resp.text}"
            )
            return False
        hub_id = ingest_resp.json().get("hub_memory_id")
        _ok(f"ingest ok: hub_memory_id={hub_id}")
    except Exception as exc:
        _fail(f"/federation/ingest failed: {exc}")
        return False

    try:
        retrieve_resp = httpx.post(
            f"{hub_url}/federation/retrieve",
            json={"query": probe_text, "top_k": 5},
            headers=headers,
            timeout=10.0,
        )
        if retrieve_resp.status_code != 200:
            _fail(
                f"/federation/retrieve -> HTTP {retrieve_resp.status_code}: "
                f"{retrieve_resp.text}"
            )
            return False
        results = retrieve_resp.json().get("results", [])
        # The current hub /retrieve endpoint returns an arbitrary LIMIT ?
        # over the caller's namespaces and ignores req.query (see
        # nima_core/federation/hub_endpoints.py — PR6 wires it into the
        # full RRFRetriever). So we match on a unique UUID marker
        # embedded in the probe text rather than trusting the ranking.
        if any(probe_marker in (r.get("text") or "") for r in results):
            _ok(
                f"retrieve ok: probe memory round-tripped via marker "
                f"({len(results)} results)"
            )
            return True
        _warn(
            "retrieve did not surface the probe marker — the hub's /retrieve "
            "ignores the query string in v1 and returns an arbitrary slice, "
            "so this warning is expected when the leaf has enough existing "
            "memories to crowd out the probe. Ingest side reported success."
        )
        return True
    except Exception as exc:
        _fail(f"/federation/retrieve failed: {exc}")
        return False


# ── Entry point ────────────────────────────────────────────────────────

def main() -> int:
    args = _parse_args()
    admission_token = _resolve_admission_token(args)

    # Derive total from the enabled phases so the progress counter stays
    # consistent across any combination of --skip-preflight and
    # --skip-sync-test. Phases: 3 preflight + 1 keygen + 1 admit + 1
    # save-jwt + 1 sync-test.
    total = (
        (3 if not args.skip_preflight else 0)
        + 3  # keygen, admit, save JWT
        + (1 if not args.skip_sync_test else 0)
    )
    step = 0

    # Preflight
    if not args.skip_preflight:
        step += 1
        _step(step, total, "Checking hub reachability")
        if not check_hub_reachable(args.hub_url):
            return 1

        step += 1
        _step(step, total, "Checking Ollama")
        tags = check_ollama(args.ollama_url)
        if tags is None:
            return 1

        step += 1
        _step(step, total, "Checking nomic-embed-text model")
        if not check_nomic_embed(tags):
            return 1

    # Key generation
    step += 1
    _step(step, total, f"Ensuring keypair at {args.key_path}")
    priv_bytes, pub_bytes = load_or_create_ed25519_keypair(args.key_path)
    _ok(
        f"keypair ready: pub_key={base64.b64encode(pub_bytes).decode()[:16]}..."
    )

    # Admission
    step += 1
    _step(step, total, "Admitting to hub")
    admit_resp = admit(args.hub_url, args.node_id, admission_token, pub_bytes)
    if admit_resp is None:
        return 1

    # Save JWT
    step += 1
    _step(step, total, "Saving JWT")
    jwt_path = save_jwt(admit_resp["jwt"], args.key_path)

    # Sync test
    if not args.skip_sync_test:
        step += 1
        _step(step, total, "First sync round-trip")
        if not sync_test(args.hub_url, args.node_id, admit_resp["jwt"]):
            _warn("sync test did not fully pass — admission still completed.")

    # Summary
    print("\n" + "=" * 60)
    print("PROVISIONING COMPLETE")
    print("=" * 60)
    print(
        "\nExport these environment variables to run this process as a leaf:\n\n"
        f"  export NIMA_FEDERATION_ROLE=leaf\n"
        f"  export NIMA_FEDERATION_HUB_URL={args.hub_url}\n"
        f"  export NIMA_FEDERATION_NODE_ID={args.node_id}\n"
        f"  export NIMA_FEDERATION_KEY_PATH={args.key_path}\n"
        f"\nJWT written to: {jwt_path}\n"
        "(The sync daemon reads this path on startup; rotate via "
        "/federation/token/refresh.)\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
