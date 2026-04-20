#!/bin/bash
# NIMA Embedding Backfill Wrapper
# Resolves PYTHONPATH issue for cron execution

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

export PYTHONPATH="${REPO_ROOT}"
exec python3 "${REPO_ROOT}/scripts/backfill_embeddings.py" "$@"
