#!/bin/bash
# NIMA Core — Git Sync Script
# Pulls latest from GitHub and runs upgrade.sh
# Safe to run on any cron schedule — upgrade.sh is idempotent
#
# Usage: ./scripts/nima_sync.sh [--dry-run] [--branch release/v3.2.0]
#
# Env vars:
#   NIMA_HOME       — NIMA data dir (default: ~/.nima)
#   NIMA_REPO_DIR   — Local clone of nima-core (default: ~/.nima/repo)
#   NIMA_BRANCH     — Branch to track (default: main)

set -euo pipefail

LOCKFILE=/tmp/nima_sync.lock
exec 9>"$LOCKFILE"
if ! flock -n 9; then
    echo "[nima_sync] Already running, exiting."
    exit 0
fi
trap "flock -u 9; rm -f '$LOCKFILE'" EXIT INT TERM

NIMA_HOME="${NIMA_HOME:-$HOME/.nima}"
REPO_DIR="${NIMA_REPO_DIR:-$NIMA_HOME/repo}"
BRANCH="${NIMA_BRANCH:-main}"
REMOTE="https://github.com/lilubot/nima-core.git"
LOG_FILE="$NIMA_HOME/logs/nima_sync.log"
DRY_RUN=false

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run) DRY_RUN=true ;;
        --branch) shift; BRANCH="$1" ;;
        --branch=*) BRANCH="${1#--branch=}" ;;
    esac
    shift
done

mkdir -p "$NIMA_HOME/logs"

log() {
    local ts
    ts="$(date '+%Y-%m-%d %H:%M:%S')"
    echo "[$ts] $*" | tee -a "$LOG_FILE"
}

log "🔄 NIMA sync starting (branch: $BRANCH)"

# ── Clone or pull ─────────────────────────────────────────────────────────────
if [ ! -d "$REPO_DIR/.git" ]; then
    log "📦 First run — cloning nima-core..."
    if ! $DRY_RUN; then
        git clone --depth 1 --branch "$BRANCH" "$REMOTE" "$REPO_DIR"
    fi
    log "✅ Clone complete"
else
    log "📥 Pulling latest from $BRANCH..."
    BEFORE_SHA=$(git -C "$REPO_DIR" rev-parse HEAD 2>/dev/null || echo "unknown")
    if ! $DRY_RUN; then
        git -C "$REPO_DIR" fetch origin "$BRANCH" --depth 1
        git -C "$REPO_DIR" checkout "$BRANCH" 2>/dev/null || git -C "$REPO_DIR" checkout -b "$BRANCH" "origin/$BRANCH"
        git -C "$REPO_DIR" reset --hard "origin/$BRANCH"
    fi
    AFTER_SHA=$(git -C "$REPO_DIR" rev-parse HEAD 2>/dev/null || echo "unknown")
    if [ "$BEFORE_SHA" = "$AFTER_SHA" ]; then
        log "✅ Already up to date ($AFTER_SHA)"
        exit 0
    fi
    log "✅ Updated $BEFORE_SHA → $AFTER_SHA"
fi

# ── Run upgrade.sh ────────────────────────────────────────────────────────────
log "🔧 Running upgrade.sh..."
if ! $DRY_RUN; then
    UPGRADE_ARGS="--skip-db"  # DB migrations handled separately; safe additive-only
    if bash "$REPO_DIR/upgrade.sh" $UPGRADE_ARGS >> "$LOG_FILE" 2>&1; then
        log "✅ upgrade.sh complete"
    else
        log "⚠️  upgrade.sh exited with error — check $LOG_FILE"
        exit 1
    fi
fi

log "🎉 NIMA sync complete"
