"""
Affective Knowledge Graph Integration
=====================================
Next-generation affective core that deeply integrates with NIMA's
Knowledge Graph and unified memory system.

Architecture: Affect-guided retrieval, emotional entity associations,
Hebbian affective learning, and cross-gateway emotional awareness.
"""

from __future__ import annotations

import json
import time
from typing import Dict, List, Optional, Tuple, Any
from dataclasses import dataclass
import numpy as np

from contextlib import closing

from nima_core.storage.open import open_nima_db


# Panksepp 7-affect order
AFFECTS = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"]
AFFECT_INDEX = {name: i for i, name in enumerate(AFFECTS)}


@dataclass
class AffectiveEntityProfile:
    """
    Emotional associations for a specific entity.

    Example: Entity "David" might evoke:
        - High CARE (0.8) — caring relationship
        - Moderate SEEKING (0.5) — curious about updates
        - Low FEAR (0.1) — comfortable presence
    """

    entity_id: int
    entity_name: str
    entity_type: str  # "person", "project", "concept"

    # Affective vector (7D) — how this entity makes the agent FEEL
    # Learned over time through interactions
    affect_signature: np.ndarray

    # Context-specific affects (varies by situation)
    contextual_affects: Dict[str, np.ndarray]  # {"work": [...], "play": [...]}

    # Interaction history summary
    total_interactions: int
    positive_ratio: float  # How often interactions are positive
    last_interaction: float  # Timestamp

    def to_dict(self) -> Dict:
        return {
            "entity_id": self.entity_id,
            "entity_name": self.entity_name,
            "entity_type": self.entity_type,
            "affect_signature": self.affect_signature.tolist(),
            "contextual_affects": {
                k: v.tolist() for k, v in self.contextual_affects.items()
            },
            "total_interactions": self.total_interactions,
            "positive_ratio": self.positive_ratio,
            "last_interaction": self.last_interaction,
        }


class AffectiveKnowledgeGraph:
    """
    Knowledge Graph with affective dimensions.

    Entities aren't just nodes — they have emotional resonance.
    This enables affect-guided queries like:
    - "Show me memories that would comfort me" (high CARE)
    - "What makes me excited?" (high SEEKING + PLAY)
    - "Who should I avoid today?" (entity evokes high FEAR)
    """

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = db_path
        self._entity_profiles: Dict[int, AffectiveEntityProfile] = {}

    def get_entity_affect(self, entity_id: int) -> Optional[np.ndarray]:
        """Get the affective signature of an entity."""
        if entity_id in self._entity_profiles:
            return self._entity_profiles[entity_id].affect_signature

        # Load from DB
        if self.db_path:
            with closing(open_nima_db(self.db_path)) as conn:
                row = conn.execute(
                    """
                    SELECT affect_signature FROM entity_affective_profiles
                    WHERE entity_id = ?
                    """,
                    (entity_id,),
                ).fetchone()
                if row:
                    return np.array(json.loads(row[0]), dtype=np.float32)
        return None

    def update_entity_affect(
        self,
        entity_id: int,
        interaction_affect: np.ndarray,
        outcome: str,  # "positive", "negative", "neutral"
    ) -> None:
        """
        Update entity's affective profile based on interaction.

        Hebbian learning: If interacting with David while happy
        leads to good outcomes, strengthen David→PLAY association.
        """
        profile = self._entity_profiles.get(entity_id)
        if not profile:
            return

        # Learning rate based on outcome
        learning_rate = {
            "positive": 0.15,
            "neutral": 0.05,
            "negative": -0.10,  # Reduce association
        }.get(outcome, 0.05)

        # Update signature with moving average
        profile.affect_signature = (
            1 - learning_rate
        ) * profile.affect_signature + learning_rate * interaction_affect
        profile.total_interactions += 1
        profile.last_interaction = time.time()

        # Update positive ratio
        if outcome == "positive":
            profile.positive_ratio = (
                (profile.total_interactions - 1) * profile.positive_ratio + 1
            ) / profile.total_interactions
        elif outcome == "negative":
            profile.positive_ratio = (
                (profile.total_interactions - 1) * profile.positive_ratio
            ) / profile.total_interactions

    def find_affectively_similar_entities(
        self, target_affect: np.ndarray, top_k: int = 5
    ) -> List[Tuple[int, float]]:
        """
        Find entities that evoke similar emotional responses.

        Example: "I'm feeling nostalgic (high PANIC + SEEKING)")
        → Returns entities associated with that feeling
        """
        similarities = []
        for entity_id, profile in self._entity_profiles.items():
            sim = self._cosine_similarity(target_affect, profile.affect_signature)
            similarities.append((entity_id, sim))

        similarities.sort(key=lambda x: x[1], reverse=True)
        return similarities[:top_k]

    def _cosine_similarity(self, a: np.ndarray, b: np.ndarray) -> float:
        return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-8))


class AffectiveMemoryRetriever:
    """
    Memory retrieval guided by current affective state.

    Instead of just semantic similarity, considers:
    - "What memories match how I'm feeling?"
    - "What memories would shift my affect toward baseline?"
    - "What past experiences involved these entities in this emotional context?"
    """

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = db_path
        self.affective_kg = AffectiveKnowledgeGraph(db_path)

    def retrieve_affectively_resonant(
        self,
        current_affect: np.ndarray,
        target_affect: Optional[np.ndarray] = None,
        top_k: int = 10,
    ) -> List[Dict[str, Any]]:
        """
        Retrieve memories that resonate with or shift toward target affect.

        Modes:
        - target_affect=None: Match current (find similar memories)
        - target_affect=baseline: Find restorative memories
        - target_affect=specific: Find memories that evoke that feeling
        """
        if not self.db_path:
            return []

        with closing(open_nima_db(self.db_path)) as conn:
            rows = conn.execute(
                """
                SELECT m.id, m.text, m.timestamp, ma.affect_vector
                FROM memory_nodes m
                JOIN memory_affective_tags ma ON m.id = ma.memory_id
                WHERE ma.affect_vector IS NOT NULL
                ORDER BY m.timestamp DESC
                LIMIT 1000
                """
            ).fetchall()

        scored_memories = []
        for row in rows:
            memory_id, text, timestamp, affect_json = row
            memory_affect = np.array(json.loads(affect_json), dtype=np.float32)

            if target_affect is not None:
                # Score: how close is this memory to target affect?
                score = self._affect_similarity(memory_affect, target_affect)
            else:
                # Score: how similar to current affect?
                score = self._affect_similarity(memory_affect, current_affect)

            scored_memories.append(
                {
                    "id": memory_id,
                    "text": text,
                    "timestamp": timestamp,
                    "affect_match_score": score,
                    "stored_affect": memory_affect,
                }
            )

        scored_memories.sort(key=lambda x: x["affect_match_score"], reverse=True)
        return scored_memories[:top_k]

    def retrieve_emotionally_contextual(
        self,
        entity_id: int,
        desired_affect: Optional[np.ndarray] = None,
        top_k: int = 10,
    ) -> List[Dict[str, Any]]:
        """
        Retrieve memories about an entity, filtered by emotional context.

        "Show me times when David made me happy" vs
        "Show me times when David frustrated me"
        """
        if not self.db_path:
            return []

        # Find memories involving this entity
        with closing(open_nima_db(self.db_path)) as conn:
            rows = conn.execute(
                """
                SELECT m.id, m.text, ma.affect_vector
                FROM memory_nodes m
                JOIN memory_entities me ON m.id = me.memory_id
                JOIN memory_affective_tags ma ON m.id = ma.memory_id
                WHERE me.entity_id = ? AND ma.affect_vector IS NOT NULL
                """,
                (entity_id,),
            ).fetchall()

        if desired_affect is None:
            # Return all with affect info
            return [
                {
                    "id": row[0],
                    "text": row[1],
                    "affect": np.array(json.loads(row[2]), dtype=np.float32),
                }
                for row in rows
            ]

        # Filter and score by desired affect
        scored = []
        for row in rows:
            memory_id, text, affect_json = row
            affect = np.array(json.loads(affect_json), dtype=np.float32)
            score = self._affect_similarity(affect, desired_affect)
            scored.append(
                {
                    "id": memory_id,
                    "text": text,
                    "affect": affect,
                    "match_score": score,
                }
            )

        scored.sort(key=lambda x: x["match_score"], reverse=True)
        return scored[:top_k]

    def _affect_similarity(self, a: np.ndarray, b: np.ndarray) -> float:
        """Weighted cosine similarity emphasizing emotional alignment."""
        # Weight dominant affects more heavily
        weights = np.array([1.0] * 7)  # Could be tuned
        weighted_a = a * weights
        weighted_b = b * weights
        return float(
            np.dot(weighted_a, weighted_b)
            / (np.linalg.norm(weighted_a) * np.linalg.norm(weighted_b) + 1e-8)
        )


class HebbianAffectiveLearner:
    """
    Learns which affective responses lead to positive outcomes.

    Reinforces patterns like:
    - "When user is sad, responding with CARE leads to good conversations"
    - "When discussing bugs, showing RAGE leads to frustration"
    - "Playful responses with this user work well"
    """

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = db_path
        # Pattern: (user_affect, response_affect, context) -> outcome
        self._response_patterns: Dict[str, Dict] = {}
        self._load_from_db()

    def record_interaction(
        self,
        user_affect: np.ndarray,
        response_affect: np.ndarray,
        context: Dict[str, Any],  # Entities, topics, etc.
        outcome: str,  # "positive", "negative", "neutral"
        engagement_score: float,  # 0-1, how engaged user became
    ) -> None:
        """
        Record an interaction for learning.

        Pattern key: simplified affect + context hash
        """
        # Simplify affects to dominant + secondary
        user_sig = self._affect_signature(user_affect)
        response_sig = self._affect_signature(response_affect)

        pattern_key = f"{user_sig}-to-{response_sig}-{context.get('topic', 'general')}"

        if pattern_key not in self._response_patterns:
            self._response_patterns[pattern_key] = {
                "count": 0,
                "positive_count": 0,
                "total_engagement": 0.0,
                "user_sig": user_sig,
                "response_sig": response_sig,
                "topic": context.get("topic", "general"),
            }

        pattern = self._response_patterns[pattern_key]
        pattern["count"] += 1
        pattern["total_engagement"] += engagement_score

        if outcome == "positive":
            pattern["positive_count"] += 1

        self._save_pattern_to_db(pattern_key)

    def get_optimal_response_affect(
        self, user_affect: np.ndarray, context: Dict[str, Any]
    ) -> np.ndarray:
        """
        Suggest optimal affective stance for response.

        Returns affect vector that historically leads to positive outcomes
        given current user affect and context.
        """
        user_sig = self._affect_signature(user_affect)
        topic = context.get("topic", "general")

        # Find patterns with this user affect signature
        candidates = []
        for key, pattern in self._response_patterns.items():
            if key.startswith(f"{user_sig}-to-") and key.endswith(f"-{topic}"):
                success_rate = pattern["positive_count"] / pattern["count"]
                avg_engagement = pattern["total_engagement"] / pattern["count"]

                # Extract response signature from key
                response_sig = key.split("-to-")[1].rsplit("-", 1)[0]

                candidates.append(
                    {
                        "response_sig": response_sig,
                        "success_rate": success_rate,
                        "avg_engagement": avg_engagement,
                        "count": pattern["count"],
                    }
                )

        if not candidates:
            # Default: match user's dominant affect for rapport
            return user_affect

        # Weight by success rate and sample size
        candidates.sort(
            key=lambda x: x["success_rate"] * 0.6 + x["avg_engagement"] * 0.4,
            reverse=True,
        )

        best = candidates[0]
        return self._signature_to_affect(best["response_sig"])

    def _load_from_db(self) -> None:
        """Populate _response_patterns from the response_patterns table."""
        if not self.db_path:
            return
        try:
            with closing(open_nima_db(self.db_path)) as conn:
                rows = conn.execute(
                    """
                    SELECT pattern_key, user_affect_sig, response_affect_sig,
                           context_topic, occurrence_count, positive_count,
                           total_engagement
                    FROM response_patterns
                    """
                ).fetchall()
            for row in rows:
                key, user_sig, response_sig, topic, count, pos_count, engagement = row
                self._response_patterns[key] = {
                    "count": count,
                    "positive_count": pos_count,
                    "total_engagement": engagement,
                    "user_sig": user_sig,
                    "response_sig": response_sig,
                    "topic": topic,
                }
        except Exception:
            # DB may not exist yet or table missing — start with empty patterns
            pass

    def _save_pattern_to_db(self, pattern_key: str) -> None:
        """Persist a single pattern to the response_patterns table."""
        if not self.db_path:
            return
        pattern = self._response_patterns.get(pattern_key)
        if pattern is None:
            return
        try:
            now = int(time.time())
            with closing(open_nima_db(self.db_path)) as conn:
                conn.execute(
                    """
                    INSERT INTO response_patterns
                        (pattern_key, user_affect_sig, response_affect_sig,
                         context_topic, occurrence_count, positive_count,
                         total_engagement, first_seen, last_seen)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(pattern_key) DO UPDATE SET
                        occurrence_count = excluded.occurrence_count,
                        positive_count   = excluded.positive_count,
                        total_engagement = excluded.total_engagement,
                        last_seen        = excluded.last_seen
                    """,
                    (
                        pattern_key,
                        pattern.get("user_sig", ""),
                        pattern.get("response_sig", ""),
                        pattern.get("topic", "general"),
                        pattern["count"],
                        pattern["positive_count"],
                        pattern["total_engagement"],
                        now,
                        now,
                    ),
                )
                conn.commit()
        except Exception:
            # Never let DB errors crash the learner
            pass

    def _affect_signature(self, affect: np.ndarray) -> str:
        """Create simplified signature for pattern matching."""
        dominant, val = AFFECTS[int(np.argmax(affect))], float(np.max(affect))
        return f"{dominant}-{val:.1f}"

    def _signature_to_affect(self, sig: str) -> np.ndarray:
        """Convert signature back to affect vector."""
        # Parse "SEEKING-0.8"
        parts = sig.split("-")
        if len(parts) == 2:
            affect_name = parts[0]
            intensity = float(parts[1])
            idx = AFFECT_INDEX.get(affect_name, 0)
            vec = np.zeros(7, dtype=np.float32)
            vec[idx] = intensity
            return vec
        return np.zeros(7, dtype=np.float32)


class FederationAffectiveState:
    """
    Share and receive affective states across gateways.

    Enables emotional awareness at scale:
    - "Gateway A is experiencing high load stress"
    - "Gateway B is in a playful mood"
    - Adjust queries/responses based on collective emotional climate
    """

    def __init__(self, gateway_id: str) -> None:
        self.gateway_id = gateway_id
        self.neighbor_states: Dict[str, np.ndarray] = {}
        self.collective_affect: np.ndarray = np.zeros(7, dtype=np.float32)

    def update_neighbor_state(self, gateway_id: str, affect: np.ndarray) -> None:
        """Receive affective state from another gateway."""
        self.neighbor_states[gateway_id] = affect
        self._recalculate_collective()

    def _recalculate_collective(self) -> None:
        """Calculate collective emotional state of the network."""
        if not self.neighbor_states:
            return

        all_affects = list(self.neighbor_states.values())
        self.collective_affect = np.mean(all_affects, axis=0)

    def get_collective_dominant(self) -> Tuple[str, float]:
        """Get dominant affect across the entire network."""
        idx = int(np.argmax(self.collective_affect))
        return AFFECTS[idx], float(self.collective_affect[idx])

    def should_be_cautious(self) -> bool:
        """Check if network is in a stressed state."""
        # High FEAR or RAGE in collective state
        return (
            self.collective_affect[AFFECT_INDEX["FEAR"]] > 0.5
            or self.collective_affect[AFFECT_INDEX["RAGE"]] > 0.4
        )


# =============================================================================
# INTEGRATION EXAMPLE
# =============================================================================


def example_next_gen_affective_retrieval() -> List[Dict[str, Any]]:
    """
    Example: Affect-guided memory retrieval.
    """
    # Current emotional state
    current_affect = np.array([0.2, 0.1, 0.6, 0.1, 0.3, 0.5, 0.2], dtype=np.float32)
    # High FEAR and PANIC — agent is anxious

    retriever = AffectiveMemoryRetriever()

    # Find memories that would be comforting (high CARE)
    comforting_affect = np.array([0.3, 0.0, 0.1, 0.2, 0.9, 0.1, 0.4], dtype=np.float32)

    memories = retriever.retrieve_affectively_resonant(
        current_affect=current_affect, target_affect=comforting_affect, top_k=5
    )

    print(f"Found {len(memories)} comforting memories")
    for mem in memories:
        print(f"  [{mem['affect_match_score']:.2f}] {mem['text'][:50]}...")

    return memories


if __name__ == "__main__":
    # Run example
    example_next_gen_affective_retrieval()
