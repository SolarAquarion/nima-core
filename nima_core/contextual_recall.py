"""
NIMA Contextual Recall
======================
Fetches memory clusters with narrative context instead of flat memory text.

Transforms isolated memory nodes into contextual stories by traversing
the graph to find related memories (what led to this, what followed).

Usage:
    from nima_core.contextual_recall import ContextualRecall
    
    recall = ContextualRecall(db_path="~/.nima/memory/nima.db")
    
    # Get memory with context
    context = recall.get_memory_cluster(memory_id=12345, max_hops=2)
    # Returns: "On March 20th, David asked about system audits... 
    #          This led to checking gateway status..."

Author: Korben (Lilu's Engineer)
Date: March 26, 2026
"""

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple, Any

logger = logging.getLogger(__name__)

HAS_LADYBUG = False
logger.warning("LadybugDB deprecated — contextual recall disabled (migrate to unified DB)")


class MemoryCluster:
    """Represents a cluster of related memories forming a narrative."""
    
    def __init__(self, central_memory: Dict[str, Any]):
        self.central = central_memory
        self.related: List[Dict[str, Any]] = []
        self.conversation_context: Optional[Dict] = None
    
    def add_related(self, memory: Dict[str, Any], relation: str, direction: str):
        """Add a related memory with its relationship type."""
        self.related.append({
            "memory": memory,
            "relation": relation,
            "direction": direction  # 'before' or 'after'
        })
    
    def to_narrative(self, max_tokens: int = 300) -> str:
        """Convert cluster to a narrative string."""
        if not self.central:
            return ""
        
        parts = []
        
        # Sort related memories by timestamp
        sorted_related = sorted(
            self.related,
            key=lambda x: x["memory"].get("timestamp", 0)
        )
        
        # Build timeline
        timeline = []
        
        # Add memories that came before (triggers)
        before_memories = [r for r in sorted_related if r["direction"] == "before"]
        for rel in before_memories[-2:]:  # Last 2 before
            mem = rel["memory"]
            who = mem.get("who", "unknown")
            if who == "self":
                continue  # Skip agent-generated content
            text = self._clean_text(mem.get("text", ""))
            if text:
                timeline.append((mem.get("timestamp"), who, text, "before"))
        
        # Add central memory
        central_who = self.central.get("who", "unknown")
        if central_who != "self":
            central_text = self._clean_text(self.central.get("text", ""))
            if central_text:
                timeline.append((
                    self.central.get("timestamp"),
                    central_who,
                    central_text,
                    "central"
                ))
        
        # Add memories that came after (responses)
        after_memories = [r for r in sorted_related if r["direction"] == "after"]
        for rel in after_memories[:2]:  # First 2 after
            mem = rel["memory"]
            who = mem.get("who", "unknown")
            if who == "self":
                continue
            text = self._clean_text(mem.get("text", ""))
            if text:
                timeline.append((mem.get("timestamp"), who, text, "after"))
        
        if not timeline:
            return ""
        
        # Sort by timestamp
        timeline.sort(key=lambda x: x[0] if x[0] else 0)
        
        # Build narrative
        narrative_parts = []
        
        for i, (ts, who, text, position) in enumerate(timeline):
            # Format timestamp
            if ts:
                dt = datetime.fromtimestamp(ts / 1000)
                time_str = dt.strftime("%B %d")
            else:
                time_str = "Previously"
            
            # Format who
            who_str = who if who != "unknown" else ""
            
            # Build sentence based on position
            if position == "before":
                if who_str:
                    sentence = f"Earlier on {time_str}, {who_str} mentioned: {text}"
                else:
                    sentence = f"Earlier on {time_str}: {text}"
            elif position == "after":
                if who_str:
                    sentence = f"This led to {who_str} following up with: {text}"
                else:
                    sentence = f"This led to: {text}"
            else:  # central
                if who_str:
                    sentence = f"On {time_str}, {who_str} asked about: {text}"
                else:
                    sentence = f"On {time_str}: {text}"
            
            narrative_parts.append(sentence)
        
        # Join and truncate
        narrative = " ".join(narrative_parts)
        
        # Rough token estimation (4 chars per token)
        if len(narrative) > max_tokens * 4:
            narrative = narrative[:max_tokens * 4 - 3] + "..."
        
        return narrative
    
    def _clean_text(self, text: str) -> str:
        """Clean memory text for narrative."""
        if not text:
            return ""
        
        # Strip thinking tags
        import re
        text = re.sub(r'<think>.*?</think>', '', text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r'<reasoning>.*?</reasoning>', '', text, flags=re.DOTALL | re.IGNORECASE)
        
        # Remove metadata markers
        text = re.sub(r'\[NIMA RECALL\].*?(\n|$)', '', text)
        text = re.sub(r'layer=\w+', '', text)
        text = re.sub(r'who=\w+', '', text)
        
        # Truncate long text
        text = text.strip()
        if len(text) > 200:
            text = text[:197] + "..."
        
        return text


class ContextualRecall:
    """
    Contextual memory recall with graph traversal.
    
    Instead of returning isolated memory text, fetches the memory
    cluster (central memory + related memories) and formats as narrative.
    """
    
    def __init__(self, db_path: Optional[str] = None):
        """
        Initialize contextual recall.
        
        Args:
            db_path: Path to unified NIMA database. Falls back to legacy
                     ladybug.lbug if nima.db doesn't exist (transitional).
        """
        if db_path:
            self.db_path = str(Path(db_path).expanduser())
        else:
            default_db = Path("~/.nima/memory/nima.db").expanduser()
            legacy_db = Path("~/.nima/memory/ladybug.lbug").expanduser()
            # TODO: Remove legacy fallback after all instances have migrated to nima.db
            self.db_path = str(default_db if default_db.exists() else legacy_db)
    
    def get_memory_cluster(
        self,
        memory_id: int,
        max_hops: int = 2,
        exclude_self: bool = True
    ) -> Optional[MemoryCluster]:
        """
        Fetch a memory and its related memories as a cluster.
        
        Args:
            memory_id: ID of the central memory
            max_hops: How many hops to traverse (1-3 recommended)
            exclude_self: Filter out who:self (agent-generated) content
            
        Returns:
            MemoryCluster with central memory and related context
        """
        if not HAS_LADYBUG:
            logger.warning("LadybugDB not available")
            return None
        
        try:
            db = lb.Database(self.db_path)
            conn = lb.Connection(db)
            try:
                conn.execute("LOAD VECTOR")
            except Exception:
                pass
            
            # Fetch central memory
            central = self._fetch_memory(conn, memory_id)
            if not central:
                return None
            
            # Skip if self-generated and exclude_self is True
            if exclude_self and central.get("who") == "self":
                return None
            
            cluster = MemoryCluster(central)
            
            # Traverse graph for related memories
            visited = {memory_id}
            self._traverse_graph(conn, cluster, memory_id, visited, max_hops, exclude_self)
            
            return cluster
            
        except Exception as e:
            logger.error(f"Failed to fetch memory cluster: {e}")
            return None
    
    def _fetch_memory(self, conn, memory_id: int) -> Optional[Dict]:
        """Fetch a single memory by ID."""
        try:
            rows = list(conn.execute(
                'MATCH (m:MemoryNode) '
                'WHERE m.id = $id '
                'RETURN m.id, m.text, m.timestamp, m.layer, m.who, m.conversation_id',
                {"id": memory_id}
            ))
            
            if not rows:
                return None
            
            row = rows[0]
            return {
                "id": row[0],
                "text": row[1],
                "timestamp": row[2],
                "layer": row[3],
                "who": row[4],
                "conversation_id": row[5]
            }
        except Exception as e:
            logger.error(f"Failed to fetch memory {memory_id}: {e}")
            return None
    
    def _traverse_graph(
        self,
        conn,
        cluster: MemoryCluster,
        memory_id: int,
        visited: Set[int],
        max_hops: int,
        exclude_self: bool,
        current_hop: int = 0
    ):
        """Recursively traverse the graph to find related memories."""
        if current_hop >= max_hops:
            return
        
        try:
            # Query for related memories via relates_to edges
            # Look for both incoming and outgoing relationships
            rows = list(conn.execute(
                'MATCH (m:MemoryNode)-[r:relates_to]-(n:MemoryNode) '
                'WHERE m.id = $id AND n.is_ghost = false '
                'RETURN n.id, n.text, n.timestamp, n.layer, n.who, r.relation, r.weight',
                {"id": memory_id}
            ))
            
            for row in rows:
                related_id = row[0]
                if related_id in visited:
                    continue
                
                visited.add(related_id)
                
                who = row[4]
                if exclude_self and who == "self":
                    continue
                
                related_mem = {
                    "id": related_id,
                    "text": row[1],
                    "timestamp": row[2],
                    "layer": row[3],
                    "who": who
                }
                
                relation = row[5] or "related"
                
                # Determine direction based on timestamps
                central_ts = cluster.central.get("timestamp", 0) or 0
                related_ts = row[2] or 0
                
                if related_ts < central_ts:
                    direction = "before"
                elif related_ts > central_ts:
                    direction = "after"
                else:
                    direction = "concurrent"
                
                cluster.add_related(related_mem, relation, direction)
                
                # Recurse for deeper hops
                self._traverse_graph(
                    conn, cluster, related_id, visited,
                    max_hops, exclude_self, current_hop + 1
                )
                
        except Exception as e:
            logger.error(f"Graph traversal failed at hop {current_hop}: {e}")
    
    def recall_with_context(
        self,
        query: str,
        max_results: int = 3,
        max_hops: int = 2,
        max_tokens_per_cluster: int = 250
    ) -> List[str]:
        """
        Search for memories and return them with contextual narratives.
        
        Args:
            query: Search query text
            max_results: Number of memory clusters to return
            max_hops: Graph traversal depth
            max_tokens_per_cluster: Approximate token limit per narrative
            
        Returns:
            List of contextual narrative strings
        """
        if not HAS_LADYBUG:
            return []
        
        try:
            db = lb.Database(self.db_path)
            conn = lb.Connection(db)
            try:
                conn.execute("LOAD VECTOR")
            except Exception:
                pass
            
            # Search for matching memories using vector similarity
            # Note: This requires the embedding to be computed
            rows = list(conn.execute(
                'MATCH (m:MemoryNode) '
                'WHERE m.is_ghost = false AND m.who != "self" '
                'RETURN m.id, m.text, m.timestamp, m.layer, m.who '
                'LIMIT 100'  # Get candidates for filtering
            ))
            
            # Score and filter candidates
            candidates = []
            for row in rows:
                mem_id, text, ts, layer, who = row
                if not text or who == "self":
                    continue
                    
                # Simple text similarity scoring
                score = self._score_relevance(query, text)
                if score > 0.1:
                    candidates.append((mem_id, score))
            
            # Sort by score and take top N
            candidates.sort(key=lambda x: x[1], reverse=True)
            top_candidates = candidates[:max_results]
            
            # Fetch clusters for each
            narratives = []
            for mem_id, score in top_candidates:
                cluster = self.get_memory_cluster(mem_id, max_hops)
                if cluster:
                    narrative = cluster.to_narrative(max_tokens_per_cluster)
                    if narrative:
                        narratives.append(narrative)
            
            return narratives
            
        except Exception as e:
            logger.error(f"Contextual recall failed: {e}")
            return []
    
    def _score_relevance(self, query: str, text: str) -> float:
        """Simple relevance scoring between query and text."""
        if not query or not text:
            return 0.0
        
        query_words = set(query.lower().split())
        text_words = set(text.lower().split())
        
        if not query_words:
            return 0.0
        
        overlap = query_words & text_words
        return len(overlap) / len(query_words)


# Convenience function for direct usage
def recall_context(
    memory_id: int,
    db_path: Optional[str] = None,
    max_hops: int = 2
) -> Optional[str]:
    """
    Get contextual narrative for a specific memory.
    
    Args:
        memory_id: Memory ID to contextualize
        db_path: Path to unified NIMA database
        max_hops: Graph traversal depth
        
    Returns:
        Narrative string or None
    """
    recall = ContextualRecall(db_path)
    cluster = recall.get_memory_cluster(memory_id, max_hops)
    if cluster:
        return cluster.to_narrative()
    return None


if __name__ == "__main__":
    # CLI for testing
    import argparse
    
    parser = argparse.ArgumentParser(description="Contextual memory recall")
    parser.add_argument("--memory-id", type=int, help="Memory ID to contextualize")
    parser.add_argument("--query", help="Search query for contextual recall")
    parser.add_argument("--db", default=None, help="Path to LadybugDB")
    parser.add_argument("--hops", type=int, default=2, help="Graph traversal depth")
    args = parser.parse_args()
    
    recall = ContextualRecall(args.db)
    
    if args.memory_id:
        cluster = recall.get_memory_cluster(args.memory_id, args.hops)
        if cluster:
            print(cluster.to_narrative())
        else:
            print(f"No memory found with ID {args.memory_id}")
    
    elif args.query:
        narratives = recall.recall_with_context(args.query, max_hops=args.hops)
        for i, narrative in enumerate(narratives, 1):
            print(f"\n--- Result {i} ---")
            print(narrative)
    
    else:
        parser.print_help()
