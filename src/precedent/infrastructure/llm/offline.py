"""The offline provider (ADR 0006): deterministic, free and network-independent.

* Embeddings are feature-hashed unigram and bigram vectors computed in Rust.
* Answers are extractive: the sentences of the top sources that best overlap the question,
  quoted verbatim with citations. Every sentence is therefore grounded by construction.
"""

from __future__ import annotations

import asyncio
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

_SENTENCE_SPLIT: Final = re.compile(r"(?<=[.!?])\s+(?=[A-Z`*\"(])")
_LIST_ITEM: Final = re.compile(r"^\s*([-*+]|\d+[.)])\s+")
_BLOCKQUOTE: Final = re.compile(r"^\s*>\s*")
_METADATA: Final = re.compile(r"^\*\*[^*]{1,40}:\*\*")
_MIN_SENTENCE_CHARS: Final = 25
_MAX_SENTENCE_CHARS: Final = 400


class OfflineEmbeddingProvider:
    @property
    def model(self) -> str:
        return OFFLINE_EMBEDDING_MODEL

    async def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        vectors = await asyncio.to_thread(_core.hash_embed, list(texts), EMBEDDING_DIM)
        return EmbeddingBatch(vectors=vectors, usage=TokenUsage(), model=self.model)


def candidate_sentences(text: str) -> list[str]:
    """Splits Markdown into quotable sentences.

    Hard-wrapped lines are re-joined, list items stay separate, and headings (used as context
    instead), fenced code and ``**Label:** value`` metadata lines are skipped.
    """
    sentences: list[str] = []
    for block in re.split(r"\n\s*\n", text):
        lines = [line.strip() for line in block.strip().splitlines() if line.strip()]
        if not lines or lines[0].startswith(("```", "~~~")):
            continue
        units: list[str] = []
        for line in lines:
            if line.startswith("#"):
                continue
            if not units or _LIST_ITEM.match(line):
                units.append(line)
            else:
                units[-1] = f"{units[-1]} {line}"
        for unit in units:
            cleaned = _BLOCKQUOTE.sub("", _LIST_ITEM.sub("", unit)).strip()
            if _METADATA.match(cleaned):
                continue
            sentences.extend(
                sentence
                for sentence in _SENTENCE_SPLIT.split(cleaned)
                if _MIN_SENTENCE_CHARS <= len(sentence) <= _MAX_SENTENCE_CHARS
            )
    return sentences


class OfflineAnswerGenerator:
    """Extractive answers ranked by BM25 (Rust) over the sentences of the top sources.

    The first source contributes up to two sentences, each later source at most one, and only
    sentences that share terms with the question are quoted.
    """

    def __init__(self, *, max_sources: int = 3, max_lines: int = 5) -> None:
        self._max_sources = max_sources
        self._max_lines = max_lines

    @property
    def model(self) -> str:
        return OFFLINE_ANSWER_MODEL

    async def generate(self, question: str, sources: Sequence[SourceContext]) -> Generation:
        pool: list[tuple[int, int, str, str]] = []  # (position, order, sentence, scored text)
        for position, source in enumerate(sources[: self._max_sources]):
            chunk = source.hit.chunk
            # Sentences inherit their document title and section headings as context, so
            # "Roll back the deploy." under "## Resolution" answers "how was it resolved?".
            context = " ".join((chunk.document_title, *chunk.heading_path))
            pool.extend(
                (position, order, sentence, f"{sentence} {context}")
                for order, sentence in enumerate(candidate_sentences(chunk.text))
            )
        if not pool:
            return Generation(text=NO_ANSWER, usage=TokenUsage(), model=self.model)

        scores = _core.bm25_scores(question, [scored for *_, scored in pool])
        chosen: list[tuple[int, int, str]] = []
        for position in range(min(len(sources), self._max_sources)):
            ranked = sorted(
                (
                    (score, order, sentence)
                    for (pos, order, sentence, _), score in zip(pool, scores, strict=True)
                    if pos == position and score > 0
                ),
                key=lambda item: (-item[0], item[1]),
            )
            picks = 2 if position == 0 else 1
            chosen.extend((position, order, sentence) for _, order, sentence in ranked[:picks])
        chosen = sorted(chosen)[: self._max_lines]
        if not chosen:
            return Generation(text=NO_ANSWER, usage=TokenUsage(), model=self.model)

        lines = [
            f"- {sentence.rstrip()} [{sources[position].index}]" for position, _, sentence in chosen
        ]
        text = "From the indexed knowledge:\n" + "\n".join(lines)
        return Generation(text=text, usage=TokenUsage(), model=self.model)
