#!/bin/bash
# NIMA Doctor — installation health check.
#
# Doctor delegates 100% of its checks to nima_core.diagnostics. The module is
# the single source of truth for "is this install healthy"; doctor only picks
# the right Python interpreter and forwards arguments.
#
# Exit codes pass through from the diagnostics module:
#   0  — no errors (warnings allowed unless --strict --treat-warn-as-error)
#   1  — at least one error and --strict was set
#   2  — invalid args, no Python interpreter, or unknown check name
#
# Common usage:
#   ./scripts/doctor.sh                  # human-readable report
#   ./scripts/doctor.sh --strict         # exit 1 on errors (CI / install gate)
#   ./scripts/doctor.sh --json           # machine-readable JSON
#   ./scripts/doctor.sh --list           # list registered check names
#   ./scripts/doctor.sh db.integrity     # run a single check

set -uo pipefail

# Locate the repo. Honor REPO_DIR override (so callers can point at any
# checkout); otherwise default to the checkout containing this script.
# Hardcoding the standard workspace path made `install.sh --target ...`
# silently inspect the wrong tree.
SCRIPT_REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_DIR="${REPO_DIR:-$SCRIPT_REPO_DIR}"

# Pick the Python interpreter. Prefer the project venv so checks see the
# same imports as the gateway and cron payloads. Fall back to system
# python3 only if no venv exists yet (e.g. fresh-install bootstrap).
PY=""
for candidate in \
    "$REPO_DIR/venv/bin/python3" \
    "$REPO_DIR/.venv/bin/python3" \
    "$(command -v python3 2>/dev/null)"; do
    if [ -n "$candidate" ] && [ -x "$candidate" ]; then
        PY="$candidate"
        break
    fi
done

if [ -z "$PY" ]; then
    echo "❌ python3 not found." >&2
    echo "   Looked in: $REPO_DIR/venv/bin, $REPO_DIR/.venv/bin, \$PATH" >&2
    echo "   Install Python 3.9+ or run setup to create the project venv." >&2
    exit 2
fi

# Confirm nima_core is importable from the chosen interpreter. Surface a
# clear bootstrap error rather than letting Python emit a stack trace if
# we're running before `pip install -e .` completed.
if ! PYTHONPATH="$REPO_DIR" "$PY" -c "import nima_core" 2>/dev/null; then
    echo "❌ nima_core is not importable under $PY." >&2
    echo "   Fix:" >&2
    echo "     cd \"$REPO_DIR\"" >&2
    echo "     uv pip install -e .   # (or: python3 -m pip install -e .)" >&2
    exit 2
fi

exec env PYTHONPATH="$REPO_DIR${PYTHONPATH+:$PYTHONPATH}" \
    "$PY" -m nima_core.diagnostics "$@"
