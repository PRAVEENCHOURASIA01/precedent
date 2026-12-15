"""Redis-backed caches. Caches fail open: a Redis outage degrades to cache misses, not errors."""

from __future__ import annotations

import hashlib
from array import array
from typing import TYPE_CHECKING

from redis.exceptions import RedisError

from precedent.domain.models import TokenUsage
from precedent.domain.ports import EmbeddingBatch
from precedent.observability.logging import get_logger
from precedent.observability.metrics import CACHE_EVENTS

if TYPE_CHECKING:
    from collections.abc import Sequence

    from redis.asyncio import Redis

    from precedent.domain.ports import Cache, EmbeddingProvider

log = get_logger(__name__)

KEY_PREFIX = "precedent:"


class RedisCache:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def get(self, key: str) -> bytes | None:
        try:
            value: bytes | None = await self._redis.get(KEY_PREFIX + key)
        except RedisError as exc:
            log.warning("cache.get_failed", error=str(exc))
            return None
        return value

    async def set(self, key: str, value: bytes, ttl_s: int) -> None:
        try:
            await self._redis.set(KEY_PREFIX + key, value, ex=ttl_s or None)
        except RedisError as exc:
            log.warning("cache.set_failed", error=str(exc))

    async def get_many(self, keys: Sequence[str]) -> list[bytes | None]:
        if not keys:
            return []
        try:
            values: list[bytes | None] = await self._redis.mget([KEY_PREFIX + k for k in keys])
        except RedisError as exc:
            log.warning("cache.mget_failed", error=str(exc))
            return [None] * len(keys)
        return values

    async def set_many(self, items: Sequence[tuple[str, bytes]], ttl_s: int) -> None:
        if not items:
            return
        try:
            async with self._redis.pipeline(transaction=False) as pipe:
                for key, value in items:
                    pipe.set(KEY_PREFIX + key, value, ex=ttl_s or None)
                await pipe.execute()
        except RedisError as exc:
            log.warning("cache.mset_failed", error=str(exc))


class NullCache:
    """Used when Redis is not configured."""

    async def get(self, key: str) -> bytes | None:
        return None

    async def set(self, key: str, value: bytes, ttl_s: int) -> None:
        return None

    async def get_many(self, keys: Sequence[str]) -> list[bytes | None]:
        return [None] * len(keys)

    async def set_many(self, items: Sequence[tuple[str, bytes]], ttl_s: int) -> None:
        return None


def _pack(vector: Sequence[float]) -> bytes:
    return array("f", vector).tobytes()


def _unpack(raw: bytes) -> list[float]:
    values = array("f")
    values.frombytes(raw)
    return values.tolist()


class CachedEmbeddingProvider:
    """Caches embeddings by (model, SHA-256 of text) so unchanged chunks are never re-embedded."""

    def __init__(self, inner: EmbeddingProvider, cache: Cache, *, ttl_s: int) -> None:
        self._inner = inner
        self._cache = cache
        self._ttl_s = ttl_s

    @property
    def model(self) -> str:
        return self._inner.model

    def _key(self, text: str) -> str:
        return f"emb:{self._inner.model}:{hashlib.sha256(text.encode()).hexdigest()}"

    async def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        if not texts:
            return await self._inner.embed(texts)
        keys = [self._key(t) for t in texts]
        cached = await self._cache.get_many(keys)
        missing = [i for i, value in enumerate(cached) if value is None]
        CACHE_EVENTS.labels("embedding", "hit").inc(len(texts) - len(missing))
        CACHE_EVENTS.labels("embedding", "miss").inc(len(missing))

        vectors: list[list[float] | None] = [_unpack(v) if v is not None else None for v in cached]
        if not missing:
            return EmbeddingBatch(
                vectors=[v for v in vectors if v is not None], usage=TokenUsage(), model=self.model
            )

        fresh = await self._inner.embed([texts[i] for i in missing])
        for i, vector in zip(missing, fresh.vectors, strict=True):
            vectors[i] = vector
        await self._cache.set_many(
            [(keys[i], _pack(v)) for i, v in zip(missing, fresh.vectors, strict=True)], self._ttl_s
        )
        return EmbeddingBatch(
            vectors=[v for v in vectors if v is not None], usage=fresh.usage, model=fresh.model
        )
