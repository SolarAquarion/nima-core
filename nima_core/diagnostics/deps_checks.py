"""Python / Node / native dependency presence checks.

These supersede the ad-hoc ``python3 -c "import x"`` blocks in doctor.sh.
Two principles:

  * Importability is what matters. If ``import sqlean`` works, the wheel is
    correctly installed for the running interpreter. If it fails, no amount
    of ``which python3`` or ``ls site-packages`` will save you.

  * Each dep declares a severity. ``sqlean`` is moving from "optional" to
    "required" (see P2) — its severity here is ``error`` so the strict gate
    fails when it's missing.
"""
from __future__ import annotations

import importlib
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import Optional

from . import check
from .types import CheckResult, Status

_CATEGORY = "dependencies"


@dataclass(frozen=True)
class _Module:
    name: str
    severity: Status  # OK if importable; severity is what we report on miss
    purpose: str
    install_hint: str


_PY_MODULES = [
    _Module(
        name="numpy",
        severity=Status.ERROR,
        purpose="numerical primitives used everywhere",
        install_hint="uv pip install numpy",
    ),
    _Module(
        name="sqlean",
        severity=Status.ERROR,
        purpose=(
            "drop-in replacement for stdlib sqlite3 with extensions and "
            "the locking semantics NIMA depends on. Required, not optional."
        ),
        install_hint="uv pip install sqlean.py",
    ),
    _Module(
        name="sqlite_vec",
        severity=Status.ERROR,
        purpose="native vector search extension; required for /retrieve performance",
        install_hint="uv pip install sqlite-vec",
    ),
    _Module(
        name="fastapi",
        severity=Status.ERROR,
        purpose="web framework for the NIMA API server",
        install_hint="uv pip install fastapi uvicorn",
    ),
    _Module(
        name="httpx",
        severity=Status.ERROR,
        purpose="HTTP client used by federation sync + reranker",
        install_hint="uv pip install httpx",
    ),
    _Module(
        name="nima_core",
        severity=Status.ERROR,
        purpose="this package — import failure means setup is broken",
        install_hint="uv pip install -e . from the nima-core repo root",
    ),
]


def _can_import(name: str) -> Optional[str]:
    """Return None on success, else a short error string."""
    try:
        importlib.import_module(name)
        return None
    except Exception as exc:  # noqa: BLE001 — sqlean wraps with custom errors
        return f"{type(exc).__name__}: {exc}"


# Aligned with INSTALL.md prerequisites — keep these constants and the
# installation docs in sync.
_PYTHON_MIN = (3, 10)
_NODE_MIN = 18


@check("deps.python_version")
def _python_version() -> CheckResult:
    major, minor = sys.version_info[:2]
    if (major, minor) < _PYTHON_MIN:
        min_str = ".".join(str(x) for x in _PYTHON_MIN)
        return CheckResult(
            name="deps.python_version",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"Python {major}.{minor} is below the {min_str} minimum",
            fix_hint=f"Install Python {min_str}+ (brew install python3 / apt install python3.11)",
            metadata={"version": f"{major}.{minor}"},
        )
    return CheckResult(
        name="deps.python_version",
        category=_CATEGORY,
        status=Status.OK,
        summary=f"Python {sys.version.split()[0]}",
        metadata={"version": sys.version.split()[0]},
    )


@check("deps.python_modules")
def _python_modules() -> CheckResult:
    """Verify every required Python module imports under the running interpreter."""
    missing: list[tuple[_Module, str]] = []
    ok_count = 0
    for mod in _PY_MODULES:
        err = _can_import(mod.name)
        if err is None:
            ok_count += 1
        else:
            missing.append((mod, err))

    if missing:
        # Worst severity wins — currently all are ERROR but kept generic.
        return CheckResult(
            name="deps.python_modules",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"{len(missing)}/{len(_PY_MODULES)} required module(s) missing",
            detail="\n".join(
                f"  ✗ {m.name}: {err}\n      purpose: {m.purpose}\n      fix: {m.install_hint}"
                for m, err in missing
            ),
            fix_hint=(
                "Activate the project venv (.venv) before invoking diagnostics, "
                "or run the install hints above."
            ),
            metadata={
                "missing": [m.name for m, _ in missing],
                "ok_count": ok_count,
                "total": len(_PY_MODULES),
            },
        )
    return CheckResult(
        name="deps.python_modules",
        category=_CATEGORY,
        status=Status.OK,
        summary=f"all {len(_PY_MODULES)} required module(s) importable",
        metadata={"ok_count": ok_count, "total": len(_PY_MODULES)},
    )


@check("deps.openclaw_cli")
def _openclaw_cli() -> CheckResult:
    """The ``openclaw`` binary is on PATH — required for the gateway."""
    path = shutil.which("openclaw")
    if path is None:
        return CheckResult(
            name="deps.openclaw_cli",
            category=_CATEGORY,
            status=Status.ERROR,
            summary="`openclaw` not found on PATH",
            fix_hint=(
                "Install OpenClaw — see openclaw.com / GitHub install instructions. "
                "On macOS: `brew install openclaw` or follow the npm install path."
            ),
        )
    try:
        proc = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except Exception as exc:  # noqa: BLE001 — boundary
        return CheckResult(
            name="deps.openclaw_cli",
            category=_CATEGORY,
            status=Status.WARN,
            summary=f"openclaw at {path}, version probe raised {type(exc).__name__}",
            detail=str(exc),
            metadata={"path": path},
        )
    if proc.returncode != 0:
        # Non-zero exit means we can't trust stdout — surface the failure
        # rather than reporting OK with a junk version string.
        return CheckResult(
            name="deps.openclaw_cli",
            category=_CATEGORY,
            status=Status.WARN,
            summary=f"`openclaw --version` failed (exit {proc.returncode})",
            detail=(proc.stderr or proc.stdout).strip() or "(no output)",
            metadata={"path": path, "returncode": proc.returncode},
        )
    version = proc.stdout.strip() or "(no version output)"
    return CheckResult(
        name="deps.openclaw_cli",
        category=_CATEGORY,
        status=Status.OK,
        summary=f"openclaw at {path} {version}",
        metadata={"path": path, "version": version},
    )


@check("deps.node_runtime")
def _node_runtime() -> CheckResult:
    """The OpenClaw plugin is JS — needs Node >= the documented minimum."""
    path = shutil.which("node")
    if path is None:
        return CheckResult(
            name="deps.node_runtime",
            category=_CATEGORY,
            status=Status.ERROR,
            summary="`node` not found on PATH",
            fix_hint=f"Install Node {_NODE_MIN}+ (brew install node / apt install nodejs)",
        )
    try:
        proc = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            name="deps.node_runtime",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"node --version failed: {exc}",
        )
    if proc.returncode != 0:
        return CheckResult(
            name="deps.node_runtime",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"`node --version` failed (exit {proc.returncode})",
            detail=(proc.stderr or proc.stdout).strip() or "(no output)",
            metadata={"path": path, "returncode": proc.returncode},
        )
    out = proc.stdout.strip()
    # node prints e.g. "v20.10.0"
    raw = out.lstrip("v")
    parts = raw.split(".")
    try:
        major = int(parts[0])
    except (IndexError, ValueError):
        major = 0
    if major < _NODE_MIN:
        return CheckResult(
            name="deps.node_runtime",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"Node {out} is below the v{_NODE_MIN} minimum",
            fix_hint=f"Upgrade Node to {_NODE_MIN}+ (brew install node / nvm install {_NODE_MIN})",
            metadata={"version": out},
        )
    return CheckResult(
        name="deps.node_runtime",
        category=_CATEGORY,
        status=Status.OK,
        summary=f"Node {out} at {path}",
        metadata={"version": out, "path": path},
    )
