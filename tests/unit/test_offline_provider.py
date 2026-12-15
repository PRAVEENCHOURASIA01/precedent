from __future__ import annotations

from precedent.domain.models import EMBEDDING_DIM
from precedent.infrastructure.llm.offline import (
    OfflineAnswerGenerator,
    OfflineEmbeddingProvider,
    candidate_sentences,
)
from precedent.services.prompting import NO_ANSWER
from tests.factories import source


def test_candidate_sentences_handles_markdown() -> None:
    text = "\n".join(
        [
            "## Mitigation",
            "",
            "1. Roll back payments-gateway with kubectl rollout undo",
            "   if a deploy correlates with the incident.",
            "2. Terminate idle-in-transaction sessions older than five minutes.",
            "",
            "```bash",
            "kubectl rollout undo deploy/payments-gateway",
            "```",
            "",
            "**Severity:** SEV1 · **Started:** 2024-03-12",
            "",
            "> Quoted advice about the connection pool is still useful. Short.",
        ]
    )
    sentences = candidate_sentences(text)
    assert sentences == [
        "Roll back payments-gateway with kubectl rollout undo if a deploy correlates with the "
        "incident.",
        "Terminate idle-in-transaction sessions older than five minutes.",
        "Quoted advice about the connection pool is still useful.",
    ]


async def test_embedder_shape() -> None:
    embedder = OfflineEmbeddingProvider()
    batch = await embedder.embed(["a b c", "d e f"])
    assert len(batch.vectors) == 2
    assert len(batch.vectors[0]) == EMBEDDING_DIM
    assert batch.usage.total_tokens == 0
    assert embedder.model == "offline-hash-1536"


async def test_generator_quotes_relevant_sentences_with_citations() -> None:
    generator = OfflineAnswerGenerator()
    sources = [
        source(
            1,
            "Roll back payments-gateway to the previous release. Then watch the pool drain.",
            heading_path=("Runbook", "Mitigation"),
        ),
        source(2, "The cafeteria menu changes every Tuesday and Thursday."),
    ]
    generation = await generator.generate(
        "How do I roll back the payments-gateway release?", sources
    )
    assert generation.text.startswith("From the indexed knowledge:")
    assert "Roll back payments-gateway to the previous release. [1]" in generation.text
    assert "[2]" not in generation.text
    assert generation.model == "offline-extractive"


async def test_generator_declines_without_overlap() -> None:
    generation = await OfflineAnswerGenerator().generate(
        "kubernetes ingress", [source(1, "The cafeteria menu changes every Tuesday.")]
    )
    assert generation.text == NO_ANSWER
    assert (await OfflineAnswerGenerator().generate("q", [])).text == NO_ANSWER
