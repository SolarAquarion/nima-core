"""SequenceNGram miner - Bigram and trigram entity sequence patterns.

Consumes pre-computed sessions from TemporalMarkov and extracts recurring
entity name sequences with entropy-weighted confidence scoring.
"""

from __future__ import annotations

import logging
import math
from collections import Counter
from typing import Any, Dict, List, Tuple

from nima_core.precognition.miners import MinerResult

logger = logging.getLogger(__name__)


class SequenceNGram:
    """Extract bigram and trigram entity patterns from session data.

    NOT a BaseMiner -- uses a custom interface that accepts pre-computed sessions
    from TemporalMarkov rather than querying the DB directly.
    """

    def mine_from_sessions(self, sessions: List[List[Any]]) -> MinerResult:
        """Extract n-gram patterns from pre-computed sessions.

        Args:
            sessions: List of session groups from TemporalMarkov.
                Each session is a list of (timestamp, entity_list) tuples.

        Returns:
            MinerResult with bigram and trigram patterns.
        """
        if not sessions:
            return MinerResult(pattern_type="sequence_ngram")

        # Build entity sequences per session (deduplicate consecutive)
        entity_sequences: List[List[str]] = []
        for session in sessions:
            seq: List[str] = []
            for _ts, entities in session:
                for ent in entities:
                    if not seq or seq[-1] != ent:
                        seq.append(ent)
            if len(seq) >= 2:
                entity_sequences.append(seq)

        if not entity_sequences:
            return MinerResult(pattern_type="sequence_ngram")

        # Count bigrams and trigrams
        bigram_counts: Counter[Tuple[str, ...]] = Counter()
        trigram_counts: Counter[Tuple[str, ...]] = Counter()

        for seq in entity_sequences:
            for i in range(len(seq) - 1):
                bigram_counts[(seq[i], seq[i + 1])] += 1
            for i in range(len(seq) - 2):
                trigram_counts[(seq[i], seq[i + 1], seq[i + 2])] += 1

        patterns: List[Dict[str, Any]] = []

        # Process bigrams (min_support=3)
        for ngram, count in bigram_counts.items():
            if count < 3:
                continue
            confidence = self._entropy_weighted_confidence(
                ngram[:-1], bigram_counts, count
            )
            patterns.append({
                "ngram": list(ngram),
                "n": 2,
                "count": count,
                "confidence": round(confidence, 4),
            })

        # Process trigrams (min_support=5)
        for ngram, count in trigram_counts.items():
            if count < 5:
                continue
            confidence = self._entropy_weighted_confidence(
                ngram[:-1], trigram_counts, count
            )
            patterns.append({
                "ngram": list(ngram),
                "n": 3,
                "count": count,
                "confidence": round(confidence, 4),
            })

        # Sort by confidence descending
        patterns.sort(key=lambda p: p["confidence"], reverse=True)

        logger.info(
            "SequenceNGram mined %d patterns (%d bigrams, %d trigrams)",
            len(patterns),
            sum(1 for p in patterns if p["n"] == 2),
            sum(1 for p in patterns if p["n"] == 3),
        )

        return MinerResult(
            pattern_type="sequence_ngram",
            patterns=patterns,
            metadata={
                "total_sequences": len(entity_sequences),
                "unique_bigrams": len(bigram_counts),
                "unique_trigrams": len(trigram_counts),
            },
        )

    def _entropy_weighted_confidence(
        self,
        prefix: Tuple[str, ...],
        all_counts: Counter[Tuple[str, ...]],
        this_count: int,
    ) -> float:
        """Compute confidence = min(count/10, 1.0) * (1.0 - entropy/max_entropy).

        Entropy is computed over the distribution of continuations from the same prefix.
        """
        # Gather all continuations sharing the same prefix
        continuation_counts: List[int] = []
        for ngram, count in all_counts.items():
            if ngram[: len(prefix)] == prefix:
                continuation_counts.append(count)

        if not continuation_counts:
            return min(this_count / 10.0, 1.0)

        total = sum(continuation_counts)
        if total == 0:
            return 0.0

        # Shannon entropy
        entropy = 0.0
        for c in continuation_counts:
            if c > 0:
                p = c / total
                entropy -= p * math.log2(p)

        # Max entropy for this number of outcomes
        n_outcomes = len(continuation_counts)
        max_entropy = math.log2(n_outcomes) if n_outcomes > 1 else 1.0

        count_factor = min(this_count / 10.0, 1.0)
        entropy_factor = 1.0 - (entropy / max_entropy) if max_entropy > 0 else 1.0

        return count_factor * entropy_factor
