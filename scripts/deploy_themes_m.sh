#!/bin/bash
# NIMA Themes Migration - Deploy to all bots
# Adds themes TEXT column to memory_nodes table
# 
# USAGE: Requires SSH key auth. Do not hardcode credentials.
# Set up SSH keys for each bot before running.

echo "Deploying themes column migration..."

MIGRATE_CMD="python3 -c 'import sqlite3;c=sqlite3.connect(\"\$NIMA_DB\");c.execute(\"ALTER TABLE memory_nodes ADD COLUMN themes TEXT\");c.execute(\"UPDATE memory_nodes SET themes = \\\"[]\\\" WHERE themes IS NULL\");print(\"✅ themes done\",c.execute(\"SELECT COUNT(*) FROM memory_nodes\").fetchone()[0]);c.close()'"

echo "→ Jac (100.109.128.22)"
NIMA_DB="/home/orthodoxfl/.nima/memory/graph.sqlite" ssh -i ~/.ssh/jac_openclaw_ed25519 Orthodoxfl@100.109.128.22 "$MIGRATE_CMD"

echo "→ Phil (100.99.4.50)"
NIMA_DB="/home/orthodoxfl/.nima/memory/graph.sqlite" ssh -i ~/.ssh/phil_openclaw_ed25519 OrthodoxFl@100.99.4.50 "$MIGRATE_CMD"

echo "→ Pinky (100.126.229.70)"
NIMA_DB="/home/secondbrain/.nima/memory/graph.sqlite" ssh -i ~/.ssh/pinky_openclaw_ed25519 secondbrain@100.126.229.70 "$MIGRATE_CMD"

echo "→ Knox (100.92.227.46)"
NIMA_DB="/Users/dmproduction/.nima/memory/graph.sqlite" ssh -i ~/.ssh/knox_openclaw_ed25519 dmproduction@100.92.227.46 "$MIGRATE_CMD"

echo "Done!"
