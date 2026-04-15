#!/usr/bin/env python3
"""
Cortical Pre-Filter Engine
==========================
Brain-inspired spatial filtering for NIMA's RRFRetriever.

Implements the MemPalace-inspired "Palace Metaphor" for spatial memory organization.
Provides ~34% recall boost (per MemPalace evidence) by filtering retrieval candidates
through brain-terminology metadata before RRF fusion.

Brain Terminology Mapping:
  - Frontal Lobe = lobe (executive/project context)
  - Temporal Lobe = region (semantic topics)
  - Parietal Lobe = cortex (spatial memory types / cortex classification)
  - Hippocampus = spatial query builder (constructs SQL)
  - Thalamus = routing/switching mechanism (detects brain regions from query)
  - Cortex = memory type class (facts/events/discoveries/preferences/advice)

Database Schema:
  memory_nodes has columns:
    - lobe TEXT (top-level domain: project/person/workspace)
    - region TEXT (specific topic within lobe)
    - cortex TEXT (memory type: facts/events/discoveries/preferences/advice)

Usage:
    from nima_core.cognition.cortical_filter import CorticalFilterEngine, HippocampalQueryBuilder

    # Detect brain regions from query
    engine = CorticalFilterEngine()
    frontal = engine.detect_frontal_lobe("How is David working on nima-core?")
    temporal = engine.detect_temporal_region("Tell me about the auth migration")
    parietal = engine.detect_parietal_cortex("What decisions were made about deployment?")

    # Build spatial SQL query
    query_builder = HippocampalQueryBuilder()
    sql, params = query_builder.build_spatial_query(frontal, temporal, parietal)
    # → ("SELECT id FROM memory_nodes WHERE is_ghost = 0 AND lobe = ? AND cortex = ?", ["nova", "facts"])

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

# Parietal Lobe (Cortex) — memory type classification
PARIETAL_KEYWORDS = {
    # facts — decisions, facts, locked choices
    "decision": "facts",
    "decided": "facts",
    "decide": "facts",
    "chose": "facts",
    "choice": "facts",
    "fact": "facts",
    "facts": "facts",
    "rule": "facts",
    "configured": "facts",
    "set up": "facts",
    "setup": "facts",
    # events — sessions, milestones, debugging
    "event": "events",
    "session": "events",
    "milestone": "events",
    "debug": "events",
    "debugging": "events",
    "bug": "events",
    "error": "events",
    "fixed": "events",
    "issue": "events",
    "happened": "events",
    "occurred": "events",
    # discoveries — breakthroughs, insights
    "discovery": "discoveries",
    "discovered": "discoveries",
    "insight": "discoveries",
    "insights": "discoveries",
    "breakthrough": "discoveries",
    "learned": "discoveries",
    "found": "discoveries",
    "realized": "discoveries",
    "understand": "discoveries",
    "pattern": "discoveries",
    # preferences — habits, likes, opinions
    "prefer": "preferences",
    "preference": "preferences",
    "like": "preferences",
    "likes": "preferences",
    "favorite": "preferences",
    "habit": "preferences",
    "opinion": "preferences",
    "want": "preferences",
    "wanted": "preferences",
    "don't like": "preferences",
    "dislike": "preferences",
    # advice — recommendations, solutions
    "advice": "advice",
    "recommend": "advice",
    "recommendation": "advice",
    "solution": "advice",
    "suggest": "advice",
    "suggestion": "advice",
    "tip": "advice",
    "how to": "advice",
    "best practice": "advice",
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
    Detect brain regions (lobe/region/cortex) from natural language queries.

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
            frontal_keywords:  Query keyword → lobe mapping (default: FRONTAL_KEYWORDS)
            temporal_keywords: Query keyword → region mapping (default: TEMPORAL_KEYWORDS)
            parietal_keywords: Query keyword → cortex mapping (default: PARIETAL_KEYWORDS)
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
        Detect frontal lobe from query.

        The frontal lobe handles executive function — project context,
        person identity, workspace boundaries.

        Args:
            query: Natural language query string.

        Returns:
            Lobe identifier (e.g., "person_David Dorta", "person_nova", "general") or None.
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
            lobe = self._frontal.get(keyword)
            if lobe:
                logger.debug(
                    "[CorticalFilter] Frontal lobe detected: lobe=%s (from keyword '%s')",
                    lobe,
                    keyword,
                )
                return lobe

        # Heuristic: extract potential project names from quoted strings
        quoted = re.findall(r'"([^"]*)"', query)
        if quoted:
            # Check if quoted text matches a known lobe
            for text in quoted:
                text_lower = text.lower()
                if text_lower in self._frontal:
                    lobe = self._frontal[text_lower]
                    logger.debug(
                        "[CorticalFilter] Frontal lobe from quoted text: lobe=%s",
                        lobe,
                    )
                    return lobe

        return None

    def detect_temporal_region(self, query: str) -> Optional[str]:
        """
        Detect temporal region from query.

        The temporal lobe handles semantic topics — what the query is
        *about* in terms of subject matter.

        Args:
            query: Natural language query string.

        Returns:
            Region identifier (e.g., "admin", "test", "general") or None.
        """
        if not query:
            return None

        query_lower = query.lower()
        matches = self._temporal_pattern.findall(query_lower)

        if not matches:
            return None

        # Count keyword frequency — return the most frequent region
        region_counts: Dict[str, int] = {}
        for keyword in matches:
            keyword_lower = keyword.lower()
            region = self._temporal.get(keyword_lower)
            if region:
                region_counts[region] = region_counts.get(region, 0) + 1

        if region_counts:
            # Return the region with the highest keyword count
            dominant_region = max(region_counts, key=region_counts.get)
            logger.debug(
                "[CorticalFilter] Temporal region detected: region=%s (keywords=%s)",
                dominant_region,
                region_counts[dominant_region],
            )
            return dominant_region

        return None

    def detect_parietal_cortex(self, query: str) -> Optional[str]:
        """
        Detect parietal cortex (memory type) from query.

        The parietal lobe classifies memory types — factual knowledge,
        episodic events, discovered insights, personal preferences,
        or actionable advice.

        Args:
            query: Natural language query string.

        Returns:
            Cortex identifier (e.g., "facts", "events",
            "discoveries", "preferences", "advice") or None.
        """
        if not query:
            return None

        query_lower = query.lower()
        matches = self._parietal_pattern.findall(query_lower)

        if not matches:
            return None

        # Count cortex frequency
        cortex_counts: Dict[str, int] = {}
        for keyword in matches:
            keyword_lower = keyword.lower()
            cortex = self._parietal.get(keyword_lower)
            if cortex:
                cortex_counts[cortex] = cortex_counts.get(cortex, 0) + 1

        if cortex_counts:
            dominant_cortex = max(cortex_counts, key=cortex_counts.get)
            logger.debug(
                "[CorticalFilter] Parietal cortex detected: cortex=%s (keywords=%s)",
                dominant_cortex,
                cortex_counts[dominant_cortex],
            )
            return dominant_cortex

        return None

    def detect_all_regions(self, query: str) -> Dict[str, Optional[str]]:
        """
        Detect all brain regions from a single query in one pass.

        Results are memoized in a per-instance LRU so repeated
        queries skip the three sub-detections (which each walk
        regex/trie structures).

        Args:
            query: Natural language query string.

        Returns:
            Dictionary with keys: "lobe", "region", "cortex"
        """
        cache = getattr(self, "_detect_cache", None)
        order = getattr(self, "_detect_cache_order", None)
        if cache is None:
            cache = {}
            order = []
            self._detect_cache = cache
            self._detect_cache_order = order
        hit = cache.get(query)
        if hit is not None:
            return hit
        result = {
            "lobe": self.detect_frontal_lobe(query),
            "region": self.detect_temporal_region(query),
            "cortex": self.detect_parietal_cortex(query),
        }
        cache[query] = result
        order.append(query)
        if len(order) > 128:
            evict = order.pop(0)
            cache.pop(evict, None)
        return result


class HippocampalQueryBuilder:
    """
    Build SQL queries for brain-spatial memory filtering.

    The hippocampus constructs spatial queries that filter memory_nodes
    by brain-spatial metadata (lobe/region/cortex) before retrieval.
    """

    def __init__(self) -> None:
        """Initialize the Hippocampal query builder."""
        pass

    def build_spatial_query(
        self,
        lobe: Optional[str] = None,
        region: Optional[str] = None,
        cortex: Optional[str] = None,
    ) -> Tuple[Optional[str], List[str]]:
        """
        Build a SQL query that filters memory_nodes by brain-spatial metadata.

        Args:
            lobe:   Frontal lobe (project/person/workspace context)
            region: Temporal region (semantic topic)
            cortex: Parietal cortex (memory type: facts/events/discoveries/preferences/advice)

        Returns:
            Tuple of (WHERE clause SQL, parameter list ready for execute).
            Returns (None, []) if no filters are provided (global search).

        Example:
            sql, params = builder.build_spatial_query(
                lobe="nova", cortex="facts"
            )
            # → ("lobe = ? AND cortex = ?", ["nova", "facts"])

            rows = conn.execute(
                "SELECT id FROM memory_nodes WHERE is_ghost = 0 AND " + sql,
                params,
            ).fetchall()
        """
        if not any([lobe, region, cortex]):
            return None, []

        clauses: List[str] = ["is_ghost = 0"]
        params: List[str] = []

        if lobe:
            clauses.append("lobe = ?")
            params.append(lobe)

        if region:
            clauses.append("region = ?")
            params.append(region)

        if cortex:
            clauses.append("cortex = ?")
            params.append(cortex)

        sql = " AND ".join(clauses)
        logger.debug(
            "[HippocampalQueryBuilder] Built spatial query: SQL='%s' params=%s",
            sql,
            params,
        )
        return sql, params

    def build_full_select(
        self,
        lobe: Optional[str] = None,
        region: Optional[str] = None,
        cortex: Optional[str] = None,
        columns: str = "id",
        order_by: str = "timestamp DESC",
        limit: Optional[int] = None,
    ) -> Tuple[str, List[str]]:
        """
        Build a complete SELECT query with spatial filtering.

        Args:
            lobe:   Frontal lobe filter
            region: Temporal region filter
            cortex: Parietal cortex filter
            columns: Column list (default: "id")
            order_by: ORDER BY clause (default: "timestamp DESC")
            limit: Maximum rows to return

        Returns:
            Tuple of (full SQL query, parameter list)

        Example:
            sql, params = builder.build_full_select(
                lobe="david", cortex="facts", limit=10
            )
            # → (
            #     "SELECT id FROM memory_nodes WHERE is_ghost = 0 AND lobe = ? AND cortex = ? ORDER BY timestamp DESC LIMIT 10",
            #     ["david", "facts"],
            #   )
        """
        where_clause, params = self.build_spatial_query(lobe, region, cortex)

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
        lobe=regions["lobe"],
        region=regions["region"],
        cortex=regions["cortex"],
    )
