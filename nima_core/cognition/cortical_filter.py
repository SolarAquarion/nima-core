#!/usr/bin/env python3
"""
Cortical Pre-Filter Engine
==========================
Brain-inspired spatial filtering for NIMA's RRFRetriever.

Implements the MemPalace-inspired "Palace Metaphor" for spatial memory organization.
Provides ~34% recall boost (per MemPalace evidence) by filtering retrieval candidates
through brain-terminology metadata before RRF fusion.

Brain Terminology Mapping:
  - Frontal Lobe = wing (executive/project context)
  - Temporal Lobe = room (semantic topics)
  - Parietal Lobe = hall (spatial memory types / cortex classification)
  - Hippocampus = spatial query builder (constructs SQL)
  - Thalamus = routing/switching mechanism (detects brain regions from query)
  - Cortex = memory type class (facts/events/discoveries/preferences/advice)

Database Schema:
  memory_nodes has columns:
    - lobe TEXT (wing/top-level domain: project/person/workspace)
    - region TEXT (room/specific topic within lobe)
    - cortex TEXT (hall/memory type: facts/events/discoveries/preferences/advice)

Usage:
    from nima_core.cognition.cortical_filter import CorticalFilterEngine, HippocampalQueryBuilder

    # Detect brain regions from query
    engine = CorticalFilterEngine()
    frontal = engine.detect_frontal_lobe("How is David working on nima-core?")
    temporal = engine.detect_temporal_region("Tell me about the auth migration")
    parietal = engine.detect_parietal_hall("What decisions were made about deployment?")
    
    # Build spatial SQL query
    query_builder = HippocampalQueryBuilder()
    sql, params = query_builder.build_spatial_query(frontal, temporal, parietal)
    # → ("SELECT id FROM memory_nodes WHERE is_ghost = 0 AND lobe = ? AND cortex = ?", ["nova", "hall_facts"])

Author: NIMA 2.0 — Cortical Pre-Filter Implementation
Date: 2026-04-11
"""

import logging
import re
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------
# Keyword Patterns for Brain Region Detection
# --------------------------------------------------------------------------

# Frontal Lobe (Wing) — executive/project/person context
# Maps query keywords to database lobe values
FRONTAL_KEYWORDS = {
    # Personal context — matches person_* lobes in database
    "david": "person_David Dorta",
    "david dorta": "person_David Dorta",
    "melissa": "person_Melissa Dorta",
    "melissa dorta": "person_Melissa Dorta",
    "lilu": "person_Lilu",
    "nova": "person_nova",
    "stella": "stella",
    "luna": "luna",
    "corbin": "corbin",
    "diva": "diva",
    "vito": "vito",
    "ruby": "ruby",
    "korben": "korben",
    "openclaw": "openclaw",
    "user": "person_User",
    # Projects — map to general or specific lobes
    "nima": "general",
    "nima-core": "general",
    "nova-hive": "general",
    "driftwood": "general",
    "creotoolkit": "general",
    "clawwork": "general",
    "mempalace": "general",
    "trading": "general",
    "sonarqube": "general",
    "hive": "general",
    "anythingllm": "general",
    "lightrag": "general",
}

# Temporal Lobe (Room) — semantic topic detection
# Maps query keywords to database region values
TEMPORAL_KEYWORDS = {
    # Technical topics — matches database regions
    "rrf": "coding",
    "retrieval": "coding",
    "pipeline": "coding",
    "routing": "coding",
    "hive": "coding",
    "darwinism": "coding",
    "somni": "coding",
    "dream": "coding",
    "memory": "memory",
    "affective": "coding",
    "affect": "coding",
    "vec0": "coding",
    "vector": "coding",
    "embedding": "coding",
    "sqlite": "coding",
    "database": "coding",
    "db": "coding",
    "auth": "admin",
    "authentication": "admin",
    "clerk": "admin",
    "oauth": "admin",
    "jwt": "admin",
    "deploy": "admin",
    "deployment": "admin",
    "deploying": "admin",
    "docker": "admin",
    "ci/cd": "admin",
    "cicd": "admin",
    "test": "test",
    "testing": "test",
    "pytest": "test",
    "benchmark": "test",
    "benchmarking": "test",
    "performance": "coding",
    "optimization": "coding",
    "optimize": "coding",
    "review": "coding",
    "pr review": "coding",
    "pull request": "coding",
    "sonar": "coding",
    "lint": "coding",
    "ruff": "coding",
    "security": "admin",
    "secret": "admin",
    "vulnerability": "admin",
    "vuln": "admin",
    "scan": "admin",
    "finances": "finance",
    "money": "finance",
    "trading": "finance",
    "stock": "finance",
    "portfolio": "finance",
    "api": "api",
    "endpoint": "api",
    "rest": "api",
    "graphql": "api",
    "sql": "coding",
    "postgres": "coding",
    "schema": "coding",
    "frontend": "coding",
    "ui": "coding",
    "react": "coding",
    "typescript": "coding",
    "js": "coding",
    "ts": "coding",
    "backend": "coding",
    "server": "coding",
    "python": "coding",
    "flask": "coding",
    "fastapi": "coding",
    "admin": "admin",
    "config": "admin",
    "configuration": "admin",
    "learning": "learning",
    "study": "learning",
    "research": "research",
    "family": "family",
    "work": "work",
    "health": "health",
    "message": "message",
    "agent": "agent",
    "model": "model",
    "general": "general",
}

# Parietal Lobe (Hall/Cortex) — memory type classification
PARIETAL_KEYWORDS = {
    # hall_facts — decisions, facts, locked choices
    "decision": "hall_facts",
    "decided": "hall_facts",
    "decide": "hall_facts",
    "chose": "hall_facts",
    "choice": "hall_facts",
    "fact": "hall_facts",
    "facts": "hall_facts",
    "rule": "hall_facts",
    "configured": "hall_facts",
    "set up": "hall_facts",
    "setup": "hall_facts",
    # hall_events — sessions, milestones, debugging
    "event": "hall_events",
    "session": "hall_events",
    "milestone": "hall_events",
    "debug": "hall_events",
    "debugging": "hall_events",
    "bug": "hall_events",
    "error": "hall_events",
    "fixed": "hall_events",
    "issue": "hall_events",
    "happened": "hall_events",
    "occurred": "hall_events",
    # hall_discoveries — breakthroughs, insights
    "discovery": "hall_discoveries",
    "discovered": "hall_discoveries",
    "insight": "hall_discoveries",
    "insights": "hall_discoveries",
    "breakthrough": "hall_discoveries",
    "learned": "hall_discoveries",
    "found": "hall_discoveries",
    "realized": "hall_discoveries",
    "understand": "hall_discoveries",
    "pattern": "hall_discoveries",
    # hall_preferences — habits, likes, opinions
    "prefer": "hall_preferences",
    "preference": "hall_preferences",
    "like": "hall_preferences",
    "likes": "hall_preferences",
    "favorite": "hall_preferences",
    "habit": "hall_preferences",
    "opinion": "hall_preferences",
    "want": "hall_preferences",
    "wanted": "hall_preferences",
    "don't like": "hall_preferences",
    "dislike": "hall_preferences",
    # hall_advice — recommendations, solutions
    "advice": "hall_advice",
    "recommend": "hall_advice",
    "recommendation": "hall_advice",
    "solution": "hall_advice",
    "suggest": "hall_advice",
    "suggestion": "hall_advice",
    "tip": "hall_advice",
    "how to": "hall_advice",
    "best practice": "hall_advice",
}


# Relationship-question pattern: "who is X to you" / "what is X to you" / etc.
# These ask about a person's relationship TO the current user, not about
# the person themselves. Requires cross-persona routing.
_RELATIONSHIP_PATTERNS = [
    re.compile(r"\bwho\s+is\s+\w+\s+to\s+you\b", re.IGNORECASE),
    re.compile(r"\bwhat\s+is\s+\w+\s+to\s+you\b", re.IGNORECASE),
    re.compile(r"\bhow\s+do\s+you\s+know\s+\w+\b", re.IGNORECASE),
    re.compile(r"\btell\s+me\s+about\s+\w+\b", re.IGNORECASE),
    re.compile(r"\bwhat\s+do\s+you\s+know\s+about\s+\w+\b", re.IGNORECASE),
]


class CorticalFilterEngine:
    """
    Detect brain regions (wing/room/hall) from natural language queries.

    Uses keyword matching, regex patterns, and simple heuristics to map
    natural language queries to brain-spatial metadata fields.
    
    Relationship-question handling:
        Queries like "Who is Melissa to you?" ask about a person from the
        *relationship* perspective (what is their relationship to the current
        user?). These require cross-persona routing — we search the SPEAKER'S
        lobe for memories that mention the subject, not the SUBJECT'S lobe
        for memories they created about themselves.
    """

    def __init__(
        self,
        frontal_keywords: Optional[Dict[str, str]] = None,
        temporal_keywords: Optional[Dict[str, str]] = None,
        parietal_keywords: Optional[Dict[str, str]] = None,
    ) -> None:
        """
        Args:
            frontal_keywords:  Query keyword → wing mapping (default: FRONTAL_KEYWORDS)
            temporal_keywords: Query keyword → room mapping (default: TEMPORAL_KEYWORDS)
            parietal_keywords: Query keyword → hall mapping (default: PARIETAL_KEYWORDS)
        """
        self._frontal = frontal_keywords or FRONTAL_KEYWORDS
        self._temporal = temporal_keywords or TEMPORAL_KEYWORDS
        self._parietal = parietal_keywords or PARIETAL_KEYWORDS

        # Pre-compile regex patterns for efficiency
        self._frontal_pattern = re.compile(
            r"\b(" + "|".join(re.escape(k) for k in self._frontal.keys()) + r")\b",
            re.IGNORECASE,
        )
        self._temporal_pattern = re.compile(
            r"\b(" + "|".join(re.escape(k) for k in self._temporal.keys()) + r")\b",
            re.IGNORECASE,
        )
        self._parietal_pattern = re.compile(
            r"\b(" + "|".join(re.escape(k) for k in self._parietal.keys()) + r")\b",
            re.IGNORECASE,
        )

    def detect_frontal_lobe(self, query: str) -> Optional[str]:
        """
        Detect frontal lobe (wing) from query.

        The frontal lobe handles executive function — project context,
        person identity, workspace boundaries.

        Args:
            query: Natural language query string.

        Returns:
            Wing identifier (e.g., "david", "nima-core", "nova") or None.
        """
        if not query:
            return None

        query_lower = query.lower()

        # Relationship-question check: "who is X to you" asks about a person
        # from the relationship perspective — route to SPEAKER's lobe (cross-persona).
        for pattern in _RELATIONSHIP_PATTERNS:
            if pattern.search(query):
                # Extract person keyword — handle all 5 registered relationship patterns:
                # 1. "who is X to you"        → group 1
                # 2. "what is X to you"       → group 1
                # 3. "how do you know X"      → group 1 (negative lookahead blocks "about")
                # 4. "tell me about X"        → group 2
                # 5. "what do you know about X" → group 2
                #
                # Note: "how do you know about X" is NOT a relationship query
                # (it's asking about knowledge with a topic), so we use a negative
                # lookahead to only capture "how do you know <word>" when <word>
                # is NOT "about".
                person_match = re.search(
                    r"\b(?:who|what)\s+is\s+(\w+)\s+to\s+you\b"
                    r"|how\s+do\s+you\s+know\s+(?!about\b)(\w+)"
                    r"|\b(?:tell\s+me|what\s+do\s+you\s+know)\s+about\s+(\w+)",
                    query,
                    re.IGNORECASE,
                )
                if person_match:
                    person_keyword = (
                        person_match.group(1)
                        or person_match.group(2)
                        or person_match.group(3)
                    ).lower()
                    # Map to speaker's lobe: the lobe associated with the CURRENT USER.
                    # Use the 'user' keyword as the default speaker lobe (generic identity).
                    # Callers with multi-user setups should pass speaker_lobe explicitly.
                    # For relationship questions about X, we want the SPEAKER's lobe,
                    # not X's lobe (which would give X's memories about X).
                    speaker_lobe = self._frontal.get("user")
                    if speaker_lobe and person_keyword in self._frontal:
                        detected_subject = self._frontal[person_keyword]
                        logger.debug(
                            "[CorticalFilter] Relationship question about '%s' — "
                            "routing to speaker lobe '%s' (cross-persona routing, "
                            "not subject lobe '%s')",
                            person_keyword, speaker_lobe, detected_subject,
                        )
                        return speaker_lobe

        # First pass: exact keyword match
        matches = self._frontal_pattern.findall(query_lower)
        if matches:
            # Return the first match (highest priority)
            keyword = matches[0].lower()
            wing = self._frontal.get(keyword)
            if wing:
                logger.debug(
                    "[CorticalFilter] Frontal lobe detected: wing=%s (from keyword '%s')",
                    wing,
                    keyword,
                )
                return wing

        # Heuristic: extract potential project names from quoted strings
        quoted = re.findall(r'"([^"]*)"', query)
        if quoted:
            # Check if quoted text matches a known wing
            for text in quoted:
                text_lower = text.lower()
                if text_lower in self._frontal:
                    wing = self._frontal[text_lower]
                    logger.debug(
                        "[CorticalFilter] Frontal lobe from quoted text: wing=%s",
                        wing,
                    )
                    return wing

        return None

    def detect_temporal_region(self, query: str) -> Optional[str]:
        """
        Detect temporal region (room) from query.

        The temporal lobe handles semantic topics — what the query is
        *about* in terms of subject matter.

        Args:
            query: Natural language query string.

        Returns:
            Room identifier (e.g., "auth-migration", "deployment", "testing") or None.
        """
        if not query:
            return None

        query_lower = query.lower()
        matches = self._temporal_pattern.findall(query_lower)

        if not matches:
            return None

        # Count keyword frequency — return the most frequent room
        room_counts: Dict[str, int] = {}
        for keyword in matches:
            keyword_lower = keyword.lower()
            room = self._temporal.get(keyword_lower)
            if room:
                room_counts[room] = room_counts.get(room, 0) + 1

        if room_counts:
            # Return the room with the highest keyword count
            dominant_room = max(room_counts, key=room_counts.get)
            logger.debug(
                "[CorticalFilter] Temporal region detected: room=%s (keywords=%s)",
                dominant_room,
                room_counts[dominant_room],
            )
            return dominant_room

        return None

    def detect_parietal_hall(self, query: str) -> Optional[str]:
        """
        Detect parietal hall (cortex/memory type) from query.

        The parietal lobe classifies memory types — factual knowledge,
        episodic events, discovered insights, personal preferences,
        or actionable advice.

        Args:
            query: Natural language query string.

        Returns:
            Hall identifier (e.g., "hall_facts", "hall_events",
            "hall_discoveries", "hall_preferences", "hall_advice") or None.
        """
        if not query:
            return None

        query_lower = query.lower()
        matches = self._parietal_pattern.findall(query_lower)

        if not matches:
            return None

        # Count hall frequency
        hall_counts: Dict[str, int] = {}
        for keyword in matches:
            keyword_lower = keyword.lower()
            hall = self._parietal.get(keyword_lower)
            if hall:
                hall_counts[hall] = hall_counts.get(hall, 0) + 1

        if hall_counts:
            dominant_hall = max(hall_counts, key=hall_counts.get)
            logger.debug(
                "[CorticalFilter] Parietal hall detected: hall=%s (keywords=%s)",
                dominant_hall,
                hall_counts[dominant_hall],
            )
            return dominant_hall

        return None

    def detect_all_regions(self, query: str) -> Dict[str, Optional[str]]:
        """
        Detect all brain regions from a single query in one pass.

        Args:
            query: Natural language query string.

        Returns:
            Dictionary with keys: "wing", "room", "hall"
        """
        return {
            "wing": self.detect_frontal_lobe(query),
            "room": self.detect_temporal_region(query),
            "hall": self.detect_parietal_hall(query),
        }


class HippocampalQueryBuilder:
    """
    Build SQL queries for brain-spatial memory filtering.

    The hippocampus constructs spatial queries that filter memory_nodes
    by brain-spatial metadata (wing/room/hall) before retrieval.
    """

    def __init__(self) -> None:
        """Initialize the Hippocampal query builder."""
        pass

    def build_spatial_query(
        self,
        wing: Optional[str] = None,
        room: Optional[str] = None,
        hall: Optional[str] = None,
    ) -> Tuple[Optional[str], List[str]]:
        """
        Build a SQL query that filters memory_nodes by brain-spatial metadata.

        Args:
            wing:  Frontal lobe (project/person/workspace context)
            room:  Temporal region (semantic topic)
            hall:  Parietal hall (memory type: facts/events/discoveries/preferences/advice)

        Returns:
            Tuple of (WHERE clause SQL, parameter list ready for execute).
            Returns (None, []) if no filters are provided (global search).

        Example:
            sql, params = builder.build_spatial_query(
                wing="nova", hall="hall_facts"
            )
            # → ("lobe = ? AND cortex = ?", ["nova", "hall_facts"])

            rows = conn.execute(
                "SELECT id FROM memory_nodes WHERE is_ghost = 0 AND " + sql,
                params,
            ).fetchall()
        """
        if not any([wing, room, hall]):
            return None, []

        clauses: List[str] = ["is_ghost = 0"]
        params: List[str] = []

        if wing:
            clauses.append("lobe = ?")
            params.append(wing)

        if room:
            clauses.append("region = ?")
            params.append(room)

        if hall:
            clauses.append("cortex = ?")
            params.append(hall)

        sql = " AND ".join(clauses)
        logger.debug(
            "[HippocampalQueryBuilder] Built spatial query: SQL='%s' params=%s",
            sql,
            params,
        )
        return sql, params

    def build_full_select(
        self,
        wing: Optional[str] = None,
        room: Optional[str] = None,
        hall: Optional[str] = None,
        columns: str = "id",
        order_by: str = "timestamp DESC",
        limit: Optional[int] = None,
    ) -> Tuple[str, List[str]]:
        """
        Build a complete SELECT query with spatial filtering.

        Args:
            wing:  Frontal lobe filter
            room:  Temporal region filter
            hall:  Parietal hall filter
            columns: Column list (default: "id")
            order_by: ORDER BY clause (default: "timestamp DESC")
            limit: Maximum rows to return

        Returns:
            Tuple of (full SQL query, parameter list)

        Example:
            sql, params = builder.build_full_select(
                wing="david", hall="hall_facts", limit=10
            )
            # → (
            #     "SELECT id FROM memory_nodes WHERE is_ghost = 0 AND lobe = ? AND cortex = ? ORDER BY timestamp DESC LIMIT 10",
            #     ["david", "hall_facts"],
            #   )
        """
        where_clause, params = self.build_spatial_query(wing, room, hall)

        if where_clause is None:
            # Global search — no spatial filters
            sql = f"SELECT {columns} FROM memory_nodes WHERE is_ghost = 0 ORDER BY {order_by}"
            if limit:
                sql += f" LIMIT {limit}"
            return sql, []

        # Add ORDER BY and LIMIT
        sql = f"SELECT {columns} FROM memory_nodes WHERE {where_clause} ORDER BY {order_by}"
        if limit:
            sql += f" LIMIT {limit}"

        return sql, params


# --------------------------------------------------------------------------
# Convenience: Thalamus Router (combines filter + query builder)
# --------------------------------------------------------------------------


def thalamic_route(query: str) -> Tuple[Optional[str], List[str]]:
    """
    End-to-end thalamic routing: detect brain regions from query and
    build spatial SQL query.

    Args:
        query: Natural language query string.

    Returns:
        Tuple of (WHERE clause SQL, parameter list) for spatial filtering.
    """
    engine = CorticalFilterEngine()
    regions = engine.detect_all_regions(query)

    builder = HippocampalQueryBuilder()
    return builder.build_spatial_query(
        wing=regions["wing"],
        room=regions["room"],
        hall=regions["hall"],
    )
