"""Environment / configuration checks.

Single source of truth for "what does a working NIMA install need in env?"

Misconfigured per-bot env files have been the dominant cause of fleet-wide
"why doesn't this work" tickets. The historical pattern: doctor.sh checked
some env vars ad-hoc, install.sh checked a different (overlapping) subset,
and nothing said no when a bot deployed with three of them missing. This
module replaces all of that with one declarative registry.

The registry classifies every var as ``critical`` (error if missing),
``recommended`` (warn if missing), or ``optional`` (informational only).
A small number of vars are *conditionally critical* — required only when
some feature is enabled (e.g. ``NIMA_FEDERATION_HUB_URL`` is critical iff
``NIMA_FEDERATION_ROLE=leaf``).

The registry is also re-used by the install-time gate (``setup.py``) and
by the API server's startup validator.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional

from . import check
from .types import CheckResult, Status

_CATEGORY = "environment"

# Standard NIMA env file. Read via dotenv-style parsing — never sourced
# (sourcing would execute arbitrary shell from anyone with write access to
# the file).
_ENV_FILE = Path(os.environ.get("NIMA_HOME", str(Path.home() / ".nima"))).expanduser() / ".env"


class Severity(str, Enum):
    """How important is this variable.

    Mapping to :class:`Status`:
      * ``critical`` missing → ``error``
      * ``recommended`` missing → ``warn``
      * ``optional`` missing → not reported
    """

    CRITICAL = "critical"
    RECOMMENDED = "recommended"
    OPTIONAL = "optional"


@dataclass(frozen=True)
class EnvVar:
    """One required / recommended environment variable."""

    name: str
    severity: Severity
    description: str
    fix_hint: str = ""
    # Optional predicate: "this var is critical only if applies(env) returns True".
    # ``env`` is the merged env (live + dotenv file). Used for conditional
    # criticality (federation, LLM-provider-specific keys, etc.).
    applies: Optional[Callable[[Dict[str, str]], bool]] = None
    # If set, the value must match this regex. Used to catch obvious
    # misconfigurations like a chat ID with letters in it.
    pattern: Optional[str] = None


# ---------------------------------------------------------------------------
# Registry
#
# Add new vars here. Anything not declared is treated as opaque — operators
# can add their own without diagnostics complaining.
# ---------------------------------------------------------------------------
_FEDERATION_LEAF: Callable[[Dict[str, str]], bool] = (
    lambda env: env.get("NIMA_FEDERATION_ROLE", "").lower() == "leaf"
)
_FEDERATION_HUB: Callable[[Dict[str, str]], bool] = (
    lambda env: env.get("NIMA_FEDERATION_ROLE", "").lower() == "hub"
)
_LLM_NEEDS_KEY: Callable[[Dict[str, str]], bool] = (
    lambda env: env.get("NIMA_LLM_PROVIDER", "openai").lower() not in ("ollama", "local")
)


REQUIRED_ENV: List[EnvVar] = [
    # ── Identity ────────────────────────────────────────────────────────────
    EnvVar(
        name="NIMA_BOT_NAME",
        severity=Severity.CRITICAL,
        description="Bot name used as the memory-attribution namespace.",
        fix_hint="Add NIMA_BOT_NAME=<lowercase-bot-id> to ~/.nima/.env",
    ),
    EnvVar(
        name="NIMA_AGENT_ID",
        severity=Severity.RECOMMENDED,
        description=(
            "Agent id stamped on assistant turns. Convention: '<agent>@<host>'. "
            "Without it, two machines running the same agent collide."
        ),
        fix_hint='Add NIMA_AGENT_ID="<agent>@<host-short>" to ~/.nima/.env',
    ),
    EnvVar(
        name="NIMA_BOT_DISPLAY_NAME",
        severity=Severity.RECOMMENDED,
        description="Human-readable bot name. Used by the openclaw plugin's affect identity.",
        fix_hint="Add NIMA_BOT_DISPLAY_NAME=<Display Name> to ~/.nima/.env",
    ),
    EnvVar(
        name="NIMA_IDENTITY_NAME",
        severity=Severity.OPTIONAL,
        description="Affect-state persistence identity. Falls back to NIMA_BOT_DISPLAY_NAME.",
    ),
    # ── Paths ───────────────────────────────────────────────────────────────
    EnvVar(
        name="NIMA_CORE_PATH",
        severity=Severity.CRITICAL,
        description=(
            "Absolute path to this nima-core checkout. Cron payloads do "
            "`cd \"$NIMA_CORE_PATH\"`; missing = silent cron failure."
        ),
        fix_hint="Add NIMA_CORE_PATH=$HOME/.openclaw/workspace/nima-core to ~/.nima/.env",
    ),
    # ── API ─────────────────────────────────────────────────────────────────
    EnvVar(
        name="NIMA_API_URL",
        severity=Severity.CRITICAL,
        description=(
            "Full base URL clients use to reach the NIMA API. The openclaw "
            "plugin throws at load time if both this and config.baseUrl are unset."
        ),
        fix_hint="Add NIMA_API_URL=http://127.0.0.1:8766 to ~/.nima/.env",
        pattern=r"^https?://",
    ),
    # ── LLM ─────────────────────────────────────────────────────────────────
    EnvVar(
        name="NIMA_LLM_PROVIDER",
        severity=Severity.RECOMMENDED,
        description="LLM provider: openai | anthropic | ollama. Default: openai.",
    ),
    EnvVar(
        name="NIMA_LLM_BASE_URL",
        severity=Severity.CRITICAL,
        description=(
            "LLM/embedding base URL. The openclaw plugin's affect classifier "
            "reads this; without it, affect tagging silently falls back to VADER."
        ),
        fix_hint="Add NIMA_LLM_BASE_URL=<provider-base-url> to ~/.nima/.env",
        pattern=r"^https?://",
    ),
    EnvVar(
        name="NIMA_LLM_MODEL",
        severity=Severity.CRITICAL,
        description="Default LLM model id used for enrichment, NER, dream synthesis.",
        fix_hint="Add NIMA_LLM_MODEL=<model-id> to ~/.nima/.env",
    ),
    EnvVar(
        name="NIMA_LLM_API_KEY",
        severity=Severity.CRITICAL,
        description="API key for the LLM provider. Required iff provider != ollama/local.",
        applies=_LLM_NEEDS_KEY,
        fix_hint="Add NIMA_LLM_API_KEY=<your-key> to ~/.nima/.env",
    ),
    EnvVar(
        name="NIMA_AFFECT_MODEL",
        severity=Severity.RECOMMENDED,
        description=(
            "Model used by the openclaw plugin for affect classification. "
            "If unset, affect tagging falls back to VADER (lower fidelity)."
        ),
        fix_hint="Add NIMA_AFFECT_MODEL=<small-fast-model> to ~/.nima/.env",
    ),
    # ── Cron / Telegram delivery ────────────────────────────────────────────
    EnvVar(
        name="TELEGRAM_CHAT_ID",
        severity=Severity.RECOMMENDED,
        description=(
            "Telegram chat id used by NIMA cron job deliveries. Read by "
            "scripts/render_cron_jobs.py at deploy time. Numeric."
        ),
        fix_hint="Add TELEGRAM_CHAT_ID=<numeric-id> to ~/.nima/.env then re-render cron jobs.",
        pattern=r"^-?\d+$",
    ),
    # ── Federation (leaf) ───────────────────────────────────────────────────
    EnvVar(
        name="NIMA_FEDERATION_ROLE",
        severity=Severity.OPTIONAL,
        description="Federation role: disabled (default) | leaf | hub.",
    ),
    EnvVar(
        name="NIMA_FEDERATION_HUB_URL",
        severity=Severity.CRITICAL,
        description="Federation hub URL. Required for leaf nodes.",
        applies=_FEDERATION_LEAF,
        fix_hint="Add NIMA_FEDERATION_HUB_URL=<hub-url> to ~/.nima/.env",
        pattern=r"^https?://",
    ),
    EnvVar(
        name="NIMA_FEDERATION_NODE_ID",
        severity=Severity.CRITICAL,
        description="Unique node id for this leaf instance.",
        applies=_FEDERATION_LEAF,
        fix_hint="Add NIMA_FEDERATION_NODE_ID=<unique-id> to ~/.nima/.env",
    ),
    EnvVar(
        name="NIMA_FEDERATION_ADMISSION_TOKEN",
        severity=Severity.CRITICAL,
        description="Token used by a leaf to admit itself to the hub on first contact.",
        applies=_FEDERATION_LEAF,
        fix_hint=(
            "Get a token from the hub admin and add NIMA_FEDERATION_ADMISSION_TOKEN=<token> "
            "to ~/.nima/.env"
        ),
    ),
    EnvVar(
        name="NIMA_FEDERATION_KEY_PATH",
        severity=Severity.CRITICAL,
        description="Path to the hub signing key. Required for hub role.",
        applies=_FEDERATION_HUB,
        fix_hint=(
            "Generate a hub signing key and add NIMA_FEDERATION_KEY_PATH=<path> "
            "to ~/.nima/.env"
        ),
    ),
    # ── Security ────────────────────────────────────────────────────────────
    EnvVar(
        name="NIMA_HMAC_KEY",
        severity=Severity.RECOMMENDED,
        description="HMAC key for signed payloads / federation auth.",
        fix_hint="Generate one: NIMA_HMAC_KEY=$(openssl rand -hex 32); add to ~/.nima/.env",
    ),
    EnvVar(
        name="OPENCLAW_SESSION_KEY",
        severity=Severity.RECOMMENDED,
        description=(
            "Session key used for cron-triggered memory captures. "
            "Should be a unique random secret per deployment."
        ),
        fix_hint=(
            "Generate one: OPENCLAW_SESSION_KEY=$(openssl rand -hex 32); add to ~/.nima/.env"
        ),
    ),
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _parse_dotenv(path: Path) -> Dict[str, str]:
    """Parse a dotenv file safely — never sources it.

    Sourcing executes arbitrary shell, which is unsafe for any file an
    operator hasn't audited. We accept simple ``KEY=VALUE`` lines, ignore
    comments and blanks, and strip surrounding quotes — same dialect as
    ``scripts/render_cron_jobs.py``.
    """
    if not path.exists():
        return {}
    out: Dict[str, str] = {}
    for raw in path.read_text(errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        out[key] = value
    return out


def _merged_env() -> Dict[str, str]:
    """Live shell env layered over the dotenv file (shell wins).

    Mirrors how the install actually behaves: env vars set in the cron
    invocation or in the operator's shell take precedence over what's in
    ``~/.nima/.env``.
    """
    env_file = _parse_dotenv(_ENV_FILE)
    merged = dict(env_file)
    merged.update({k: v for k, v in os.environ.items() if k in {e.name for e in REQUIRED_ENV} or k.startswith("NIMA_")})
    return merged


def _classify(var: EnvVar, env: Dict[str, str]) -> Optional[Status]:
    """Return the Status for a missing var, or None if it's not actually required.

    A var that has ``applies`` and the predicate returns False is treated as
    "doesn't apply right now" — we don't report it as a problem.
    """
    if var.applies is not None and not var.applies(env):
        return None
    if var.severity is Severity.OPTIONAL:
        return None
    if var.severity is Severity.CRITICAL:
        return Status.ERROR
    return Status.WARN


def _validate_pattern(var: EnvVar, value: str) -> Optional[str]:
    """Return an error message if value doesn't match the var's pattern."""
    if var.pattern is None:
        return None
    if not re.match(var.pattern, value):
        return f"value {value!r} does not match pattern {var.pattern!r}"
    return None


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------

@check("env.file_exists")
def _env_file_exists() -> CheckResult:
    if _ENV_FILE.exists():
        return CheckResult(
            name="env.file_exists",
            category=_CATEGORY,
            status=Status.OK,
            summary=f"{_ENV_FILE} present",
            metadata={"path": str(_ENV_FILE)},
        )
    return CheckResult(
        name="env.file_exists",
        category=_CATEGORY,
        status=Status.ERROR,
        summary=f"{_ENV_FILE} missing",
        fix_hint=(
            "Copy nima-core/.env.example to ~/.nima/.env and fill in your bot's values, "
            "or run the setup CLI which will scaffold one."
        ),
        metadata={"path": str(_ENV_FILE)},
    )


@check("env.required")
def _env_required() -> CheckResult:
    """Validate every variable in ``REQUIRED_ENV`` against the merged env."""
    env = _merged_env()
    errors: List[str] = []
    warns: List[str] = []
    pattern_errors: List[str] = []
    for var in REQUIRED_ENV:
        status = _classify(var, env)
        if status is None:
            continue
        value = env.get(var.name, "")
        if not value:
            line = f"{var.name}: {var.description}"
            if var.fix_hint:
                line += f"\n      ↳ {var.fix_hint}"
            if status is Status.ERROR:
                errors.append(line)
            else:
                warns.append(line)
            continue
        # Value present — check pattern.
        problem = _validate_pattern(var, value)
        if problem is not None:
            pattern_errors.append(f"{var.name}: {problem}")

    total_set = sum(1 for v in REQUIRED_ENV if env.get(v.name))
    if errors or pattern_errors:
        details = []
        if errors:
            details.append("Missing critical variables:")
            details.extend(f"  • {e}" for e in errors)
        if pattern_errors:
            details.append("Variables with invalid values:")
            details.extend(f"  • {e}" for e in pattern_errors)
        if warns:
            details.append("Also missing (non-critical):")
            details.extend(f"  • {w}" for w in warns)
        return CheckResult(
            name="env.required",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=(
                f"{len(errors)} critical missing, "
                f"{len(pattern_errors)} invalid, "
                f"{len(warns)} recommended missing"
            ),
            detail="\n".join(details),
            fix_hint=(
                "Edit ~/.nima/.env (see nima-core/.env.example for the canonical "
                "list with descriptions). Re-run diagnostics after each change."
            ),
            metadata={
                "missing_critical": [
                    e.split(":", 1)[0] for e in errors
                ],
                "invalid_values": [
                    e.split(":", 1)[0] for e in pattern_errors
                ],
                "missing_recommended": [
                    w.split(":", 1)[0] for w in warns
                ],
                "set_count": total_set,
            },
        )
    if warns:
        return CheckResult(
            name="env.required",
            category=_CATEGORY,
            status=Status.WARN,
            summary=f"{len(warns)} recommended variable(s) missing",
            detail="\n".join(f"  • {w}" for w in warns),
            fix_hint=(
                "Recommended vars improve operational visibility but are not "
                "required to boot. Set them when convenient."
            ),
            metadata={
                "missing_recommended": [w.split(":", 1)[0] for w in warns],
                "set_count": total_set,
            },
        )
    return CheckResult(
        name="env.required",
        category=_CATEGORY,
        status=Status.OK,
        summary=f"{total_set} declared variable(s) all set and valid",
        metadata={"set_count": total_set},
    )


def required_env_names() -> Iterable[str]:
    """Public accessor — used by setup.py and the API startup gate."""
    return [v.name for v in REQUIRED_ENV]


__all__ = [
    "EnvVar",
    "REQUIRED_ENV",
    "Severity",
    "required_env_names",
]
