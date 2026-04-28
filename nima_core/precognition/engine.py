"""NIMA Precognition engine — orchestrates RetrospectiveScanner and FollowUpStore.

Usage:
    from nima_core.precognition import NimaPrecognition

    pc = NimaPrecognition()
    pc.run_mining_cycle()        # cron: scan memories, store follow-up items
    briefing = pc.inject("")     # session start: return briefing string or ""
"""
from __future__ import annotations

import logging
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Optional

from nima_core.config import NIMA_DB_PATH
from nima_core.storage.open import open_nima_db

from .circuit_breaker import CircuitBreaker
from .context_generator import get_session_briefing
from .retrospective_scanner import RetrospectiveScanner
from .storage import FollowUpStore, PrecognitionStorage

logger = logging.getLogger(__name__)


class NimaPrecognition:
    """Thin orchestrator: scanner → store → briefing.

    Backwards-compat shims are provided for the old PatternMiner-based API
    so existing tests and callers do not break during the transition.
    """

    def __init__(
        self,
        db_path: Optional[str] = None,
        lookback_days: int = 14,
        batch_size: int = 40,
        **_kwargs: Any,  # absorb legacy constructor args without error
    ):
        self.db_path = Path(db_path).expanduser() if db_path else Path(NIMA_DB_PATH).expanduser()
        self.lookback_days = lookback_days
        self.batch_size = batch_size
        # precog_db_path kept as alias for backwards compat
        self.precog_db_path = self.db_path
        self._breaker = CircuitBreaker(name="precognition")

        # Backwards-compat lazy-init sentinels expected by legacy tests
        self._storage: Optional[PrecognitionStorage] = None
        self._miner: Optional[Any] = None
        self._predictor: Optional[Any] = None

    # ── Backwards-compat property ────────────────────────────────────────────

    @property
    def storage(self) -> PrecognitionStorage:
        """Lazy-init PrecognitionStorage (backwards compat)."""
        if self._storage is None:
            self._storage = PrecognitionStorage(db_path=self.precog_db_path)
        return self._storage

    # ── Context manager ──────────────────────────────────────────────────────

    def __enter__(self) -> "NimaPrecognition":
        return self

    def __exit__(self, *_: Any) -> None:
        if self._storage is not None:
            try:
                self._storage.close()
            except Exception:
                pass
            self._storage = None
        self._miner = None
        self._predictor = None

    # ── Primary API ──────────────────────────────────────────────────────────

    def run_mining_cycle(self) -> Dict[str, Any]:
        """Scan recent memories and store extracted follow-up items."""
        def _scan() -> Dict[str, Any]:
            scanner = RetrospectiveScanner(
                db_path=self.db_path,
                lookback_days=self.lookback_days,
                batch_size=self.batch_size,
            )
            items = scanner.scan()
            if not items:
                return {"status": "no_signal", "stored": 0, "reason": "no follow-up items found"}
            store = FollowUpStore(self.db_path)
            stored = store.store_items(items)
            return {"status": "ok", "found": len(items), "stored": stored, "reason": "ok"}

        try:
            result = self._breaker.call(_scan)
            return result if result is not None else {"status": "error", "error": "circuit open", "reason": "circuit open"}
        except Exception as e:
            logger.error("run_mining_cycle failed: %s", e)
            return {"status": "error", "error": str(e), "reason": str(e)}

    def inject(self, task: str = "", **_kwargs: Any) -> str:
        """Return session briefing string, or task unchanged if nothing to surface."""
        try:
            store = FollowUpStore(self.db_path)
            briefing = get_session_briefing(store)
            if briefing:
                return briefing + ("\n\n" + task if task else "")
        except Exception as e:
            logger.warning("inject: briefing failed: %s", e)
        return task

    def assess_readiness(self) -> Dict[str, Any]:
        """Minimal readiness check for backwards-compat with __main__.py."""
        try:
            with closing(open_nima_db(self.db_path)) as conn:
                count = conn.execute("SELECT COUNT(*) FROM memory_nodes WHERE is_ghost = 0").fetchone()[0]
            return {"ready": count > 0, "memory_count": count, "reason": "ok" if count > 0 else "no memories"}
        except Exception as e:
            return {"ready": False, "memory_count": 0, "reason": str(e)}

    def cleanup_expired(self) -> int:
        """No-op — items age out at query time. Kept for backwards compat."""
        return 0

    # ── Backwards-compat stubs ───────────────────────────────────────────────

    def mine_patterns(self) -> List[Dict[str, Any]]:
        """Backwards-compat stub: old PatternMiner.mine_patterns() surface.

        The new engine uses RetrospectiveScanner inside run_mining_cycle().
        This stub allows legacy callers to continue functioning; it returns
        an empty list since pattern-based mining is superseded.
        """
        logger.debug("mine_patterns() called on new engine — returning []")
        return []
