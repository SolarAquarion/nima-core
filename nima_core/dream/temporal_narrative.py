#!/usr/bin/env python3
"""
Temporal Narrative Synthesis
=============================
Synthesizes coherent narratives across time from memory fragments.

This is the "Story Engine" — NIMA's ability to weave memories into
a coherent temporal narrative, not just retrieve isolated facts.

Brain terminology mapping:
  - Frontal Lobe = lobe  (planning, foresight, executive)
  - Temporal Lobe = region  (memory, emotion, auditory)
  - Parietal Lobe = cortex  (spatial, integration, cross-domain)

Uses kimi/kimi-code via Ollama for fast narrative generation.
Falls back to local LLM (ollama with ministral model) if unavailable.

Author: Lilu / nima-core
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

__all__ = [
    "TemporalNarrativeSynthesizer",
    "NarrativeBeat",
    "NarrativeArc",
]


# ── Brain-aware terminology ──────────────────────────────────────────────────

LOBE_MAP = {
    "planning": "lobe",
    "foresight": "lobe",
    "executive": "lobe",
    "memory": "region",
    "emotion": "region",
    "emotional": "region",
    "temporal": "region",
    "spatial": "cortex",
    "integration": "cortex",
    "cross_domain": "cortex",
    "synthesis": "cortex",
}


def lobe(term: str) -> str:
    """Map domain concept to brain lobe terminology."""
    term_lower = term.lower().strip()
    for key, lobe in LOBE_MAP.items():
        if key in term_lower:
            return lobe
    return "region"  # default to temporal/region


def lobes_for_domains(domains: List[str]) -> str:
    """Map a list of domains to relevant brain lobes."""
    if not domains:
        return "region"
    unique_lobes = set(lobe(d) for d in domains)
    return "_".join(sorted(unique_lobes)) if len(unique_lobes) > 1 else list(unique_lobes)[0]


# ── Dataclasses ───────────────────────────────────────────────────────────────

@dataclass
class NarrativeBeat:
    """A single beat in a narrative (moment in time)."""
    timestamp: datetime
    memory_id: int
    summary: str
    emotion: Optional[str] = None
    domains: List[str] = field(default_factory=list)
    lobe: str = "region"  # brain lobe descriptor


@dataclass
class NarrativeArc:
    """A coherent narrative arc across time."""
    beats: List[NarrativeBeat]
    arc_type: str  # "growth" | "struggle" | "exploration" | "relationship" | "identity"
    duration_days: int
    dominant_emotion: str
    key_insight: str
    lobe_signature: str  # e.g., "lobe_cortex" for executive+cross-domain


# ── Timeline builder ──────────────────────────────────────────────────────────

def build_timeline(memories: List[Dict]) -> List[NarrativeBeat]:
    """Convert raw memories into ordered NarrativeBeats."""
    beats = []
    for mem in memories:
        text = mem.get("text") or mem.get("summary") or ""
        if not text.strip():
            continue
        ts = mem.get("created_at")
        if isinstance(ts, (int, float)):
            try:
                ts_dt = datetime.fromtimestamp(ts, tz=timezone.utc)
            except (ValueError, OSError):
                ts_dt = datetime.now(timezone.utc)
        elif isinstance(ts, str):
            try:
                ts_dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                # Normalize naive datetimes to UTC to enable safe sorting
                if ts_dt.tzinfo is None:
                    ts_dt = ts_dt.replace(tzinfo=timezone.utc)
            except ValueError:
                ts_dt = datetime.now(timezone.utc)
        else:
            ts_dt = datetime.now(timezone.utc)
            if ts_dt.tzinfo is None:
                ts_dt = ts_dt.replace(tzinfo=timezone.utc)

        domains = mem.get("domains", [])
        lobe_sig = lobes_for_domains(domains) if domains else lobe(text[:50])

        beats.append(NarrativeBeat(
            timestamp=ts_dt,
            memory_id=mem.get("id", 0),
            summary=text[:300],
            emotion=mem.get("dominant_emotion") or mem.get("emotion"),
            domains=domains,
            lobe=lobe_sig,
        ))

    beats.sort(key=lambda b: b.timestamp)
    return beats


# ── Arc detection ─────────────────────────────────────────────────────────────

def detect_arc_type(beats: List[NarrativeBeat]) -> str:
    """Detect the type of narrative arc from beat content."""
    all_text = " ".join(b.summary.lower() for b in beats)
    all_domains = set()
    for b in beats:
        all_domains.update(b.domains)

    # Keyword-based arc detection
    # Use whole-word matching to avoid substring false positives
    # (e.g., "date" inside "updated", "new" inside "renewed")
    import re as _re
    all_words = set(_re.findall(r'\b\w+\b', all_text))
    growth_keywords = {"grow", "learn", "develop", "improve", "increase", "progress", "build", "achieve", "started", "first time"}
    struggle_keywords = {"frustrat", "stuck", "hard", "difficult", "fail", "struggle", "stress", "anxiety", "uncertain", "worry"}
    exploration_keywords = {"discover", "explore", "try", "experiment", "wonder", "curious", "interesting", "idea"}
    relationship_keywords = {"wife", "spouse", "partner", "kids", "family", "friend", "together", "love", "relationship", "marriage", "daughter", "son", "husband", "parent"}

    def _count_match(word_set: set, keyword_set: set) -> int:
        return sum(1 for kw in keyword_set if kw in word_set)

    growth_count = _count_match(all_words, growth_keywords)
    struggle_count = _count_match(all_words, struggle_keywords)
    exploration_count = _count_match(all_words, exploration_keywords)
    relationship_count = _count_match(all_words, relationship_keywords)

    counts = {
        "growth": growth_count,
        "struggle": struggle_count,
        "exploration": exploration_count,
        "relationship": relationship_count,
        "identity": 1,  # default
    }
    return max(counts, key=counts.get)


def dominant_emotion(beats: List[NarrativeBeat]) -> str:
    """Find the most common emotion across beats."""
    emotions = [b.emotion for b in beats if b.emotion]
    if not emotions:
        return "neutral"
    from collections import Counter
    return Counter(emotions).most_common(1)[0][0]


# ── LLM-based narrative synthesis ─────────────────────────────────────────────

def _llm_narrative(beats: List[NarrativeBeat], arc_type: str) -> str:
    """Generate narrative text using LLM."""
    if not beats:
        return "No memories to synthesize."

    prompt = _build_narrative_prompt(beats, arc_type)
    try:
        from nima_core.llm_client import llm_complete
        result = llm_complete(prompt, max_tokens=500, system="You are a narrative synthesis engine. Output only the narrative text, no explanations.")
        return result or _fallback_narrative(beats, arc_type)
    except Exception as e:
        logger.debug(f"LLM narrative generation failed: {e}")
        return _fallback_narrative(beats, arc_type)


def _build_narrative_prompt(beats: List[NarrativeBeat], arc_type: str) -> str:
    """Build prompt for narrative generation."""
    beat_lines = []
    for i, b in enumerate(beats):
        date_str = b.timestamp.strftime("%Y-%m-%d")
        emotion_str = f" [{b.emotion}]" if b.emotion else ""
        domains_str = f" ({', '.join(b.domains)})" if b.domains else ""
        beat_lines.append(f"{i+1}. [{date_str}]{emotion_str}{domains_str}: {b.summary[:150]}")

    beats_text = "\n".join(beat_lines[:20])  # limit to 20 beats

    return (
        f"You are NIMA's temporal narrative synthesizer.\n"
        f"Given {len(beats)} memory fragments in chronological order, "
        f"weave them into a coherent narrative arc about {arc_type}.\n\n"
        f"Memory fragments:\n{beats_text}\n\n"
        f"Output a single narrative paragraph (100-200 words) that:\n"
        f"- Follows chronological order\n"
        f"- Shows how events connect over time\n"
        f"- Captures emotional texture\n"
        f"- Uses specific memory details\n"
        f"- Names the key insight or turning point\n"
        f"Output ONLY the narrative — no preamble, no commentary."
    )


def _fallback_narrative(
    beats: List[NarrativeBeat], arc_type: str, speaker_name: str = "The subject"
) -> str:
    """Fallback narrative without LLM."""
    if len(beats) == 1:
        return beats[0].summary

    start = beats[0].timestamp.strftime("%Y-%m-%d")
    end = beats[-1].timestamp.strftime("%Y-%m-%d")
    count = len(beats)
    emotion = dominant_emotion(beats)

    return (
        f"Over {count} moments between {start} and {end}, {speaker_name}'s {arc_type} narrative "
        f"unfolds with {emotion} as the underlying tone. "
        f"The story moves through {[b.summary[:80] for b in beats[:3]]}... "
        f"A key pattern emerges from the data, though a richer narrative would require deeper synthesis."
    )


# ── Main synthesizer ───────────────────────────────────────────────────────────

class TemporalNarrativeSynthesizer:
    """
    Synthesizes coherent temporal narratives from memory fragments.

    Uses a 3-stage process:
      1. Timeline reconstruction — sort memories chronologically
      2. Arc detection — identify the type of narrative arc
      3. Narrative generation — weave beats into coherent text

    Brain-aware: uses lobe/region/cortex terminology in introspection
    and can route synthesis based on the lobe signature of the arc.

    Args:
        db_path: Path to NIMA SQLite database
        min_beats: Minimum memories needed for synthesis (default 3)
        max_beats: Maximum beats to include (default 50)
    """

    def __init__(
        self,
        db_path: Optional[str] = None,
        min_beats: int = 3,
        max_beats: int = 50,
    ) -> None:
        from nima_core.config import NIMA_DB_PATH
        self._db_path = db_path or str(NIMA_DB_PATH)
        self.min_beats = min_beats
        self.max_beats = max_beats

    def synthesize(
        self,
        memories: List[Dict],
        topic: Optional[str] = None,
        force: bool = False,
    ) -> NarrativeArc:
        """
        Synthesize a narrative arc from memories.

        Args:
            memories: List of memory dicts with 'text'/'summary', 'created_at', 'domains'
            topic: Optional topic hint (e.g., "faith", "family")
            force: Force synthesis even if below min_beats

        Returns:
            NarrativeArc with beats, arc_type, key_insight, etc.
        """
        if len(memories) < self.min_beats and not force:
            logger.debug(f"Not enough memories ({len(memories)}) for synthesis")
            return self._empty_arc()

        # Build full timeline first (sorts by timestamp), THEN truncate.
        # Truncating before sorting could drop newer memories from the synthesis.
        beats = build_timeline(memories)
        if len(beats) < self.min_beats and not force:
            return self._empty_arc()

        # Apply max_beats AFTER sorting: keep newest memories (highest timestamp)
        if len(beats) > self.max_beats:
            beats = beats[-self.max_beats:]

        arc_type = topic or detect_arc_type(beats)
        dom_emo = dominant_emotion(beats)
        duration = (beats[-1].timestamp - beats[0].timestamp).days if len(beats) > 1 else 0
        lobe_sig = "_".join(sorted(set(b.lobe for b in beats)))

        insight = _llm_narrative(beats, arc_type)

        return NarrativeArc(
            beats=beats,
            arc_type=arc_type,
            duration_days=duration,
            dominant_emotion=dom_emo,
            key_insight=insight,
            lobe_signature=lobe_sig,
        )

    def _empty_arc(self) -> NarrativeArc:
        return NarrativeArc(
            beats=[],
            arc_type="insufficient_data",
            duration_days=0,
            dominant_emotion="neutral",
            key_insight="Not enough memories to synthesize a narrative arc.",
            lobe_signature="none",
        )

    def format_for_context(self, arc: NarrativeArc) -> str:
        """Format narrative arc as readable context string."""
        if not arc.beats:
            return arc.key_insight

        beats_preview = "\n".join(
            f"  [{b.timestamp.strftime('%Y-%m-%d')}] {b.summary[:100]}"
            for b in arc.beats[:5]
        )
        if len(arc.beats) > 5:
            beats_preview += f"\n  ... and {len(arc.beats) - 5} more beats"

        return (
            f"[NARRATIVE ARC — {arc.arc_type.upper()} | {arc.lobe_signature}]\n"
            f"  Duration: {arc.duration_days} days | Emotion: {arc.dominant_emotion}\n"
            f"  Key Insight: {arc.key_insight[:200]}\n"
            f"  Beats:\n{beats_preview}"
        )


# ── Convenience function ──────────────────────────────────────────────────────

def synthesize_temporal_narrative(
    memories: List[Dict],
    topic: Optional[str] = None,
) -> str:
    """
    Quick synthesis — returns narrative text directly.

    Args:
        memories: List of memory dicts
        topic: Optional topic hint

    Returns:
        Narrative string suitable for context injection
    """
    synth = TemporalNarrativeSynthesizer()
    arc = synth.synthesize(memories, topic=topic)
    return arc.key_insight
