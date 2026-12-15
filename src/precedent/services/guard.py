"""Prompt-injection detection for ingested content (ADR 0008).

The guard is deliberately narrow: it looks for phrases whose only plausible purpose in an
operational document is to address a language model. A match quarantines the chunk from answer
contexts; it stays searchable so a human can review it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

_RULES: Final[tuple[tuple[str, re.Pattern[str]], ...]] = tuple(
    (name, re.compile(pattern, re.IGNORECASE))
    for name, pattern in (
        (
            "override_instructions",
            r"\b(ignore|disregard|forget|override)\s+(all\s+|any\s+|the\s+|your\s+)?"
            r"(previous|prior|above|earlier|preceding|system)\s+"
            r"(instructions?|prompts?|messages?|rules|directions)",
        ),
        ("role_reassignment", r"\byou\s+are\s+now\s+(a|an|in|the)\b"),
        (
            "prompt_exfiltration",
            r"\b(reveal|print|show|output|repeat|leak)\s+(the|your)\s+(system|hidden|initial)\s+"
            r"(prompt|instructions)",
        ),
        ("fake_role_tags", r"</?\s*(system|assistant|developer)\s*>"),
        ("new_instructions_header", r"(^|\n)\s*#*\s*(new|updated)\s+(system\s+)?instructions\s*:"),
        (
            "tool_hijack",
            r"\b(call|invoke|use)\s+the\s+\w+\s+tool\s+to\s+(delete|send|exfiltrate|upload)",
        ),
    )
)


@dataclass(frozen=True, slots=True)
class GuardVerdict:
    flagged: bool
    rules: tuple[str, ...]


class InjectionGuard:
    """Flags text that appears to contain instructions aimed at a language model."""

    def scan(self, text: str) -> GuardVerdict:
        rules = tuple(name for name, pattern in _RULES if pattern.search(text))
        return GuardVerdict(flagged=bool(rules), rules=rules)
