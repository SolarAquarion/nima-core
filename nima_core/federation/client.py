"""NIMA Federation Client — Fan-out queries to multiple gateway memories.

This module implements the federation layer for querying across multiple
NIMA gateway memories. It is plug-and-play — local memory works without it.

Usage:
    from nima_core.federation.client import FederationClient

    client = FederationClient()

    # Query all gateways
    results = client.query_federated("David's NIMA project updates")

    # Hybrid: local first, then federated
    results = client.query_hybrid("AtlasDB bug fix", local_results=3)
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import requests

from nima_core.config import NIMA_DB_PATH
from nima_core.storage.unified_db import get_unified_conn, unified_retrieve
from nima_core.embeddings import embed

from .registry import Gateway, GatewayRegistry, get_gateway_id_from_env

logger = logging.getLogger(__name__)

DEFAULT_LOCAL_TOP_K = 7
DEFAULT_FEDERATED_TOP_K = 5
DEFAULT_TIMEOUT_MS = 5000


@dataclass(frozen=True)
class FederatedMemoryResult:
    """A memory result from a specific gateway."""

    gateway_id: str
    gateway_label: str
    memory_id: int
    score: float
    content: str
    timestamp: int
    metadata: Dict[str, Any]
    source: str = "federated"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "gateway_id": self.gateway_id,
            "gateway_label": self.gateway_label,
            "memory_id": self.memory_id,
            "score": self.score,
            "content": self.content,
            "timestamp": self.timestamp,
            "metadata": self.metadata,
            "source": self.source,
        }


class FederationClient:
    """Client for querying multiple gateway memories.

    This client fans out queries to multiple NIMA gateways and merges results.
    It handles timeouts, failures gracefully, and maintains source attribution.

    If no registry is configured, it falls back to local-only queries.
    """

    def __init__(
        self,
        registry: Optional[GatewayRegistry] = None,
        local_gateway_id: Optional[str] = None,
    ) -> None:
        self.registry = registry or GatewayRegistry()
        self.local_gateway_id = local_gateway_id or get_gateway_id_from_env()
        self._session = requests.Session()
        self._session.headers.update({"Content-Type": "application/json"})

    def query_local(
        self,
        query: str,
        top_k: int = DEFAULT_LOCAL_TOP_K,
        query_vec: Optional[List[float]] = None,
    ) -> List[FederatedMemoryResult]:
        """Query only the local gateway memory."""
        if query_vec is None and query:
            query_vec = embed(query)

        conn = get_unified_conn()
        try:
            results = unified_retrieve(conn, query, query_vec, limit=top_k)
            return [
                FederatedMemoryResult(
                    gateway_id=self.local_gateway_id,
                    gateway_label="Local",
                    memory_id=r["id"],
                    score=r.get("rrf_score", 0.5),
                    content=r["text"],
                    timestamp=int(time.time() * 1000),
                    metadata={"layer": r.get("layer"), "who": r.get("who")},
                    source="local",
                )
                for r in results
            ]
        finally:
            conn.close()

    def _query_gateway(
        self,
        gateway: Gateway,
        query: str,
        query_vec: Optional[List[float]],
        top_k: int,
    ) -> Tuple[str, List[FederatedMemoryResult]]:
        """Query a single gateway. Returns (gateway_id, results)."""
        if gateway.gateway_id == self.local_gateway_id:
            # Local query - use direct connection
            return (gateway.gateway_id, self.query_local(query, top_k, query_vec))

        # Remote query - HTTP API call
        try:
            url = f"{gateway.memory_url}/retrieve"
            payload = {
                "query": query,
                "topK": top_k,
            }
            if query_vec:
                payload["query_vec"] = query_vec

            response = self._session.post(
                url,
                json=payload,
                timeout=gateway.timeout_ms / 1000,
            )
            response.raise_for_status()
            data = response.json()

            results = [
                FederatedMemoryResult(
                    gateway_id=gateway.gateway_id,
                    gateway_label=gateway.label,
                    memory_id=r.get("id", 0),
                    score=r.get("score", 0.5),
                    content=r.get("text", ""),
                    timestamp=r.get("timestamp", int(time.time() * 1000)),
                    metadata=r.get("metadata", {}),
                    source="federated",
                )
                for r in data.get("results", [])
            ]
            return (gateway.gateway_id, results)

        except Exception as e:
            logger.warning("Gateway %s query failed: %s", gateway.gateway_id, e)
            return (gateway.gateway_id, [])

    def query_federated(
        self,
        query: str,
        top_k: int = DEFAULT_FEDERATED_TOP_K,
        include_local: bool = True,
    ) -> List[FederatedMemoryResult]:
        """Query all enabled gateways and merge results.

        Args:
            query: The search query
            top_k: Results per gateway before merging
            include_local: Whether to include local gateway

        Returns:
            Merged and ranked results from all gateways
        """
        if not self.registry.is_federated():
            logger.debug("Federation not configured — using local only")
            return self.query_local(query, top_k)

        gateways = self.registry.get_enabled_gateways()
        if not include_local:
            gateways = [g for g in gateways if g.gateway_id != self.local_gateway_id]

        if not gateways:
            return self.query_local(query, top_k)

        query_vec = embed(query) if query else None

        # Fan out queries in parallel
        all_results: List[FederatedMemoryResult] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
            futures = {
                executor.submit(self._query_gateway, gw, query, query_vec, top_k): gw
                for gw in gateways
            }

            for future in concurrent.futures.as_completed(futures):
                gateway = futures[future]
                try:
                    _, results = future.result()
                    all_results.extend(results)
                except Exception as e:
                    logger.warning("Gateway %s failed: %s", gateway.gateway_id, e)

        # Merge and rank
        return self._merge_results(all_results, top_k * len(gateways))

    def query_hybrid(
        self,
        query: str,
        local_results: int = 3,
        federated_top_k: int = DEFAULT_FEDERATED_TOP_K,
        confidence_threshold: float = 0.5,
    ) -> List[FederatedMemoryResult]:
        """Hybrid query: local first, federated if needed.

        Strategy:
        1. Query local memory
        2. If local results are confident enough, return them
        3. Otherwise, query federation and merge

        Args:
            query: Search query
            local_results: Number of local results to fetch initially
            federated_top_k: Results per gateway in federation
            confidence_threshold: Minimum score to accept local-only

        Returns:
            Results from local or merged local+federated
        """
        # Step 1: Local query
        local = self.query_local(query, local_results)
        if not local:
            logger.debug("Local empty — widening to federation")
            return self.query_federated(query, federated_top_k)

        # Step 2: Check confidence
        best_score = max(r.score for r in local) if local else 0
        if best_score >= confidence_threshold:
            logger.debug("Local confidence %.2f sufficient", best_score)
            return local

        # Step 3: Widen to federation
        logger.debug("Local confidence %.2f low — federating", best_score)
        federated = self.query_federated(query, federated_top_k, include_local=False)

        # Merge local + federated
        combined = list(local) + list(federated)
        return self._merge_results(combined, len(combined))

    def _merge_results(
        self,
        results: List[FederatedMemoryResult],
        limit: int,
    ) -> List[FederatedMemoryResult]:
        """Merge and rank results from multiple gateways.

        Ranking formula:
        - 70% similarity score
        - 20% recency
        - 10% source priority
        """
        if not results:
            return []

        # Get gateway priorities for weighting
        priorities = {
            gw.gateway_id: gw.priority for gw in self.registry.get_enabled_gateways()
        }
        max_priority = max(priorities.values()) if priorities else 100

        now = int(time.time() * 1000)
        max_age = 30 * 24 * 60 * 60 * 1000  # 30 days in ms

        scored = []
        seen = set()

        for r in results:
            # Deduplicate by content hash
            content_hash = hash(r.content[:100])
            if content_hash in seen:
                continue
            seen.add(content_hash)

            # Normalize components
            similarity = r.score  # 0-1
            age = max(0, now - r.timestamp)
            recency = max(0, 1 - (age / max_age))  # 1 = fresh, 0 = old
            priority = priorities.get(r.gateway_id, 50) / max_priority

            # Combined score
            final_score = (similarity * 0.7) + (recency * 0.2) + (priority * 0.1)

            scored.append((final_score, r))

        # Sort by score descending
        scored.sort(key=lambda x: x[0], reverse=True)

        return [r for _, r in scored[:limit]]
