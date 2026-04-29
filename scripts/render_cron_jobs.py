#!/usr/bin/env python3
"""Render ~/.openclaw/cron/jobs.json from a template + ~/.nima/.env values.

The openclaw cron runner reads `delivery.to` and `payload.message` verbatim
— it does NOT do env substitution itself. So per-bot values like the
Telegram chat ID and the agentId have to be substituted at deploy time
from a template that lives next to the rendered file.

Usage:
    python3 nima-core/scripts/render_cron_jobs.py

Inputs:
    ~/.openclaw/cron/jobs.template.json   — source-of-truth (commit this)
    ~/.nima/.env                          — per-bot values (do not commit)

Output:
    ~/.openclaw/cron/jobs.json            — rendered, what openclaw reads

Required env vars (read from ~/.nima/.env or the calling shell):
    TELEGRAM_CHAT_ID   — Telegram chat id used in delivery.to + sessionKey
    NIMA_BOT_NAME      — bot agentId routed by openclaw

Re-run any time the template or the env changes.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

CRON_DIR = Path("~/.openclaw/cron").expanduser()
TEMPLATE = CRON_DIR / "jobs.template.json"
TARGET = CRON_DIR / "jobs.json"
ENV_FILE = Path("~/.nima/.env").expanduser()

# Placeholders the template uses. Any others present at render time will
# trigger a hard error so we never write a partial render to disk.
REQUIRED_PLACEHOLDERS = {
    "TELEGRAM_CHAT_ID",
    "NIMA_BOT_NAME",
}

# Names whose values are sensitive identifiers (chat IDs, tokens) that
# should be masked in stdout summaries — install logs and CI transcripts
# routinely capture this script's output.
_SENSITIVE_PLACEHOLDERS = {
    "TELEGRAM_CHAT_ID",
}


def _display_value(name: str, value: str) -> str:
    """Mask sensitive values in human-readable output. Full value still rendered into the file."""
    if name in _SENSITIVE_PLACEHOLDERS:
        if len(value) <= 5:
            return "***"
        return f"{value[:3]}…{value[-2:]}"
    return value


def _load_dotenv(path: Path) -> dict[str, str]:
    """Parse a simple KEY=VALUE dotenv file. Ignores comments and blank lines."""
    if not path.exists():
        return {}
    out: dict[str, str] = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        # Strip surrounding quotes (single or double) — common in dotenv
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        out[key] = value
    return out


def _resolve(name: str, env_file_vars: dict[str, str]) -> str | None:
    """Prefer the live shell env, fall back to the dotenv file."""
    return os.environ.get(name) or env_file_vars.get(name)


def _backup(path: Path) -> Path | None:
    """Copy path to <path>.bak.render-<timestamp> before overwriting."""
    if not path.exists():
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    bak = path.with_name(f"{path.name}.bak.render-{stamp}")
    shutil.copy2(path, bak)
    return bak


def main() -> int:
    if not TEMPLATE.exists():
        print(f"ERROR: template not found at {TEMPLATE}", file=sys.stderr)
        print("Create one by copying ~/.openclaw/cron/jobs.json and replacing", file=sys.stderr)
        print("per-bot values with {{TELEGRAM_CHAT_ID}} / {{NIMA_BOT_NAME}}.", file=sys.stderr)
        return 2

    template_text = TEMPLATE.read_text()
    env_file_vars = _load_dotenv(ENV_FILE)

    resolved: dict[str, str] = {}
    missing: list[str] = []
    for name in REQUIRED_PLACEHOLDERS:
        value = _resolve(name, env_file_vars)
        if value is None or value == "":
            missing.append(name)
        else:
            resolved[name] = value

    if missing:
        print(
            f"ERROR: missing required env var(s): {', '.join(sorted(missing))}",
            file=sys.stderr,
        )
        print(
            f"Set them in {ENV_FILE} (or export them in your shell) and re-run.",
            file=sys.stderr,
        )
        return 1

    rendered = template_text
    for name, value in resolved.items():
        rendered = rendered.replace("{{" + name + "}}", value)

    leftover = re.findall(r"\{\{([A-Z0-9_]+)\}\}", rendered)
    if leftover:
        print(
            f"ERROR: unresolved placeholders after render: {sorted(set(leftover))}",
            file=sys.stderr,
        )
        print(
            "Either add them to REQUIRED_PLACEHOLDERS in this script, or remove them from the template.",
            file=sys.stderr,
        )
        return 1

    try:
        parsed = json.loads(rendered)
    except json.JSONDecodeError as exc:
        print(f"ERROR: rendered output is not valid JSON: {exc}", file=sys.stderr)
        return 1

    # Drop the _template documentation field on render — it's metadata for
    # the source-of-truth file, not for the runtime config.
    parsed.pop("_template", None)

    bak = _backup(TARGET)
    # ensure_ascii=False keeps em-dashes / emoji as literal UTF-8, matching
    # the existing jobs.json formatting and avoiding noisy diffs.
    TARGET.write_text(json.dumps(parsed, indent=2, ensure_ascii=False) + "\n")
    job_count = len(parsed.get("jobs", []))

    print(f"✅ rendered {TARGET}")
    print(f"   template:  {TEMPLATE}")
    print(f"   env file:  {ENV_FILE}")
    masked = {k: _display_value(k, v) for k, v in resolved.items()}
    print(f"   resolved:  {', '.join(f'{k}={v}' for k, v in masked.items())}")
    print(f"   jobs:      {job_count}")
    if bak:
        print(f"   backup:    {bak}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
