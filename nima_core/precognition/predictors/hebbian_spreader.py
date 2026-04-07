"""HebbianSpreader - Spreading activation over Hebbian edges.

Uses memory node co-strengthening edges for 1-hop activation spreading.
Currently dormant (0 edges in production) -- gated behind readiness check.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class HebbianSpreader:
    """Generate predictions via 1-hop spreading activation on Hebbian edges."""

    def check_readiness(self, conn: sqlite3.Connection) -> bool:
        """Check if enough Hebbian edges exist for meaningful predictions.

        Args:
            conn: SQLite connection to the unified database.

        Returns:
            True if hebbian_edges count > 100.
        """
        try:
            row = conn.execute("SELECT COUNT(*) FROM hebbian_edges").fetchone()
            count = row[0] if row else 0
            return count > 100
        except sqlite3.OperationalError:
            # Table doesn't exist
            return False

    def predict(
        self,
        conn: sqlite3.Connection,
        active_node_ids: List[int],
        node_to_entity: Optional[Dict[int, str]] = None,
    ) -> Any:
        """Generate predictions by spreading activation from active nodes.

        Args:
            conn: SQLite connection to the unified database.
            active_node_ids: Memory node IDs (integers) to spread from.

        Returns:
            PredictionResult with Hebbian activation predictions.
        """
        from nima_core.precognition.predictors import PredictionResult

        if not active_node_ids:
            return PredictionResult(source="hebbian")

        if not self.check_readiness(conn):
            return PredictionResult(source="hebbian")

        predictions: List[Dict[str, Any]] = []
        seen_neighbors: set = set()

        for node_id in active_node_ids:
            # Forward direction: node_a -> node_b
            self._spread_direction(
                conn, node_id, "node_a", "node_b",
                predictions, seen_neighbors, node_to_entity,
            )
            # Reverse direction: node_b -> node_a
            self._spread_direction(
                conn, node_id, "node_b", "node_a",
                predictions, seen_neighbors, node_to_entity,
            )

        # Sort by confidence descending
        predictions.sort(key=lambda p: p["confidence"], reverse=True)

        return PredictionResult(source="hebbian", predictions=predictions)

    _VALID_COLS = frozenset({"node_a", "node_b"})

    def _spread_direction(
        self,
        conn: sqlite3.Connection,
        node_id: int,
        from_col: str,
        to_col: str,
        predictions: List[Dict[str, Any]],
        seen: set,
        node_to_entity: Optional[Dict[int, str]] = None,
    ) -> None:
        """Spread activation in one direction along Hebbian edges."""
        # Allowlist validation to prevent SQL injection via column names
        if from_col not in self._VALID_COLS or to_col not in self._VALID_COLS:
            raise ValueError(f"Invalid column names: {from_col}, {to_col}")
        # nosec S608 — column names validated via allowlist above; node_id bound as param
        query = f"""
            SELECT he.{to_col} AS neighbor, he.weight, e.name AS entity_name
            FROM hebbian_edges he
            JOIN memory_entities me ON me.memory_id = he.{to_col}
            JOIN entities e ON e.id = me.entity_id
            WHERE he.{from_col} = ? AND he.weight > 0.05
            ORDER BY he.weight DESC LIMIT 10
        """
        try:
            rows = conn.execute(query, (node_id,)).fetchall()  # nosec S608
        except sqlite3.OperationalError:
            return

        for neighbor_id, weight, entity_name in rows:
            dedup_key = (neighbor_id, entity_name)
            if dedup_key in seen:
                continue
            seen.add(dedup_key)

            predictions.append({
                "what": f"{entity_name} activated via Hebbian association",
                "who": entity_name,
                "confidence": round(min(weight, 1.0), 4),
                "prediction_type": "hebbian",
                "trigger_entities": [node_to_entity.get(node_id, str(node_id))] if node_to_entity else [str(node_id)],
                "source_pattern": f"hebbian:{node_id}->{neighbor_id}",
                "explanation": (
                    f"Hebbian edge weight {weight:.3f} from node "
                    f"{node_id} to {neighbor_id} ({entity_name})"
                ),
            })
