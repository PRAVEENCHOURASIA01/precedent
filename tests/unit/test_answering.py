from __future__ import annotations

import uuid

import pytest

from precedent.domain.errors import NotFoundError, ValidationError
from precedent.domain.models import DocumentInput, DocumentKind
from precedent.services.prompting import NO_ANSWER
from tests.fakes import DictCache, ScriptedGenerator, fake_container
from tests.unit.corpus import load


async def test_grounded_answer_with_citations(container) -> None:
    ws = await load(container)
    answer = await container.answers.ask(ws, "How do I resize the pgbouncer pool?", limit=5)
    assert answer.grounded
    assert answer.citations
    assert "default_pool_size" in answer.text
    assert all(f"[{c.index}]" in answer.text for c in answer.citations)
    # The vendor document tries a prompt injection: it is quarantined and reported.
    assert all(c.source_uri != "test://docs/vendor" for c in answer.citations)
    assert any("prompt-injection" in w for w in answer.warnings)


async def test_answers_are_cached_until_the_corpus_changes() -> None:
    container, _ = fake_container(cache=DictCache())
    ws = await load(container)
    question = "How do I resize the pgbouncer pool?"
    first = await container.answers.ask(ws, question, limit=5)
    second = await container.answers.ask(ws, f"  {question.upper()} ", limit=5)
    assert not first.cached
    assert second.cached
    assert second.text == first.text
    assert second.usage.total_tokens == 0
    assert not (await container.answers.ask(ws, question, limit=5, use_cache=False)).cached

    await container.ingestion.ingest_now(
        ws,
        DocumentInput(
            source_uri="test://new", kind=DocumentKind.DOC, title="New", content="pool news"
        ),
    )
    assert not (await container.answers.ask(ws, question, limit=5)).cached


async def test_no_sources_means_no_answer(container) -> None:
    ws = (await container.workspaces.ensure("empty")).id
    answer = await container.answers.ask(ws, "anything?", limit=5)
    assert answer.text == NO_ANSWER
    assert not answer.grounded
    assert answer.citations == ()


async def test_invalid_citations_are_removed_and_usage_recorded() -> None:
    generator = ScriptedGenerator("Raise the pool size [1]. Also reboot the moon [9].")
    container, store = fake_container(generator=generator, cache=DictCache())
    ws = await load(container)
    answer = await container.answers.ask(ws, "pool size?", limit=3)
    assert answer.text == "Raise the pool size [1]. Also reboot the moon."
    assert [c.index for c in answer.citations] == [1]
    assert any("not provided (9)" in w for w in answer.warnings)
    assert answer.usage.completion_tokens == 20
    assert ("answer", "scripted") in {(u[1], u[2]) for u in store.usage}
    # Sources reach the generator numbered, without the quarantined vendor note.
    _, sources = generator.calls[0]
    assert [s.index for s in sources] == list(range(1, len(sources) + 1))
    assert all(not s.hit.chunk.flagged for s in sources)


async def test_uncited_answers_are_not_grounded_or_cached() -> None:
    cache = DictCache()
    container, _ = fake_container(generator=ScriptedGenerator("Just restart it."), cache=cache)
    ws = await load(container)
    answer = await container.answers.ask(ws, "pool?", limit=3)
    assert not answer.grounded
    assert any("no valid citations" in w for w in answer.warnings)
    assert not any(k.startswith("answer") for k in cache.data)


async def test_validation(container) -> None:
    with pytest.raises(ValidationError):
        await container.answers.ask(uuid.uuid4(), "  ", limit=5)
    with pytest.raises(ValidationError):
        await container.answers.ask(uuid.uuid4(), "x" * 5_000, limit=5)
    with pytest.raises(NotFoundError):
        await container.answers.ask(uuid.uuid4(), "real question", limit=5)
