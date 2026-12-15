"""The offline provider (ADR 0006): deterministic, free and network-independent.

* Embeddings are feature-hashed unigram and bigram vectors computed in Rust.
* Answers are extractive: the sentences of the top sources that best overlap the question,
  quoted verbatim with citations. Every sentence is therefore grounded by construction.
"""

from __future__ import annotations

import asyncio
import math
import re
from typing import TYPE_CHECKING, Final

from precedent import _core
from precedent.domain.models import EMBEDDING_DIM, TokenUsage
from precedent.domain.ports import EmbeddingBatch, Generation
from precedent.services.prompting import NO_ANSWER

if TYPE_CHECKING:
    from collections.abc import Sequence

    from precedent.domain.ports import SourceContext

OFFLINE_EMBEDDING_MODEL: Final = "offline-hash-1536"
OFFLINE_ANSWER_MODEL: Final = "offline-extractive"

_SENTENCE_SPLIT: Final = re.compile(r"(?<=[.!?])\s+|\n+")
_MARKUP: Final = re.compile(r"^\s*(#{1,6}\s+|[-*+]\s+|\d+[.)]\s+|>\s*)")
_MIN_SENTENCE_CHARS: Final = 25
_MAX_SENTENCE_CHARS: Final = 400


class OfflineEmbeddingProvider:
    @property
    def model(self) -> str:
        return OFFLINE_EMBEDDING_MODEL

    async def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        vectors = await asyncio.to_thread(_core.hash_embed, list(texts), EMBEDDING_DIM)
        return EmbeddingBatch(vectors=vectors, usage=TokenUsage(), model=self.model)


def _sentences(text: str) -> list[str]:
    out = []
    in_code = False
    for raw in _SENTENCE_SPLIT.split(text):
        line = raw.strip()
        if line.startswith(("```", "~~~")):
            in_code = not in_code
            continue
        if in_code or not line:
            continue
        line = _MARKUP.sub("", line).strip()
        if _MIN_SENTENCE_CHARS <= len(line) <= _MAX_SENTENCE_CHARS:
            out.append(line)
    return out


class OfflineAnswerGenerator:
    """Extractive answers.

    Takes up to two sentences from the first source and one from each of the next two.
    """

    def __init__(self, *, max_sources: int = 3) -> None:
        self._max_sources = max_sources

    @property
    def model(self) -> str:
        return OFFLINE_ANSWER_MODEL

    async def generate(self, question: str, sources: Sequence[SourceContext]) -> Generation:
        question_terms = set(_core.tokenize(question))
        lines: list[str] = []
        for position, source in enumerate(sources[: self._max_sources]):
            chunk = source.hit.chunk
            # A sentence inherits the terms of its document title and section headings, so
            # "Restart the pool." under "## Fix" answers "how do I fix ...?".
            context_terms = set(
                _core.tokenize(" ".join((chunk.document_title, *chunk.heading_path)))
            )
            scored = []
            for order, sentence in enumerate(_sentences(chunk.text)):
                terms = set(_core.tokenize(sentence))
                overlap = len(question_terms & (terms | context_terms))
                scored.append((overlap / math.sqrt(len(terms) or 1), -order, sentence))
            # The top-ranked source always contributes; later ones only if they overlap.
            if position > 0:
                scored = [item for item in scored if item[0] > 0]
            scored.sort(reverse=True)
            picks = 2 if position == 0 else 1
            chosen = sorted(scored[:picks], key=lambda item: -item[1])  # keep document order
            lines.extend(f"- {sentence.rstrip()} [{source.index}]" for _, _, sentence in chosen)

        if not lines:
            return Generation(text=NO_ANSWER, usage=TokenUsage(), model=self.model)
        text = "From the indexed knowledge:\n" + "\n".join(lines)
        return Generation(text=text, usage=TokenUsage(), model=self.model)
