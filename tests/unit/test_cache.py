from __future__ import annotations

import fakeredis
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from precedent.infrastructure.cache import CachedEmbeddingProvider, NullCache, RedisCache
from tests.fakes import CountingEmbedder, DictCache


@pytest.fixture
def redis() -> fakeredis.FakeAsyncRedis:
    return fakeredis.FakeAsyncRedis()


async def test_redis_cache_round_trip(redis: fakeredis.FakeAsyncRedis) -> None:
    cache = RedisCache(redis)
    await cache.set("a", b"1", ttl_s=60)
    await cache.set_many([("b", b"2"), ("c", b"3")], ttl_s=60)
    assert await cache.get("a") == b"1"
    assert await cache.get_many(["a", "missing", "c"]) == [b"1", None, b"3"]
    assert await cache.get_many([]) == []
    assert 0 < await redis.ttl("precedent:a") <= 60
    await cache.set_many([], ttl_s=60)


async def test_redis_cache_fails_open() -> None:
    class Broken:
        async def get(self, *_: object) -> None:
            raise RedisConnectionError("down")

        async def mget(self, *_: object) -> None:
            raise RedisConnectionError("down")

        def pipeline(self, *_: object, **__: object) -> None:
            raise RedisConnectionError("down")

        async def set(self, *_: object, **__: object) -> None:
            raise RedisConnectionError("down")

    cache = RedisCache(Broken())
    assert await cache.get("a") is None
    assert await cache.get_many(["a", "b"]) == [None, None]
    await cache.set("a", b"1", ttl_s=1)
    await cache.set_many([("a", b"1")], ttl_s=1)


async def test_null_cache() -> None:
    cache = NullCache()
    await cache.set("a", b"1", 10)
    await cache.set_many([("a", b"1")], 10)
    assert await cache.get("a") is None
    assert await cache.get_many(["a", "b"]) == [None, None]


async def test_cached_embeddings_only_embed_misses() -> None:
    inner = CountingEmbedder()
    embedder = CachedEmbeddingProvider(inner, DictCache(), ttl_s=60)
    first = await embedder.embed(["alpha", "beta"])
    second = await embedder.embed(["beta", "gamma", "alpha"])
    assert inner.texts == ["alpha", "beta", "gamma"]
    assert second.vectors[0] == pytest.approx(first.vectors[1], abs=1e-6)
    assert second.vectors[2] == pytest.approx(first.vectors[0], abs=1e-6)
    assert second.usage.prompt_tokens == 1  # only "gamma" was billed
    assert embedder.model == inner.model
    assert (await embedder.embed([])).vectors == []


async def test_cache_keys_include_the_model() -> None:
    cache = DictCache()
    await CachedEmbeddingProvider(CountingEmbedder(), cache, ttl_s=60).embed(["x"])
    assert all("offline-hash-1536" in key for key in cache.data)
