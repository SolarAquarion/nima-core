#!/usr/bin/env python3
"""Predictor - LLM-based prediction generation (pure function).

This module handles LLM calls to generate predictions from mined patterns.
It has NO database dependencies and NO side effects - pure LLM interaction.

Usage:
    from nima_core.precognition.predictor import PrecognitionPredictor

    predictor = PrecognitionPredictor(llm_model="llama3.2")
    predictions = predictor.generate_predictions(patterns, min_confidence=0.6)
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class PrecognitionPredictor:
    """Generates predictions from patterns via LLM.

    Pure LLM interaction - takes patterns, returns predictions, no persistence.
    """

    def __init__(
        self,
        llm_model: Optional[str] = None,
        max_tokens: int = 4096,
        timeout: int = 60,
    ):
        self.llm_model = llm_model
        self.max_tokens = max_tokens
        self.timeout = timeout

    def generate_predictions(
        self,
        patterns: List[Dict[str, Any]],
        min_confidence: float = 0.6,
        days_ahead: int = 7,
    ) -> List[Dict[str, Any]]:
        """Generate predictions from mined patterns via LLM.

        Args:
            patterns: List of mined patterns
            min_confidence: Minimum confidence threshold
            days_ahead: Number of days to predict ahead

        Returns:
            List of prediction dicts with 'what', 'who', 'when_predicted', etc.
        """
        if not patterns:
            return []

        top = sorted(patterns, key=lambda x: x.get("frequency", 0), reverse=True)[:10]
        prompt = self._build_prompt(top, days_ahead)

        try:
            from nima_core.llm_client import llm_complete

            content = llm_complete(
                prompt,
                max_tokens=self.max_tokens,
                timeout=self.timeout,
                model=self.llm_model,
            )
            if not content:
                logger.error("LLM unavailable — cannot generate precognitions")
                return []

            return self._parse_response(content, min_confidence)
        except ImportError:
            logger.error("llm_client not available")
            return []
        except Exception as e:
            logger.error("LLM precognition generation failed: %s", e)
            return []

    def _build_prompt(self, patterns: List[Dict[str, Any]], days_ahead: int) -> str:
        """Build the LLM prompt from patterns."""
        return (
            f"Based on these recurring patterns, generate specific predictions for the "
            f"next {days_ahead} days.\n\nPatterns:\n"
            + json.dumps(patterns, indent=2)
            + "\n\nReturn ONLY a JSON array. Each item must have:\n"
            "  what (str), who (str|null), when_predicted (ISO timestamp),\n"
            "  confidence (0-1 float), source_pattern (str describing the pattern).\n"
            "Do NOT include predicted_affect.\n"
            "Return no more than 7 predictions. Only predict neutral or positive events."
        )

    # ── Truncated JSON recovery ──────────────────────────────────────────────

    @staticmethod
    def _recover_truncated_json(content: str) -> Optional[List[Any]]:
        """Best-effort parser for a truncated JSON array."""
        import re
        # Pull the longest block that looks like a JSON array
        m = re.search(r'\[.*', content, re.DOTALL)
        if not m:
            return None
        fragment = m.group()
        # Walk backwards, closing any unclosed objects, until we hit a clean ]
        depth = 0
        end = None
        for i, ch in enumerate(fragment):
            if ch in ('{', '['):
                depth += 1
            elif ch in ('}', ']'):
                depth -= 1
                if depth == 0 and ch == ']':
                    end = i + 1
        if end:
            fragment = fragment[:end]
        else:
            # Strip trailing junk and close open braces
            fragment = fragment.rstrip().rstrip(',').rstrip() + (']' if not fragment.rstrip().endswith(']') else '')
        try:
            return json.loads(fragment)
        except json.JSONDecodeError:
            return None

    def _parse_response(
        self, content: str, min_confidence: float
    ) -> List[Dict[str, Any]]:
        """Parse and validate LLM response."""
        # Extract JSON from code blocks if present
        if "```json" in content:
            content = content.split("```json")[1].split("```")[0].strip()
        elif "```" in content:
            content = content.split("```")[1].split("```")[0].strip()

        try:
            result = json.loads(content)
        except json.JSONDecodeError:
            # Attempt truncated-JSON recovery: find last complete top-level item
            result = self._recover_truncated_json(content)
            if result is None:
                logger.error("Failed to parse LLM response as JSON (truncated).")
                return []

        # Handle nested response structures
        if isinstance(result, dict):
            for key in ("predictions", "precognitions", "results"):
                if key in result:
                    result = result[key]
                    break
            else:
                # If no known key found, try to find any list
                for v in result.values():
                    if isinstance(v, list):
                        result = v
                        break

        if not isinstance(result, list):
            logger.error("LLM response is not a list: %s", type(result))
            return []

        # Filter and validate predictions
        valid_predictions = []
        for p in result:
            if not isinstance(p, dict):
                continue

            what = str(p.get("what", "") or "").strip()
            confidence = float(p.get("confidence", 0.0) or 0.0)

            if not what or confidence < min_confidence:
                continue

            valid_predictions.append(
                {
                    "what": what,
                    "who": p.get("who"),
                    "when_predicted": p.get("when_predicted"),
                    "confidence": confidence,
                    "source_pattern": p.get("source_pattern", ""),
                }
            )

        return valid_predictions


def filter_patterns(
    patterns: List[Dict[str, Any]],
    min_confidence: float,
    min_frequency: int,
) -> List[Dict[str, Any]]:
    """Filter patterns by confidence and frequency thresholds.

    Pure function - no side effects.

    Args:
        patterns: Raw mined patterns
        min_confidence: Minimum confidence threshold
        min_frequency: Minimum occurrence count

    Returns:
        Filtered patterns meeting thresholds
    """
    return [
        p
        for p in patterns
        if float(p.get("confidence", 0.0) or 0.0) >= min_confidence
        and int(p.get("frequency", 0) or 0) >= min_frequency
    ]


__all__ = ["PrecognitionPredictor", "filter_patterns"]
