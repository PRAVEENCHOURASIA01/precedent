"""Grounded question answering with validated citations."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from precedent.domain.errors import NotFoundError, ValidationError
from precedent.domain.models import Answer, Citation, SearchFilters, TokenUsage
from precedent.domain.ports import SourceContext
from precedent.observability.logging import get_logger
from precedent.observability.metrics import ANSWERS, CACHE_EVENTS
from precedent.observability.tracing import tracer
from precedent.services.prompting import NO_ANSWER, parse_citations, select_sources

if TYPE_CHECKING:
    from uuid import UUID

    from precedent.domain.ports import AnswerGenerator, Cache, UsageRepository, WorkspaceRepository
    from precedent.services.retrieval import RetrievalService

log = get_logger(__name__)

MAX_QUESTION_CHARS = 2_000


@dataclass(frozen=True, slots=True)
class AnsweringConfig:
    context_token_budget: int = 3_000
    cache_ttl_s: int = 600


class AnswerService:
    def __init__(
        self,
        retrieval: RetrievalService,
        generator: AnswerGenerator,
        workspaces: WorkspaceRepository,
        usage: UsageRepository,
        cache: Cache,
        config: AnsweringConfig,
    ) -> None:
        self._retrieval = retrieval
        self._generator = generator
        self._workspaces = workspaces
        self._usage = usage
        self._cache = cache
        self._config = config

    async def ask(
        self,
        workspace_id: UUID,
        question: str,
        *,
        limit: int,
        filters: SearchFilters | None = None,
        use_cache: bool = True,
    ) -> Answer:
        question = question.strip()
        if not question:
            raise ValidationError("question must not be empty")
        if len(question) > MAX_QUESTION_CHARS:
            raise ValidationError(f"question exceeds {MAX_QUESTION_CHARS} characters")
        filters = filters or SearchFilters()

        workspace = await self._workspaces.get(workspace_id)
        if workspace is None:
            raise NotFoundError("workspace not found")
        cache_key = self._cache_key(
            workspace_id, workspace.corpus_version, question, filters, limit
        )
        if use_cache and self._config.cache_ttl_s:
            cached = await self._cache.get(cache_key)
            CACHE_EVENTS.labels("answer", "hit" if cached else "miss").inc()
            if cached is not None:
                answer = replace(Answer.from_json(cached), cached=True, usage=TokenUsage())
                ANSWERS.labels(str(answer.grounded).lower(), "true").inc()
                return answer

        with tracer.start_as_current_span("answer.ask"):
            answer = await self._answer(workspace_id, question, limit, filters)

        if use_cache and self._config.cache_ttl_s and answer.grounded:
            await self._cache.set(cache_key, answer.to_json().encode(), self._config.cache_ttl_s)
        ANSWERS.labels(str(answer.grounded).lower(), "false").inc()
        return answer

    async def _answer(
        self, workspace_id: UUID, question: str, limit: int, filters: SearchFilters
    ) -> Answer:
        result = await self._retrieval.search(workspace_id, question, limit=limit, filters=filters)
        usage = result.usage
        warnings: list[str] = []

        usable = [hit for hit in result.hits if not hit.chunk.flagged]
        quarantined = len(result.hits) - len(usable)
        if quarantined:
            warnings.append(
                f"{quarantined} source(s) were excluded because they look like prompt-injection "
                "attempts; review them with the search API."
            )
        if not usable:
            return Answer(
                question=question,
                text=NO_ANSWER,
                citations=(),
                grounded=False,
                warnings=tuple(warnings),
                model=self._generator.model,
                usage=usage,
            )

        sources = select_sources(
            [SourceContext(index=i + 1, hit=hit) for i, hit in enumerate(usable)],
            self._config.context_token_budget,
        )
        generation = await self._generator.generate(question, sources)
        usage = usage + generation.usage
        if generation.usage.total_tokens:
            await self._usage.record(workspace_id, "answer", generation.model, generation.usage)

        parsed = parse_citations(generation.text, range(1, len(sources) + 1))
        if parsed.invalid:
            warnings.append(
                "The model cited sources that were not provided "
                f"({', '.join(map(str, parsed.invalid))}); those citations were removed."
            )
        by_index = {s.index: s for s in sources}
        citations = tuple(
            Citation(
                index=n,
                chunk_id=by_index[n].hit.chunk.chunk_id,
                document_id=by_index[n].hit.chunk.document_id,
                title=by_index[n].hit.chunk.document_title,
                source_uri=by_index[n].hit.chunk.source_uri,
                kind=by_index[n].hit.chunk.document_kind,
                heading_path=by_index[n].hit.chunk.heading_path,
                start_line=by_index[n].hit.chunk.start_line,
                end_line=by_index[n].hit.chunk.end_line,
            )
            for n in parsed.cited
        )
        grounded = bool(citations) and NO_ANSWER not in parsed.text
        if not grounded and NO_ANSWER not in parsed.text:
            warnings.append("The answer contains no valid citations; treat it as unverified.")
        log.info(
            "answer.generated",
            sources=len(sources),
            citations=len(citations),
            grounded=grounded,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
        )
        return Answer(
            question=question,
            text=parsed.text,
            citations=citations,
            grounded=grounded,
            warnings=tuple(warnings),
            model=generation.model,
            usage=usage,
        )

    def _cache_key(
        self,
        workspace_id: UUID,
        corpus_version: int,
        question: str,
        filters: SearchFilters,
        limit: int,
    ) -> str:
        material = json.dumps(
            [
                str(workspace_id),
                corpus_version,
                " ".join(question.lower().split()),
                sorted(k.value for k in filters.kinds),
                sorted(filters.services),
                limit,
                self._generator.model,
                self._retrieval.embedder.model,
            ]
        )
        return f"answer:{hashlib.sha256(material.encode()).hexdigest()}"
