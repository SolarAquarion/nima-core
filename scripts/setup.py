#!/usr/bin/env python3
"""nima-core one-shot setup orchestrator.

Plug-and-play install/upgrade for a single bot. Replaces the historical
mix-and-match of install.sh + manual env editing + manual plugin copy +
manual cron render that left bots in inconsistent states.

The orchestrator is **idempotent**: re-running it on a healthy install is a
no-op for every step that's already correct. The point is to converge on a
known-good state, not to clobber working configuration.

Usage:

    # Interactive — prompts for any missing critical env values:
    python3 scripts/setup.py

    # Non-interactive (fleet rollouts) — values come from a YAML/JSON-ish
    # answer file with `KEY=VALUE` lines, same dialect as ``~/.nima/.env``:
    python3 scripts/setup.py --answer-file path/to/answers.env

    # Dry-run: show what would change without writing anything:
    python3 scripts/setup.py --dry-run

    # Skip a phase (useful when iterating on one specific stage):
    python3 scripts/setup.py --skip env --skip deps

Exit codes:
    0 — every phase succeeded and final diagnostics --strict passed
    1 — at least one phase failed
    2 — invalid arguments

Phases (run in order; each is its own function below):

    1. sanity        — Python version, repo location, venv presence
    2. env           — ~/.nima/.env scaffolded from .env.example + answers
    3. deps          — uv pip install -e . inside the venv
    4. migrations    — apply pending nima.db migrations under writer_lock
    5. plugin        — sync nima-openclaw-plugin to ~/.openclaw/extensions/
    6. cron          — copy + render ~/.openclaw/cron/jobs.template.json
    7. diagnostics   — run nima_core.diagnostics --strict as the final gate
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Path resolution
# ---------------------------------------------------------------------------

REPO_DIR = Path(__file__).resolve().parent.parent  # nima-core checkout root
NIMA_HOME = Path(os.environ.get("NIMA_HOME", str(Path.home() / ".nima"))).expanduser()
ENV_FILE = NIMA_HOME / ".env"
ENV_EXAMPLE = REPO_DIR / ".env.example"
OPENCLAW_HOME = Path(os.environ.get("OPENCLAW_HOME", str(Path.home() / ".openclaw"))).expanduser()
EXT_DIR = OPENCLAW_HOME / "extensions"
# Plugin backups go into the operator-disabled siblings dir, NOT the live
# extensions dir. OpenClaw scans every subdir of extensions/ for an
# `openclaw.plugin.json`, so a `nima-openclaw-plugin.bak.setup-*/` left
# behind by a previous setup run trips the gateway's "duplicate plugin
# id" warning and the bak copy can override the live one. Routing
# backups to extensions-disabled/ keeps them retrievable for rollback
# without polluting plugin discovery.
EXT_DISABLED_DIR = OPENCLAW_HOME / "extensions-disabled"
PLUGIN_SRC = REPO_DIR / "nima-openclaw-plugin"
PLUGIN_DST = EXT_DIR / "nima-openclaw-plugin"
CRON_DIR = OPENCLAW_HOME / "cron"
CRON_TEMPLATE_SRC = REPO_DIR / "cron" / "jobs.template.json"  # if shipped in repo
CRON_TEMPLATE_FALLBACK = CRON_DIR / "jobs.template.json"  # already deployed
CRON_TARGET = CRON_DIR / "jobs.json"
RENDER_SCRIPT = REPO_DIR / "scripts" / "render_cron_jobs.py"


# ---------------------------------------------------------------------------
# Pretty printing
# ---------------------------------------------------------------------------

_GREEN = "\033[32m"
_YELLOW = "\033[33m"
_RED = "\033[31m"
_BLUE = "\033[34m"
_DIM = "\033[2m"
_BOLD = "\033[1m"
_RESET = "\033[0m"
_USE_COLOR = sys.stdout.isatty()


def _color(text: str, code: str) -> str:
    return f"{code}{text}{_RESET}" if _USE_COLOR else text


def _phase(num: int, name: str) -> None:
    print(_color(f"\n━━ Phase {num}: {name} ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━", _BOLD + _BLUE))


def _ok(msg: str) -> None:
    print(_color(f"  ✅ {msg}", _GREEN))


def _info(msg: str) -> None:
    print(f"  • {msg}")


def _warn(msg: str) -> None:
    print(_color(f"  ⚠️  {msg}", _YELLOW))


def _err(msg: str) -> None:
    print(_color(f"  ❌ {msg}", _RED))


def _dim(msg: str) -> None:
    print(_color(f"  {msg}", _DIM))


# ---------------------------------------------------------------------------
# Phase result + setup options
# ---------------------------------------------------------------------------

@dataclass
class PhaseResult:
    """One phase's outcome — passed-through to the orchestrator's tally."""
    name: str
    ok: bool
    detail: str = ""


@dataclass
class Options:
    dry_run: bool = False
    answer_file: Optional[Path] = None
    skip: List[str] = None  # phase names to skip
    non_interactive: bool = False

    def is_skipped(self, name: str) -> bool:
        return bool(self.skip and name in self.skip)


# ---------------------------------------------------------------------------
# Dotenv parsing (matches scripts/render_cron_jobs.py and env_checks.py)
# ---------------------------------------------------------------------------

def _parse_dotenv(path: Path) -> Dict[str, str]:
    if not path.exists():
        return {}
    out: Dict[str, str] = {}
    for raw in path.read_text(errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in {"'", '"'}:
            v = v[1:-1]
        out[k] = v
    return out


def _format_dotenv(values: Dict[str, str]) -> str:
    """Render a dict as a stable .env body. Comments not preserved on round-trip."""
    return "".join(f"{k}={v}\n" for k, v in values.items())


# ---------------------------------------------------------------------------
# Phase 1: sanity
# ---------------------------------------------------------------------------

def phase_sanity(opts: Options) -> PhaseResult:
    _phase(1, "sanity")
    issues: List[str] = []

    py = sys.version_info
    if (py.major, py.minor) < (3, 9):
        issues.append(f"Python {py.major}.{py.minor} < 3.9 minimum")
    else:
        _ok(f"Python {py.major}.{py.minor}.{py.micro}")

    if not (REPO_DIR / "pyproject.toml").exists() and not (REPO_DIR / "setup.py").exists():
        issues.append(f"REPO_DIR={REPO_DIR} doesn't look like a nima-core checkout")
    else:
        _ok(f"repo root: {REPO_DIR}")

    venv_pythons = [REPO_DIR / "venv" / "bin" / "python3", REPO_DIR / ".venv" / "bin" / "python3"]
    found_venv = next((p for p in venv_pythons if p.exists()), None)
    if found_venv is None:
        _warn("no project venv found — phase 'deps' will create one")
    else:
        _ok(f"project venv: {found_venv}")

    if issues:
        for i in issues:
            _err(i)
        return PhaseResult(name="sanity", ok=False, detail="; ".join(issues))
    return PhaseResult(name="sanity", ok=True)


# ---------------------------------------------------------------------------
# Phase 2: env scaffolding
# ---------------------------------------------------------------------------

def phase_env(opts: Options) -> PhaseResult:
    _phase(2, "env")
    if not ENV_EXAMPLE.exists():
        _err(f"missing {ENV_EXAMPLE}")
        return PhaseResult(name="env", ok=False, detail="no .env.example to scaffold from")

    NIMA_HOME.mkdir(parents=True, exist_ok=True)
    existing = _parse_dotenv(ENV_FILE) if ENV_FILE.exists() else {}
    answers = _parse_dotenv(opts.answer_file) if opts.answer_file else {}

    # Ask the diagnostics' env_checks for the canonical required-env list.
    sys.path.insert(0, str(REPO_DIR))
    try:
        from nima_core.diagnostics.env_checks import REQUIRED_ENV, Severity
    except Exception as exc:  # noqa: BLE001 — phase boundary
        _err(f"cannot import env_checks: {exc}")
        return PhaseResult(name="env", ok=False, detail="env_checks import failed")

    # Merge layers: live env > answer file > existing ~/.nima/.env > nothing.
    merged: Dict[str, str] = dict(existing)
    merged.update(answers)
    for k in (v.name for v in REQUIRED_ENV):
        live = os.environ.get(k)
        if live:
            merged[k] = live

    # For any critical var that's still missing AND applies, prompt or fail.
    missing_critical: List[str] = []
    for v in REQUIRED_ENV:
        if v.severity is not Severity.CRITICAL:
            continue
        if v.applies is not None and not v.applies(merged):
            continue
        if not merged.get(v.name):
            missing_critical.append(v.name)

    if missing_critical:
        if opts.non_interactive:
            _err(f"missing critical env: {', '.join(missing_critical)}")
            _dim("Set them via --answer-file (KEY=VALUE per line) or interactively.")
            return PhaseResult(name="env", ok=False, detail="missing critical env")
        _warn(f"{len(missing_critical)} critical env var(s) missing — prompting")
        for name in missing_critical:
            spec = next(v for v in REQUIRED_ENV if v.name == name)
            print(f"\n  {_color(name, _BOLD)}: {spec.description}")
            if spec.fix_hint:
                _dim(f"  hint: {spec.fix_hint}")
            try:
                value = input(f"  value > ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                _err("aborted by user")
                return PhaseResult(name="env", ok=False, detail="user abort")
            if not value:
                _err(f"empty value for {name}; aborting")
                return PhaseResult(name="env", ok=False, detail=f"empty {name}")
            merged[name] = value

    # Write back atomically with a backup.
    if opts.dry_run:
        diff_keys = sorted(set(merged) - set(existing)) + sorted(
            k for k in merged if k in existing and merged[k] != existing[k]
        )
        if diff_keys:
            _info(f"DRY-RUN would update {len(diff_keys)} key(s): {', '.join(diff_keys)}")
        else:
            _ok("DRY-RUN env is already up to date")
        return PhaseResult(name="env", ok=True)

    if ENV_FILE.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = ENV_FILE.with_name(f".env.bak.setup-{stamp}")
        shutil.copy2(ENV_FILE, backup)
        _info(f"backed up {ENV_FILE} → {backup}")

    # Atomic write: stage the new contents in a sibling temp file, fsync,
    # set permissions, then os.replace into place. A direct write_text can
    # leave a truncated env behind on disk-full or process-kill, and later
    # phases consume this file immediately.
    body = _format_dotenv(merged)
    tmp = ENV_FILE.with_name(f".env.tmp.setup-{os.getpid()}")
    try:
        with open(tmp, "w") as f:
            f.write(body)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass  # filesystems without fsync support
        try:
            tmp.chmod(0o600)
        except OSError as exc:
            _warn(f"could not chmod 600 {tmp}: {exc} (filesystem may not support POSIX perms)")
        os.replace(tmp, ENV_FILE)
    except Exception:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        raise
    _ok(f"wrote {ENV_FILE} ({len(merged)} vars)")
    return PhaseResult(name="env", ok=True)


# ---------------------------------------------------------------------------
# Phase 3: Python deps
# ---------------------------------------------------------------------------

def _venv_python() -> Optional[Path]:
    for cand in (REPO_DIR / "venv" / "bin" / "python3", REPO_DIR / ".venv" / "bin" / "python3"):
        if cand.exists():
            return cand
    return None


def _have_uv() -> bool:
    return shutil.which("uv") is not None


def phase_deps(opts: Options) -> PhaseResult:
    _phase(3, "deps")
    if opts.dry_run:
        _info("DRY-RUN skipping pip install")
        return PhaseResult(name="deps", ok=True)

    py = _venv_python()
    if py is None:
        _warn("creating project venv at ./venv via `python3 -m venv`")
        try:
            subprocess.run(
                [sys.executable, "-m", "venv", str(REPO_DIR / "venv")],
                check=True,
            )
        except subprocess.CalledProcessError as exc:
            _err(f"venv creation failed: {exc}")
            return PhaseResult(name="deps", ok=False, detail="venv create failed")
        py = _venv_python()
        if py is None:
            _err("venv created but python interpreter not found")
            return PhaseResult(name="deps", ok=False, detail="venv interpreter missing")

    # Prefer uv when available — significantly faster + better resolver.
    if _have_uv():
        cmd = ["uv", "pip", "install", "--python", str(py), "-e", str(REPO_DIR)]
    else:
        cmd = [str(py), "-m", "pip", "install", "-e", str(REPO_DIR)]

    _info("installing nima-core (editable) + dependencies")
    try:
        subprocess.run(cmd, check=True, cwd=REPO_DIR)
    except subprocess.CalledProcessError as exc:
        _err(f"install failed: {exc}")
        return PhaseResult(name="deps", ok=False, detail="pip install failed")

    # Verify sqlean + sqlite_vec import (P2 made these required hard).
    for mod in ("sqlean", "sqlite_vec", "nima_core"):
        try:
            subprocess.run([str(py), "-c", f"import {mod}"], check=True, capture_output=True)
            _ok(f"import {mod}")
        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or b"").decode(errors="replace").strip()
            _err(f"import {mod} failed: {stderr}")
            return PhaseResult(name="deps", ok=False, detail=f"missing: {mod}")
    return PhaseResult(name="deps", ok=True)


# ---------------------------------------------------------------------------
# Phase 4: schema migrations
# ---------------------------------------------------------------------------

def phase_migrations(opts: Options) -> PhaseResult:
    _phase(4, "migrations")
    py = _venv_python() or Path(sys.executable)
    if opts.dry_run:
        cmd = [str(py), "-m", "nima_core.storage.migrations.nima_runner", "--dry-run"]
        _info(f"DRY-RUN: {' '.join(cmd)}")
        try:
            subprocess.run(cmd, check=True, cwd=REPO_DIR, env={**os.environ, "PYTHONPATH": str(REPO_DIR)})
        except subprocess.CalledProcessError as exc:
            _err(f"migration dry-run failed: {exc}")
            return PhaseResult(name="migrations", ok=False)
        return PhaseResult(name="migrations", ok=True)

    cmd = [str(py), "-m", "nima_core.storage.migrations.nima_runner"]
    _info(f"running: {' '.join(cmd)}")
    try:
        subprocess.run(cmd, check=True, cwd=REPO_DIR, env={**os.environ, "PYTHONPATH": str(REPO_DIR)})
    except subprocess.CalledProcessError as exc:
        _err(f"migrations failed: {exc}")
        return PhaseResult(name="migrations", ok=False, detail="runner failed")
    _ok("migrations applied (or already up to date)")
    return PhaseResult(name="migrations", ok=True)


# ---------------------------------------------------------------------------
# Phase 5: plugin deployment
# ---------------------------------------------------------------------------

def phase_plugin(opts: Options) -> PhaseResult:
    _phase(5, "plugin")
    if not PLUGIN_SRC.is_dir():
        _err(f"plugin source missing: {PLUGIN_SRC}")
        return PhaseResult(name="plugin", ok=False, detail="no plugin source")
    EXT_DIR.mkdir(parents=True, exist_ok=True)
    EXT_DISABLED_DIR.mkdir(parents=True, exist_ok=True)

    if opts.dry_run:
        _info(f"DRY-RUN would copy {PLUGIN_SRC} → {PLUGIN_DST}")
        return PhaseResult(name="plugin", ok=True)

    # Stage the new plugin into a hidden sibling first, then swap. If
    # copytree fails after we've moved the live tree aside, the gateway
    # would otherwise be left with no plugin until the operator restored
    # by hand. This sequence keeps the live PLUGIN_DST present until the
    # new tree is fully on disk.
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    staging = EXT_DIR / f".nima-openclaw-plugin.staging-{stamp}"
    if staging.exists():
        shutil.rmtree(staging)
    try:
        shutil.copytree(PLUGIN_SRC, staging)
    except Exception:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise

    if PLUGIN_DST.exists():
        # Backups go to extensions-disabled/ — NOT extensions/ — because
        # openclaw scans every subdir of extensions/ for a manifest. A
        # `*.bak.setup-*/` sibling in extensions/ keeps its own
        # openclaw.plugin.json with id="nima-openclaw-plugin", which
        # collides with the live deploy and trips the gateway's
        # "duplicate plugin id detected" config warning.
        backup = EXT_DISABLED_DIR / f"nima-openclaw-plugin.bak.setup-{stamp}"
        shutil.move(str(PLUGIN_DST), str(backup))
        _info(f"backed up existing plugin → {backup.parent.name}/{backup.name}")

    try:
        shutil.move(str(staging), str(PLUGIN_DST))
    except Exception:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise
    _ok(f"copied plugin to {PLUGIN_DST}")

    # Migrate any pre-existing backups from extensions/ → extensions-disabled/.
    # Older setup.py runs (and ad-hoc operator backups) put `.bak.*`/
    # `.stale-*` siblings into extensions/, where openclaw discovers
    # them as duplicate plugin manifests. Move them out so the next
    # gateway start is clean. Only move plugin-named backups; never
    # touch anything else in extensions/.
    #
    # Snapshot iterdir() into a list because we mutate the directory
    # mid-iteration: depending on the filesystem, an open iterator can
    # skip entries when their parent directory is modified.
    for sibling in list(EXT_DIR.iterdir()):
        name = sibling.name
        if name == "nima-openclaw-plugin":
            continue  # the live deploy
        if not name.startswith("nima-openclaw-plugin."):
            continue
        if name.startswith(".nima-openclaw-plugin.staging-"):
            continue  # in-flight staging, leave alone
        # Suffix after the literal `nima-openclaw-plugin.` prefix.
        # Substring matching on `.bak` / `.stale` is too loose — it'd
        # also catch `nima-openclaw-plugin.bakery` or similar
        # non-backup names. Constrain to the actual shapes we emit:
        # `.bak.<anything>` and `.stale-<anything>`.
        suffix = name[len("nima-openclaw-plugin."):]
        if not (suffix.startswith("bak.") or suffix.startswith("stale-")):
            continue
        # Disambiguate against collisions in extensions-disabled/. We
        # try `<name>` first, then `<name>.relocated-<stamp>`, then
        # append a counter — the operator may have run setup.py twice
        # within the same second on a re-run, so the stamp alone isn't
        # always unique.
        target = EXT_DISABLED_DIR / name
        if target.exists():
            target = EXT_DISABLED_DIR / f"{name}.relocated-{stamp}"
            counter = 1
            while target.exists():
                target = EXT_DISABLED_DIR / (
                    f"{name}.relocated-{stamp}-{counter}"
                )
                counter += 1
        try:
            shutil.move(str(sibling), str(target))
            _dim(f"relocated {name} → {target.relative_to(OPENCLAW_HOME)}")
        except OSError as exc:
            _warn(f"could not relocate {name}: {exc}")

    # Sweep stale entries from extensions-disabled/ older than 14 days so
    # the disabled tree doesn't grow without bound either. Same
    # snapshot rule as above — we delete inside the loop.
    cutoff = datetime.now().timestamp() - 14 * 86400
    for sibling in list(EXT_DISABLED_DIR.iterdir()):
        if not sibling.name.startswith("nima-openclaw-plugin."):
            continue
        # stat() can race with another setup process or an operator
        # cleaning up by hand. Wrap the read so a lost race just
        # logs a warning instead of aborting the whole phase.
        try:
            stat_result = sibling.stat()
        except OSError as exc:
            _warn(f"could not stat {sibling.name}: {exc}")
            continue
        if sibling.is_dir() and stat_result.st_mtime < cutoff:
            try:
                shutil.rmtree(sibling)
                _dim(f"swept stale {EXT_DISABLED_DIR.name}/{sibling.name}")
            except OSError as exc:
                _warn(f"could not remove {sibling.name}: {exc}")
    return PhaseResult(name="plugin", ok=True)


# ---------------------------------------------------------------------------
# Phase 6: cron (template + render)
# ---------------------------------------------------------------------------

def phase_cron(opts: Options) -> PhaseResult:
    _phase(6, "cron")
    CRON_DIR.mkdir(parents=True, exist_ok=True)

    # Locate or seed the template.
    if CRON_TEMPLATE_SRC.exists():
        seed = CRON_TEMPLATE_SRC
    elif CRON_TEMPLATE_FALLBACK.exists():
        seed = CRON_TEMPLATE_FALLBACK
    else:
        _err(
            f"no cron template found at {CRON_TEMPLATE_SRC} or {CRON_TEMPLATE_FALLBACK}"
        )
        _dim("Place jobs.template.json under cron/ in the repo or in ~/.openclaw/cron/")
        return PhaseResult(name="cron", ok=False, detail="no template")

    # Seed the deployed template only when missing. The deployed template
    # is the operator-owned source-of-truth — re-copying the repo version
    # over it on every rerun would silently discard local schedule edits
    # and break the idempotent / no-clobber contract.
    if not CRON_TEMPLATE_FALLBACK.exists():
        if opts.dry_run:
            _info(f"DRY-RUN would seed {CRON_TEMPLATE_FALLBACK} from {seed}")
        else:
            shutil.copy2(seed, CRON_TEMPLATE_FALLBACK)
            _ok(f"installed template → {CRON_TEMPLATE_FALLBACK}")
    else:
        _info(f"template already in place at {CRON_TEMPLATE_FALLBACK} (preserving)")

    if opts.dry_run:
        _info("DRY-RUN skipping cron render")
        return PhaseResult(name="cron", ok=True)

    if not RENDER_SCRIPT.exists():
        _err(f"render script missing: {RENDER_SCRIPT}")
        return PhaseResult(name="cron", ok=False, detail="no render script")

    py = _venv_python() or Path(sys.executable)
    try:
        subprocess.run([str(py), str(RENDER_SCRIPT)], check=True)
    except subprocess.CalledProcessError as exc:
        _err(f"cron render failed: {exc}")
        return PhaseResult(name="cron", ok=False, detail="render failed")
    return PhaseResult(name="cron", ok=True)


# ---------------------------------------------------------------------------
# Phase 7: diagnostics --strict (final gate)
# ---------------------------------------------------------------------------

def phase_diagnostics(opts: Options) -> PhaseResult:
    _phase(7, "diagnostics")
    py = _venv_python() or Path(sys.executable)
    cmd = [str(py), "-m", "nima_core.diagnostics", "--strict"]
    if not _USE_COLOR:
        cmd.append("--no-color")
    _info(f"running: {' '.join(cmd)}")
    try:
        subprocess.run(
            cmd,
            check=True,
            cwd=REPO_DIR,
            env={**os.environ, "PYTHONPATH": str(REPO_DIR)},
        )
    except subprocess.CalledProcessError:
        _err("diagnostics --strict reported errors above. Fix and re-run setup.")
        return PhaseResult(name="diagnostics", ok=False, detail="strict gate failed")
    return PhaseResult(name="diagnostics", ok=True)


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

PHASES: List[Tuple[str, Callable[[Options], PhaseResult]]] = [
    ("sanity", phase_sanity),
    ("env", phase_env),
    ("deps", phase_deps),
    ("migrations", phase_migrations),
    ("plugin", phase_plugin),
    ("cron", phase_cron),
    ("diagnostics", phase_diagnostics),
]


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument(
        "--answer-file",
        type=Path,
        help="Dotenv-format file with non-interactive answers for missing env vars.",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Plan changes without writing anything.",
    )
    p.add_argument(
        "--non-interactive",
        action="store_true",
        help="Refuse to prompt; fail if any required env value is missing.",
    )
    p.add_argument(
        "--skip",
        action="append",
        default=[],
        choices=[name for name, _ in PHASES],
        help="Skip the named phase (repeatable).",
    )
    p.add_argument(
        "--list",
        action="store_true",
        help="List phases and exit.",
    )
    args = p.parse_args(argv)

    if args.list:
        for name, _ in PHASES:
            print(name)
        return 0

    opts = Options(
        dry_run=args.dry_run,
        answer_file=args.answer_file,
        skip=args.skip or [],
        non_interactive=args.non_interactive,
    )

    print(_color("nima-core setup orchestrator", _BOLD))
    print(_color(f"repo:    {REPO_DIR}", _DIM))
    print(_color(f"home:    {NIMA_HOME}", _DIM))
    print(_color(f"openclaw: {OPENCLAW_HOME}", _DIM))
    if opts.dry_run:
        print(_color("DRY-RUN — no changes will be written", _YELLOW))

    results: List[PhaseResult] = []
    for name, fn in PHASES:
        if opts.is_skipped(name):
            print(_color(f"\n━━ Phase: {name} ━━ skipped", _DIM))
            continue
        try:
            result = fn(opts)
        except Exception as exc:  # noqa: BLE001 — orchestrator boundary
            _err(f"phase {name} raised {type(exc).__name__}: {exc}")
            result = PhaseResult(name=name, ok=False, detail=str(exc))
        results.append(result)
        if not result.ok:
            print(_color(f"\nSetup halted at phase '{name}'.", _RED))
            break

    print()
    print(_color("━━ Summary ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━", _BOLD))
    for r in results:
        marker = _color("✅", _GREEN) if r.ok else _color("❌", _RED)
        line = f"  {marker} {r.name}"
        if r.detail and not r.ok:
            line += f" — {r.detail}"
        print(line)
    failed = [r for r in results if not r.ok]
    if failed:
        return 1
    print(_color("\nSetup complete. NIMA is ready.", _BOLD + _GREEN))
    return 0


if __name__ == "__main__":
    sys.exit(main())
