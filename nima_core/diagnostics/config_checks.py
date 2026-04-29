"""OpenClaw config + plugin-wiring checks.

Verifies the gateway is wired to actually invoke NIMA: the plugin is
installed in the extensions directory, the manifest points at the right
slot, and the cron jobs file is present and parseable.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List

from . import check
from .types import CheckResult, Status

_CATEGORY = "config"

_OPENCLAW_HOME = Path(os.environ.get("OPENCLAW_HOME", str(Path.home() / ".openclaw"))).expanduser()
_OPENCLAW_CONFIG = _OPENCLAW_HOME / "openclaw.json"
_EXTENSIONS = _OPENCLAW_HOME / "extensions"
_PLUGIN_DIR = _EXTENSIONS / "nima-openclaw-plugin"
_CRON_FILE = _OPENCLAW_HOME / "cron" / "jobs.json"
_CRON_TEMPLATE = _OPENCLAW_HOME / "cron" / "jobs.template.json"

# NIMA cron job IDs that should be present + enabled for full lifecycle.
_REQUIRED_CRON_JOBS = {
    "nima-dream-consolidation",
    "nima-memory-pruner",
    "nima-embedding-index",
    "nima-precognition-miner",
    "nima-precognitive-actions",
}


def _read_json(path: Path) -> tuple[Any, str | None]:
    if not path.exists():
        return None, f"{path} does not exist"
    try:
        return json.loads(path.read_text()), None
    except json.JSONDecodeError as exc:
        return None, f"{path}: invalid JSON: {exc}"
    except OSError as exc:
        return None, f"{path}: read failed: {exc}"


@check("config.openclaw_json")
def _openclaw_json() -> CheckResult:
    data, err = _read_json(_OPENCLAW_CONFIG)
    if err is not None:
        return CheckResult(
            name="config.openclaw_json",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=err,
            fix_hint=(
                "Run `openclaw configure` to scaffold a config, or restore "
                "from one of the *.bak files in ~/.openclaw/."
            ),
        )
    plugins = data.get("plugins", {}) if isinstance(data, dict) else {}
    if not isinstance(plugins, dict):
        plugins = {}
    return CheckResult(
        name="config.openclaw_json",
        category=_CATEGORY,
        status=Status.OK,
        summary=f"valid JSON, {len(plugins.get('entries', {}))} plugin entries",
        metadata={"path": str(_OPENCLAW_CONFIG)},
    )


@check("config.plugin_installed")
def _plugin_installed() -> CheckResult:
    """The nima-openclaw-plugin must be present in the extensions directory."""
    manifest = _PLUGIN_DIR / "openclaw.plugin.json"
    if not _PLUGIN_DIR.is_dir():
        return CheckResult(
            name="config.plugin_installed",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"{_PLUGIN_DIR} not found",
            fix_hint=(
                f"Install the plugin: `cp -r nima-openclaw-plugin {_EXTENSIONS}/`"
            ),
        )
    if not manifest.exists():
        return CheckResult(
            name="config.plugin_installed",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"plugin directory exists but {manifest.name} is missing",
            fix_hint="Re-copy the plugin from the nima-core repo.",
        )
    data, err = _read_json(manifest)
    if err is not None:
        return CheckResult(
            name="config.plugin_installed",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=err,
        )
    plugin_id = (data or {}).get("id") if isinstance(data, dict) else None
    version = (data or {}).get("version") if isinstance(data, dict) else None
    return CheckResult(
        name="config.plugin_installed",
        category=_CATEGORY,
        status=Status.OK,
        summary=f"{plugin_id} v{version} at {_PLUGIN_DIR}",
        metadata={"id": plugin_id, "version": version, "path": str(_PLUGIN_DIR)},
    )


@check("config.plugin_slot")
def _plugin_slot() -> CheckResult:
    """openclaw.json should map the memory slot to nima-openclaw-plugin."""
    data, err = _read_json(_OPENCLAW_CONFIG)
    if err is not None:
        return CheckResult(
            name="config.plugin_slot",
            category=_CATEGORY,
            status=Status.SKIP,
            summary=err,
        )
    plugins = (data or {}).get("plugins", {}) if isinstance(data, dict) else {}
    slots = plugins.get("slots", {}) if isinstance(plugins, dict) else {}
    memory_slot = slots.get("memory") if isinstance(slots, dict) else None
    if memory_slot != "nima-openclaw-plugin":
        # ERROR (not WARN) because if the slot points elsewhere the gateway
        # never calls NIMA at all — strict-mode failure is the right gate.
        return CheckResult(
            name="config.plugin_slot",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"plugins.slots.memory = {memory_slot!r} (expected 'nima-openclaw-plugin')",
            detail=(
                "The OpenClaw gateway will not invoke NIMA's memory pipeline "
                "while the slot is wired to anything else. Memorize and "
                "retrieve will silently no-op."
            ),
            fix_hint=(
                "Edit ~/.openclaw/openclaw.json so plugins.slots.memory "
                '= "nima-openclaw-plugin", then restart the gateway.'
            ),
            metadata={"memory_slot": memory_slot},
        )
    return CheckResult(
        name="config.plugin_slot",
        category=_CATEGORY,
        status=Status.OK,
        summary="plugins.slots.memory = nima-openclaw-plugin",
        metadata={"memory_slot": memory_slot},
    )


@check("config.cron_jobs")
def _cron_jobs() -> CheckResult:
    """jobs.json exists, parses, and contains the required NIMA jobs (enabled)."""
    data, err = _read_json(_CRON_FILE)
    if err is not None:
        hint = (
            f"Render from the template: `python3 nima-core/scripts/render_cron_jobs.py`. "
            f"Template path: {_CRON_TEMPLATE}"
            if _CRON_TEMPLATE.exists()
            else (
                "Copy nima-core/cron/jobs.template.json to ~/.openclaw/cron/, "
                "set TELEGRAM_CHAT_ID and NIMA_BOT_NAME in ~/.nima/.env, then "
                "run `python3 nima-core/scripts/render_cron_jobs.py`."
            )
        )
        return CheckResult(
            name="config.cron_jobs",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=err,
            fix_hint=hint,
        )
    jobs = (data or {}).get("jobs", []) if isinstance(data, dict) else []
    if not isinstance(jobs, list):
        return CheckResult(
            name="config.cron_jobs",
            category=_CATEGORY,
            status=Status.ERROR,
            summary="`jobs` field is not a list",
        )
    enabled_ids = {
        j.get("id") for j in jobs if isinstance(j, dict) and j.get("enabled")
    }
    missing = sorted(_REQUIRED_CRON_JOBS - enabled_ids)
    if missing:
        return CheckResult(
            name="config.cron_jobs",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=(
                f"{len(missing)} required NIMA cron job(s) missing or disabled"
            ),
            detail="Missing/disabled: " + ", ".join(missing),
            fix_hint=(
                "Re-render from the canonical template "
                "(`python3 nima-core/scripts/render_cron_jobs.py`) "
                "or enable the missing jobs in ~/.openclaw/cron/jobs.json."
            ),
            metadata={"missing": missing, "enabled_count": len(enabled_ids)},
        )
    return CheckResult(
        name="config.cron_jobs",
        category=_CATEGORY,
        status=Status.OK,
        summary=f"{len(enabled_ids)} cron job(s) enabled, all required NIMA jobs present",
        metadata={"enabled_count": len(enabled_ids), "total": len(jobs)},
    )


@check("config.cron_template_present")
def _cron_template() -> CheckResult:
    """The render-from-template workflow needs jobs.template.json on disk."""
    if _CRON_TEMPLATE.exists():
        return CheckResult(
            name="config.cron_template_present",
            category=_CATEGORY,
            status=Status.OK,
            summary=f"{_CRON_TEMPLATE} present",
            metadata={"path": str(_CRON_TEMPLATE)},
        )
    return CheckResult(
        name="config.cron_template_present",
        category=_CATEGORY,
        status=Status.WARN,
        summary=f"{_CRON_TEMPLATE} missing",
        detail=(
            "Without the template, re-rendering jobs.json after env changes "
            "is impossible. Operators end up hand-editing jobs.json which is "
            "where bot-specific values get baked in."
        ),
        fix_hint=(
            "Copy nima-core/cron/jobs.template.json to ~/.openclaw/cron/."
        ),
        metadata={"path": str(_CRON_TEMPLATE)},
    )
