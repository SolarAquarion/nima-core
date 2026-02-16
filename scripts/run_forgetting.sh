#!/bin/bash
# NIMA Forgetting Engine & Maintenance Scheduler

# Get the directory of this script
SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
WORKSPACE_DIR="$(dirname "$(dirname "$SCRIPT_DIR")")"

# Navigate to workspace
cd "$WORKSPACE_DIR"

# Activate environment if available (adjust path as needed)
if [ -f "venv/bin/activate" ]; then
    source venv/bin/activate
fi

# Run Forgetting Engine (Daily decay)
echo "[$(date)] Running Forgetting Engine..."
python3 nima-core/scripts/forgetting_engine.py

echo "[$(date)] Maintenance complete."
