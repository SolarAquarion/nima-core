#!/bin/bash
# NIMA Embedding Backfill Scheduler (Run every 30m)

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
WORKSPACE_DIR="$(dirname "$(dirname "$SCRIPT_DIR")")"

# Navigate to workspace
cd "$WORKSPACE_DIR"

# Activate environment if available (adjust path as needed)
if [ -f "venv/bin/activate" ]; then
    source venv/bin/activate
fi

# Run Embedding Backfill
echo "[$(date)] Running Embedding Backfill..."
python3 nima-core/openclaw_hooks/nima-memory/embeddings.py backfill
