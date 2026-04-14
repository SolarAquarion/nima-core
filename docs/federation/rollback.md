# NIMA Federation — Leaf Rollback / Detach

How to remove a leaf node from a federation and preserve its local
data as a standalone backup that still works as a solo NIMA instance.

This is the counterpart to
[`customer-onboarding.md`](./customer-onboarding.md). Use it when:

- A leaf is being decommissioned.
- A leaf operator is leaving the team and you want their local copy
  to survive as an archival standalone instance.
- You need to sever federation cleanly before investigating a
  suspected key compromise on one leaf.

The goal is to leave the leaf in a state where it can keep serving
its own queries against its own memory, and to stop it from ever
pushing to or pulling from the hub again.

---

## Two separate things to do

A clean rollback has a hub-side step and a leaf-side step. You can
do them in either order; doing the hub-side revoke first is
slightly safer because it prevents any further writes from the
leaf even if you mistype something on the leaf side.

| Side | Action | Effect |
|---|---|---|
| Hub | Revoke the leaf's node_id | Future JWTs from that leaf are rejected; existing JWTs continue to work until they expire (max 1h). |
| Leaf | Switch off federation env vars and stop the sync daemon | Leaf no longer pushes or pulls. Local memory and query paths are unaffected. |
| Leaf | Back up `~/.nima/memory/nima.db` | Archival copy usable as a standalone instance. |

---

## Step 1 — Hub admin revokes the leaf

On the hub, call `/federation/revoke` with an admin JWT. The admin
node_id is whatever you configured as `NIMA_FEDERATION_ADMIN_NODE_ID`
on the hub (default `nima-hub-admin`).

```bash
curl -X POST \
  -H "Authorization: Bearer $ADMIN_JWT" \
  -H "Content-Type: application/json" \
  -d '{"node_id": "leaf-alice"}' \
  https://hub.example.ts.net/federation/revoke
```

The revocation is persisted in the `admission_keys` table with
`status='revoked'` and loaded into the hub's in-memory revocation
list on every startup
(`_load_revocations_from_db()` in `hub_endpoints.py`). Revoked node
IDs stay in the list for 30 days to prevent accidental re-admission
under the same name.

**Existing JWTs issued to that leaf are still signature-valid**
until their `exp` claim — the max window is 1 hour. If you need an
immediate kill, also rotate the hub's signing keypair (§4 below).

### Disabling dedup or narrative independently

Neither the dedup collapse (PR #272) nor the `/federation/narrative`
endpoint (PR #273) requires a full rollback to turn off, but the
mechanisms differ.

- **Dedup has a dedicated kill switch.** Set
  `NIMA_FEDERATION_DEDUP_ENABLED=0` on the hub process and restart.
  `/federation/retrieve` still runs; it just returns ranked results
  without collapsing near-duplicates. Use this if a misconfigured
  threshold is dropping rows you need.
- **Narrative has no dedicated kill switch** because the endpoint
  is pull-only — no caller, no cost. The operational kill switch
  is "don't call it." If the synthesizer is actively misbehaving
  you can either gate the caller upstream or force the
  `hub-degraded` path by stopping ollama on the hub; `/retrieve`
  stays unaffected either way.

---

## Step 2 — Leaf operator stops federation locally

On the leaf machine:

```bash
# 1. Stop the NIMA API process that runs the sync daemon.
# (systemctl stop, launchctl unload, kill <pid> — whatever you use.)

# 2. Remove / unexport the federation env vars so a restart doesn't
#    rejoin. The sync daemon gates on these and becomes a no-op when
#    NIMA_FEDERATION_ROLE is not set to "leaf".
unset NIMA_FEDERATION_ROLE
unset NIMA_FEDERATION_HUB_URL
unset NIMA_FEDERATION_NODE_ID
unset NIMA_FEDERATION_KEY_PATH

# If they're in a systemd unit file / launchd plist / shell rc,
# delete or comment out those lines too.
```

Restart the NIMA process. On boot you should see:

```text
NIMA startup: federation sync daemon NOT started (NIMA_FEDERATION_ROLE != 'leaf')
```

The leaf now serves queries against its local `memory_nodes` table
exactly as a solo install would. Memories previously pulled from the
hub (with non-null `origin_node`) remain in place and are still
queryable — we don't garbage-collect them.

---

## Step 3 — Archive the standalone backup

Use SQLite's online backup API so the copy is consistent even if the
NIMA process is still running (it uses the same pattern as
`scripts/migrate_drop_orphan_cortical_columns.py`):

```bash
python3 - <<'PY'
import sqlite3, os
src = sqlite3.connect(os.path.expanduser("~/.nima/memory/nima.db"))
try:
    dst = sqlite3.connect("/archive/leaf-alice-2026-04-14.db")
    try:
        src.backup(dst)
    finally:
        dst.close()
finally:
    src.close()
print("Backup complete.")
PY
```

The result is a drop-in replacement: you can restore it to any NIMA
install by setting `NIMA_DB_PATH=/archive/leaf-alice-2026-04-14.db`
before startup. No federation env vars means the restored instance
runs as a standalone.

**Do not back up the keypair** (`~/.nima/federation/hub.key`) unless
you specifically need it for audit / forensics — the leaf's JWT is
invalidated by the hub-side revoke and the private key has no
standalone use.

---

## Step 4 — (Optional) Hub signing key rotation

If you suspect the leaf's machine was compromised and an attacker
may have captured an un-expired JWT, rotate the hub's Ed25519
signing keypair so every outstanding JWT from any leaf becomes
invalid immediately:

```bash
# On the hub:
mv ~/.nima/federation/hub.key ~/.nima/federation/hub.key.old-$(date +%Y%m%d)
mv ~/.nima/federation/hub.key.pub ~/.nima/federation/hub.key.pub.old-$(date +%Y%m%d)

# Restart the hub. load_or_create_ed25519_keypair() will mint a
# fresh keypair on startup.
```

Every other leaf now needs to re-admit because their JWTs verify
against the old public key. This is a heavy hammer; use it only when
the normal revoke+expire window is too slow.

---

## Step 5 — Verify the detach stuck

On the hub:

```bash
# leaf-alice's hub row count should stop growing across scrapes.
curl -H "Authorization: Bearer $SCRAPER_JWT" \
  https://hub.example.ts.net/federation/metrics | jq .federation_hub_rows_by_origin
```

The `leaf-alice` entry should stay FLAT over successive scrapes (its
daemon is no longer pushing). If it keeps growing, the leaf is still
somehow writing to the hub — double-check Step 2 on the leaf side.
`federation_auth_failures_total` may briefly climb under `{invalid}`
or `{revoked}` if a stale client is still trying to connect; that's
expected and the counter is bounded.

On the leaf:

```bash
# Confirm no sync-daemon traces in recent logs.
journalctl -u nima --since "10 minutes ago" | grep -i sync_daemon || echo "clean"
```

---

## What this does NOT do

- **It does not delete the leaf's rows from the hub.** Rows the leaf
  previously pushed (`origin_node='leaf-alice'`) remain on the hub
  and are still served to other leaves via `/federation/retrieve`.
  If you need them removed, run
  `DELETE FROM memory_nodes WHERE origin_node='leaf-alice'` on the
  hub (irreversible — take a backup first) or use the existing
  `/federation/forget` endpoint per-row for a gentler approach.
- **It does not delete the revocation entry.** That's intentional —
  the 30-day TTL prevents accidental re-admission under the same
  name. If you genuinely need to re-admit, the hub admin can call
  `RevocationList.remove_node(node_id)` from a Python shell on the
  hub machine.

---

## See also

- [`customer-onboarding.md`](./customer-onboarding.md)
- [`../FEDERATION_RFC.md`](../FEDERATION_RFC.md) §Phase 4
