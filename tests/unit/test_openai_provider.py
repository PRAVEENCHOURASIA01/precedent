"""OpenAI adapters against a mocked HTTP transport (the real SDK serialises and parses)."""

from __future__ import annotations

import json
from collections import defaultdict, deque

import httpx2
import pytest
from openai import AsyncOpenAI
from tenacity import wait_none

from precedent.domain.errors import ProviderError
from precedent.infrastructure.llm import openai_provider as provider
from precedent.infrastructure.llm.openai_provider import (
    LLMReranker,
    OpenAIAnswerGenerator,
    OpenAIEmbeddingProvider,
    create_client,
)
from tests.factories import hit, source
from tests.fakes import test_settings

BASE = "https://api.openai.test/v1"


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(provider, "wait_exponential_jitter", lambda **_: wait_none())


class MockOpenAI:
    """Queues responses per endpoint and records the requests the SDK sends."""

    def __init__(self) -> None:
        self.responses: dict[str, deque[httpx2.Response]] = defaultdict(deque)
        self.requests: dict[str, list[dict[str, object]]] = defaultdict(list)

    def queue(self, endpoint: str, *responses: httpx2.Response) -> None:
        self.responses[endpoint].extend(responses)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        endpoint = request.url.path.removeprefix("/v1/")
        self.requests[endpoint].append(json.loads(request.content))
        return self.responses[endpoint].popleft()


def response(status: int, body: object) -> httpx2.Response:
    return httpx2.Response(status, json=body)


@pytest.fixture
def api() -> MockOpenAI:
    return MockOpenAI()


@pytest.fixture
def client(api: MockOpenAI) -> AsyncOpenAI:
    return AsyncOpenAI(
        api_key="sk-test",
        base_url=BASE,
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(api.handle)),
    )


def chat(content: str, *, model: str = "gpt-5-mini") -> dict[str, object]:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 0,
        "model": model,
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content},
            }
        ],
        "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150},
    }


def embeddings(count: int, *, offset: int = 0) -> dict[str, object]:
    return {
        "object": "list",
        "model": "text-embedding-3-small",
        # Returned out of order on purpose: the adapter must sort by index.
        "data": [
            {"object": "embedding", "index": i, "embedding": [float(i + offset)] * 4}
            for i in reversed(range(count))
        ],
        "usage": {"prompt_tokens": 7 * count, "total_tokens": 7 * count},
    }


def test_create_client() -> None:
    with pytest.raises(ProviderError):
        create_client(test_settings())
    settings = test_settings(llm_provider="openai", openai_api_key="sk-x", openai_base_url=BASE)
    built = create_client(settings)
    assert built.max_retries == 0  # retries are owned by the adapter
    assert str(built.base_url).startswith(BASE)


async def test_embeddings_are_batched_ordered_and_counted(
    client: AsyncOpenAI, api: MockOpenAI
) -> None:
    api.queue("embeddings", response(200, embeddings(2)), response(200, embeddings(1, offset=10)))
    embedder = OpenAIEmbeddingProvider(
        client, model="text-embedding-3-small", batch_size=2, max_retries=0
    )
    batch = await embedder.embed(["a", "b", "c"])
    assert [v[0] for v in batch.vectors] == [0.0, 1.0, 10.0]
    assert batch.usage.prompt_tokens == 21
    sent = api.requests["embeddings"][0]
    assert sent["dimensions"] == 1536
    assert sent["input"] == ["a", "b"]


async def test_transient_errors_are_retried(client: AsyncOpenAI, api: MockOpenAI) -> None:
    api.queue(
        "embeddings",
        response(429, {"error": {"message": "slow down"}}),
        response(200, embeddings(1)),
    )
    embedder = OpenAIEmbeddingProvider(client, model="m", batch_size=8, max_retries=2)
    assert len((await embedder.embed(["a"])).vectors) == 1
    assert len(api.requests["embeddings"]) == 2


async def test_errors_become_provider_errors(client: AsyncOpenAI, api: MockOpenAI) -> None:
    api.queue("embeddings", *[response(500, {"error": {"message": "boom"}})] * 2)
    embedder = OpenAIEmbeddingProvider(client, model="m", batch_size=8, max_retries=1)
    with pytest.raises(ProviderError) as raised:
        await embedder.embed(["a"])
    assert raised.value.transient

    api.queue("chat/completions", response(400, {"error": {"message": "bad request"}}))
    generator = OpenAIAnswerGenerator(
        client, model="m", max_completion_tokens=100, temperature=None, max_retries=3
    )
    with pytest.raises(ProviderError) as raised:
        await generator.generate("q", [source(1, "text")])
    assert not raised.value.transient


async def test_embedding_size_mismatch_is_rejected(client: AsyncOpenAI, api: MockOpenAI) -> None:
    api.queue("embeddings", response(200, embeddings(1)))
    embedder = OpenAIEmbeddingProvider(client, model="m", batch_size=8, max_retries=0)
    with pytest.raises(ProviderError, match="mismatch"):
        await embedder.embed(["a", "b"])


async def test_answer_generation_sends_delimited_prompt(
    client: AsyncOpenAI, api: MockOpenAI
) -> None:
    api.queue("chat/completions", response(200, chat("  Roll back the deploy [1].  ")))
    generator = OpenAIAnswerGenerator(
        client, model="gpt-5-mini", max_completion_tokens=500, temperature=0.2, max_retries=0
    )
    generation = await generator.generate("How to fix?", [source(1, "Roll back the deploy.")])
    assert generation.text == "Roll back the deploy [1]."
    assert generation.usage.prompt_tokens == 120
    assert generation.usage.completion_tokens == 30
    body = api.requests["chat/completions"][0]
    assert body["max_completion_tokens"] == 500
    assert body["temperature"] == 0.2
    assert body["messages"][0]["role"] == "system"
    assert "<sources-" in body["messages"][1]["content"]


async def test_temperature_is_omitted_by_default(client: AsyncOpenAI, api: MockOpenAI) -> None:
    api.queue("chat/completions", response(200, chat("ok")))
    generator = OpenAIAnswerGenerator(
        client, model="m", max_completion_tokens=100, temperature=None, max_retries=0
    )
    await generator.generate("q", [source(1, "t")])
    assert "temperature" not in api.requests["chat/completions"][0]


async def test_llm_reranker_orders_by_model_ranking(client: AsyncOpenAI, api: MockOpenAI) -> None:
    api.queue("chat/completions", response(200, chat('{"ranking": [3, 1, 3, 99]}')))
    hits = [hit("one"), hit("two"), hit("three")]
    result = await LLMReranker(client, model="m", max_retries=0).rerank("q", hits)
    assert [h.chunk.text for h in result.hits] == ["three", "one", "two"]
    assert result.hits[0].score > result.hits[1].score > result.hits[2].score
    assert result.usage.total_tokens == 150


async def test_llm_reranker_falls_back_on_errors_and_bad_json(
    client: AsyncOpenAI, api: MockOpenAI
) -> None:
    hits = [hit("one"), hit("two")]
    api.queue(
        "chat/completions",
        response(503, {"error": {"message": "down"}}),
        response(200, chat("not json")),
    )
    reranker = LLMReranker(client, model="m", max_retries=0)
    assert [h.chunk.text for h in (await reranker.rerank("q", hits)).hits] == ["one", "two"]
    assert [h.chunk.text for h in (await reranker.rerank("q", hits)).hits] == ["one", "two"]
    single = await reranker.rerank("q", [hit("only")])
    assert len(single.hits) == 1
    assert reranker.name == "llm"
