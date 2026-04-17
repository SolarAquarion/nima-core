#!/usr/bin/env bash
# NIMA memory hook for OpenCode.
#
# Thin wrapper around scripts/nima_agent_hook.py that sets the agent
# id convention ("opencode@<host-short>") and forwards OpenCode's
# transcript to the generic hook. Lilu's install wires this as
# OpenCode's session-end hook so each OpenCode turn lands in her
# memory store with who="opencode@<host>" — distinguishable from
# Claude Code, Cursor, and spawned subagents at retrieval time.
#
# Install (example — exact key depends on OpenCode version):
#   opencode config set hooks.onSessionEnd "/path/to/nima-core/scripts/opencode_hook.sh"
#
# Or add to ~/.opencode/config.json:
#   { "hooks": { "onSessionEnd": "/path/to/nima-core/scripts/opencode_hook.sh" } }
#
# Inputs:
#   stdin                        OpenCode transcript JSONL (session-end)
#   $OPENCODE_SESSION_ID         (optional) session identifier
#   $OPENCODE_TRANSCRIPT_PATH    (optional) transcript file; stdin used if unset
#
# Env overrides:
#   NIMA_AGENT_ID  default "opencode@$(hostname -s)"
#   NIMA_BOT_NAME  default falls through to $USER in the Python hook

set -eu

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" &> /dev/null && pwd)"
PYTHON_HOOK="${SCRIPT_DIR}/nima_agent_hook.py"

if [ ! -f "${PYTHON_HOOK}" ]; then
    echo "[NIMA opencode_hook] cannot find ${PYTHON_HOOK}" >&2
    exit 0  # never block OpenCode
fi

: "${NIMA_AGENT_ID:=opencode@$(hostname -s 2>/dev/null || echo host)}"
export NIMA_AGENT_ID
export NIMA_BOT_NAME="${NIMA_BOT_NAME:-${USER:-user}}"

SESSION_ARG=()
if [ -n "${OPENCODE_SESSION_ID:-}" ]; then
    SESSION_ARG=(--session-id "opencode:${OPENCODE_SESSION_ID}")
fi

if [ -n "${OPENCODE_TRANSCRIPT_PATH:-}" ] && [ -f "${OPENCODE_TRANSCRIPT_PATH}" ]; then
    python3 "${PYTHON_HOOK}" memorize --format opencode "${SESSION_ARG[@]}" \
        < "${OPENCODE_TRANSCRIPT_PATH}" || true
else
    python3 "${PYTHON_HOOK}" memorize --format opencode "${SESSION_ARG[@]}" || true
fi

# Always succeed so a memory failure never blocks OpenCode completion.
exit 0
