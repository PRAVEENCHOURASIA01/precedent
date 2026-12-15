"""Per-API-key rate limiting (fixed one-minute windows in Redis)."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from redis.exceptions import RedisError

from precedent.observability.logging import get_logger

if TYPE_CHECKING:
    from redis.asyncio import Redis

log = get_logger(__name__)

WINDOW_S = 60

_INCREMENT = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return current
"""


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    allowed: bool
    limit: int
    remaining: int
    reset_s: int


class RateLimiter(Protocol):
    async def hit(self, subject: str) -> RateLimitDecision: ...


def _window() -> tuple[int, int]:
    now = time.time()
    window = int(now // WINDOW_S)
    reset = max(1, int((window + 1) * WINDOW_S - now))
    return window, reset


class RedisRateLimiter:
    def __init__(self, redis: Redis, *, limit_per_minute: int) -> None:
        self._redis = redis
        self._limit = limit_per_minute
        self._script = redis.register_script(_INCREMENT)

    async def hit(self, subject: str) -> RateLimitDecision:
        if self._limit <= 0:
            return RateLimitDecision(allowed=True, limit=0, remaining=0, reset_s=0)
        window, reset = _window()
        try:
            count = int(
                await self._script(keys=[f"precedent:rl:{subject}:{window}"], args=[WINDOW_S + 5])
            )
        except RedisError as exc:  # fail open: availability over strict limiting
            log.warning("ratelimit.redis_failed", error=str(exc))
            return RateLimitDecision(
                allowed=True, limit=self._limit, remaining=self._limit, reset_s=reset
            )
        return RateLimitDecision(
            allowed=count <= self._limit,
            limit=self._limit,
            remaining=max(0, self._limit - count),
            reset_s=reset,
        )


class InMemoryRateLimiter:
    """Single-process limiter for development without Redis."""

    def __init__(self, *, limit_per_minute: int) -> None:
        self._limit = limit_per_minute
        self._counts: dict[tuple[str, int], int] = {}

    async def hit(self, subject: str) -> RateLimitDecision:
        if self._limit <= 0:
            return RateLimitDecision(allowed=True, limit=0, remaining=0, reset_s=0)
        window, reset = _window()
        self._counts = {k: v for k, v in self._counts.items() if k[1] == window}
        count = self._counts.get((subject, window), 0) + 1
        self._counts[(subject, window)] = count
        return RateLimitDecision(
            allowed=count <= self._limit,
            limit=self._limit,
            remaining=max(0, self._limit - count),
            reset_s=reset,
        )
