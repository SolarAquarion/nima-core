"""Lightweight Panksepp affect inference from text.

Runs entirely local — no LLM calls, no API keys. Uses keyword heuristics
and sentence-level scoring to produce a 7D Panksepp vector that can be
passed to NIMA's /retrieve endpoint as `currentAffect`.

The 7 Panksepp dimensions (order matters for the vector):
  0: SEEKING — curiosity, exploration, anticipation, hope
  1: RAGE     — anger, frustration, boundary violation, injustice
  2: FEAR     — threat, anxiety, worry, danger, uncertainty
  3: LUST     — desire, attraction, passion, craving, excitement
  4: CARE     — nurturing, love, protection, empathy, support
  5: PANIC    — separation distress, grief, loss, loneliness, sadness
  6: PLAY     — joy, humor, social bonding, fun, lightness
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

# Ordered exactly as NIMA expects: SEEKING, RAGE, FEAR, LUST, CARE, PANIC, PLAY
AFFECT_LABELS = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"]

# Keyword lexicon with weights (-1.0 to +1.0, negative = suppresses, positive = activates)
_LEXICON: Dict[str, List[Tuple[int, float]]] = {
    # SEEKING
    "curious": [(0, 0.6)], "explore": [(0, 0.6)], "learn": [(0, 0.5)],
    "discover": [(0, 0.6)], "find out": [(0, 0.5)], "wonder": [(0, 0.4)],
    "interested": [(0, 0.5)], "looking for": [(0, 0.4)], "search": [(0, 0.4)],
    "hope": [(0, 0.5)], "excited about": [(0, 0.5), (3, 0.3)],
    "plan": [(0, 0.4)], "idea": [(0, 0.3)], "maybe": [(0, 0.2)],
    "what if": [(0, 0.4)], "how to": [(0, 0.4)], "why": [(0, 0.3)],

    # RAGE
    "angry": [(1, 0.7)], "mad": [(1, 0.6)], "furious": [(1, 0.8)],
    "annoyed": [(1, 0.5)], "frustrated": [(1, 0.6)], "irritated": [(1, 0.5)],
    "hate": [(1, 0.7)], "pissed": [(1, 0.7)], "outrage": [(1, 0.7)],
    "unfair": [(1, 0.5)], "wrong": [(1, 0.3)], "stupid": [(1, 0.4)],
    "broken": [(1, 0.3)], "wont work": [(1, 0.4)], "never works": [(1, 0.5)],
    "damn": [(1, 0.3)], "hell": [(1, 0.2)], "ridiculous": [(1, 0.4)],

    # FEAR
    "scared": [(2, 0.7)], "afraid": [(2, 0.7)], "worried": [(2, 0.6)],
    "anxious": [(2, 0.6)], "nervous": [(2, 0.5)], "terrified": [(2, 0.8)],
    "panic": [(2, 0.7), (5, 0.3)], "stress": [(2, 0.5)], "dread": [(2, 0.6)],
    "what if something": [(2, 0.4)], "might fail": [(2, 0.4)],
    "not sure": [(2, 0.3)], "uncertain": [(2, 0.4)], "risk": [(2, 0.4)],
    "danger": [(2, 0.6)], "threat": [(2, 0.5)], "problem": [(2, 0.2)],
    "concerned": [(2, 0.4)], "careful": [(2, 0.3)],

    # LUST
    "want": [(3, 0.4)], "need": [(3, 0.3)], "desire": [(3, 0.5)],
    "love": [(3, 0.3), (4, 0.5)], "crave": [(3, 0.6)], "passion": [(3, 0.5)],
    "obsessed": [(3, 0.5)], "cant wait": [(3, 0.4)], "dying to": [(3, 0.5)],
    "really want": [(3, 0.5)], "attracted": [(3, 0.5)], "hot": [(3, 0.3)],
    "beautiful": [(3, 0.2)], "gorgeous": [(3, 0.3)], "sexy": [(3, 0.4)],

    # CARE
    "care": [(4, 0.5)], "help": [(4, 0.4)],
    "support": [(4, 0.5)], "nurture": [(4, 0.5)], "protect": [(4, 0.5)],
    "worry about": [(4, 0.4), (2, 0.3)], "checking on": [(4, 0.4)],
    "how are you": [(4, 0.3)], "feel better": [(4, 0.4)], "get well": [(4, 0.5)],
    "hug": [(4, 0.4)], "kiss": [(4, 0.3)], "miss you": [(4, 0.4), (5, 0.3)],
    "mama": [(4, 0.3)], "baby": [(4, 0.3)], "family": [(4, 0.3)],
    "thank you": [(4, 0.2)], "appreciate": [(4, 0.3)], "grateful": [(4, 0.3)],
    "kind": [(4, 0.3)], "gentle": [(4, 0.3)], "sweet": [(4, 0.3)],

    # PANIC / GRIEF
    "sad": [(5, 0.6)], "depressed": [(5, 0.7)], "cry": [(5, 0.6)],
    "crying": [(5, 0.6)], "tears": [(5, 0.5)], "heartbroken": [(5, 0.7)],
    "devastated": [(5, 0.7)], "crushed": [(5, 0.6)], "lost": [(5, 0.5)],
    "lonely": [(5, 0.6)], "alone": [(5, 0.5)], "abandoned": [(5, 0.6)],
    "miss": [(5, 0.4)], "grief": [(5, 0.7)], "mourning": [(5, 0.7)],
    "never be the same": [(5, 0.5)], "emptiness": [(5, 0.5)],
    "hopeless": [(5, 0.6)], "worthless": [(5, 0.5)], "giving up": [(5, 0.5)],
    "hurt": [(5, 0.4), (1, 0.2)], "pain": [(5, 0.4), (1, 0.2)],
    "sick": [(5, 0.3), (2, 0.3)], "not feeling well": [(5, 0.3), (2, 0.2)],
    "diverticulitis": [(5, 0.3), (2, 0.3)], "cancer": [(5, 0.4), (2, 0.4)],
    "brca": [(5, 0.3), (2, 0.3)], "ultrasound": [(5, 0.2), (2, 0.3)],
    "doctor": [(5, 0.2), (2, 0.2)], "hospital": [(5, 0.3), (2, 0.3)],

    # PLAY
    "fun": [(6, 0.5)], "funny": [(6, 0.5)], "laugh": [(6, 0.6)],
    "laughing": [(6, 0.6)], "haha": [(6, 0.5)], "lol": [(6, 0.4)],
    "joke": [(6, 0.5)], "play": [(6, 0.5)], "game": [(6, 0.4)],
    "happy": [(6, 0.5)], "joy": [(6, 0.6)], "celebrate": [(6, 0.5)],
    "excited": [(6, 0.4), (3, 0.3)], "yay": [(6, 0.5)], "woohoo": [(6, 0.5)],
    "great": [(6, 0.3)], "awesome": [(6, 0.4)], "amazing": [(6, 0.4)],
    "wonderful": [(6, 0.4)], "party": [(6, 0.4)], "dance": [(6, 0.4)],
    "kids": [(6, 0.2)], "children": [(6, 0.2)], "boys": [(6, 0.2)],
}

# Cross-affect suppression matrix (applied after initial scoring)
_SUPPRESS = {
    1: {6: -0.25, 4: -0.30},   # RAGE suppresses PLAY and CARE
    2: {6: -0.25, 0: -0.15},   # FEAR suppresses PLAY and SEEKING
    5: {6: -0.30, 0: -0.20},   # PANIC suppresses PLAY and SEEKING
}

# Baseline vector (neutral emotional ground state)
_BASELINE = [0.35, 0.10, 0.10, 0.15, 0.40, 0.10, 0.30]


def infer_affect(text: str, previous_vector: Optional[List[float]] = None) -> List[float]:
    """Infer a 7D Panksepp vector from text.

    Args:
        text: The message to analyze.
        previous_vector: Optional previous affect state for temporal momentum.

    Returns:
        List of 7 floats in [0, 1]: [SEEKING, RAGE, FEAR, LUST, CARE, PANIC, PLAY]
    """
    text_lower = text.lower()
    scores = [0.0] * 7
    hits = [0] * 7

    # Keyword scoring with word-boundary awareness for single-word phrases
    for phrase, activations in _LEXICON.items():
        if " " in phrase:
            # Multi-word phrase: substring match
            if phrase in text_lower:
                for idx, weight in activations:
                    scores[idx] += weight
                    hits[idx] += 1
        else:
            # Single word: require word boundaries to avoid substring false positives
            pattern = r"\b" + re.escape(phrase) + r"\b"
            matches = re.findall(pattern, text_lower)
            if matches:
                for idx, weight in activations:
                    scores[idx] += weight * len(matches)
                    hits[idx] += len(matches)

    # Cap raw scores before normalization (prevent one extreme word from dominating)
    for i in range(7):
        scores[i] = min(scores[i], 1.5)

    # Normalize by hit count (dampen repeated same-affect words)
    for i in range(7):
        if hits[i] > 0:
            scores[i] = scores[i] / (1 + 0.3 * (hits[i] - 1))

    # Apply cross-affect suppression
    for src, targets in _SUPPRESS.items():
        if scores[src] > 0.3:
            for tgt, delta in targets.items():
                scores[tgt] = max(0.0, scores[tgt] + delta * scores[src])

    # Blend with baseline
    blend = 0.4  # How much baseline anchors the result
    result = [
        blend * _BASELINE[i] + (1 - blend) * min(scores[i], 1.0)
        for i in range(7)
    ]

    # Temporal momentum: if previous vector provided, blend toward it
    if previous_vector and len(previous_vector) == 7:
        momentum = 0.35
        result = [
            momentum * previous_vector[i] + (1 - momentum) * result[i]
            for i in range(7)
        ]

    # Clamp and round
    return [round(max(0.0, min(1.0, v)), 3) for v in result]


def format_affect(vector: List[float]) -> str:
    """Pretty-print a 7D affect vector."""
    pairs = sorted(
        [(AFFECT_LABELS[i], vector[i]) for i in range(7)],
        key=lambda x: x[1],
        reverse=True,
    )
    return " | ".join(f"{name}={val:.2f}" for name, val in pairs)


def dominant_affect(vector: List[float]) -> Tuple[str, float]:
    """Return the dominant affect and its intensity."""
    idx = int(max(range(7), key=lambda i: vector[i]))
    return AFFECT_LABELS[idx], vector[idx]
