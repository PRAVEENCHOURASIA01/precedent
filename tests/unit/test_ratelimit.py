from __future__ import annotations

import fakeredis
from redis.exceptions import ConnectionError as RedisConnectionError

from precedent.infrastructure.ratelimit import InMemoryRateLimiter, RedisRateLimiter


async def test_in_memory_limiter() -> None:
    limiter = InMemoryRateLimiter(limit_per_minute=2)
    decisions = [await limiter.hit("key") for _ in range(3)]
    assert [d.allowed for d in decisions] == [True, True, False]
    assert decisions[0].remaining == 1
    assert decisions[2].reset_s > 0
    assert (await limiter.hit("other")).allowed


async def test_zero_disables_limiting() -> None:
    limiter = InMemoryRateLimiter(limit_per_minute=0)
    assert all([(await limiter.hit("k")).allowed for _ in range(500)])


async def test_redis_limiter() -> None:
    limiter = RedisRateLimiter(fakeredis.FakeAsyncRedis(), limit_per_minute=3)
    decisions = [await limiter.hit("key") for _ in range(4)]
    assert [d.allowed for d in decisions] == [True, True, True, False]
    assert [d.remaining for d in decisions] == [2, 1, 0, 0]
    assert decisions[-1].limit == 3


async def test_redis_limiter_fails_open() -> None:
    class Broken:
        def register_script(self, _: str) -> object:
            async def script(**_: object) -> None:
                raise RedisConnectionError("down")

            return script

    limiter = RedisRateLimiter(Broken(), limit_per_minute=1)
    assert (await limiter.hit("k")).allowed
