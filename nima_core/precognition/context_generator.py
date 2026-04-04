#!/usr/bin/env python3
"""Context Generator - Separates prompt formatting from precognition logic.

This module handles the formatting and injection of precognitive context
into prompts, independent of the precognition mining engine.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


class ContextGenerator:
    """Generates and injects precognitive context into prompts.

    This class is purely functional - it doesn't interact with databases
    or perform any side effects. It takes precognitions as input and
    formats them into prompts.
    """

    def __init__(
        self,
        header: str = "## PRECOGNITIVE CONTEXT",
        intro: str = "Patterns suggest these may be relevant:",
        bullet_prefix: str = "•",
        confidence_format: str = "({confidence:.0%})",
    ):
        self.header = header
        self.intro = intro
        self.bullet_prefix = bullet_prefix
        self.confidence_format = confidence_format

    def format_precognition(self, precognition: Dict[str, Any]) -> str:
        """Format a single precognition into a context line.

        Args:
            precognition: Dict with keys 'what', 'confidence', 'who' (optional).
                V2 predictions may also include 'prediction_type' and
                'source_predictors' for richer annotations.

        Returns:
            Formatted string
        """
        what = precognition.get("what", "")
        confidence = precognition.get("confidence", 0.0)
        who = precognition.get("who")

        conf_str = self.confidence_format.format(confidence=confidence)
        line = f"{self.bullet_prefix} {what} {conf_str}"

        if who:
            line += f" — likely involves {who}"

        # V2 annotations: append source predictor tags if present
        source_predictors = precognition.get("source_predictors")
        if source_predictors and isinstance(source_predictors, list):
            tags = "/".join(str(p) for p in source_predictors if p is not None)
            if tags:
                line += f" [{tags}]"

        return line

    def generate_context(
        self,
        precognitions: List[Dict[str, Any]],
        task: str = "",
    ) -> str:
        """Generate a context block from precognitions.

        Args:
            precognitions: List of precognition dicts
            task: Optional task description for context

        Returns:
            Formatted context string (may be empty if no precognitions)
        """
        if not precognitions:
            return ""

        lines = [self.header, self.intro]
        for p in precognitions:
            lines.append(self.format_precognition(p))
        lines.append("")

        return "\n".join(lines)

    def inject(
        self,
        task: str,
        precognitions: List[Dict[str, Any]],
        top_k: int = 3,
    ) -> str:
        """Inject precognitive context into a task prompt.

        Args:
            task: The original task/prompt
            precognitions: List of relevant precognitions
            top_k: Maximum number of precognitions to include

        Returns:
            Enriched prompt with precognitive context
        """
        if not precognitions:
            return task

        # Take top_k precognitions
        selected = precognitions[:top_k]
        context = self.generate_context(selected, task)

        if not context:
            return task

        return context + task

    def inject_with_fallback(
        self,
        task: str,
        precognitions: Optional[List[Dict[str, Any]]],
        top_k: int = 3,
        fallback_message: str = "",
    ) -> str:
        """Inject context with graceful fallback.

        Args:
            task: The original task/prompt
            precognitions: List of precognitions (may be None or empty)
            top_k: Maximum number of precognitions to include
            fallback_message: Message to log if no precognitions available

        Returns:
            Enriched prompt or original task if no context available
        """
        if not precognitions:
            if fallback_message:
                return task
            return task

        return self.inject(task, precognitions, top_k)
