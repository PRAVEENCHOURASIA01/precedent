---
title: "Runbook: cache-cluster eviction storm"
services: [cache-cluster, auth-service, session-store]
tags: [redis, memory]
---

# Cache cluster: eviction storm

## Symptoms

- `redis_evicted_keys_total` rising faster than 1,000 per second on `cache-cluster`.
- Login latency p99 above 2 seconds because sessions are evicted and rebuilt from the database.
- `auth-service` logs `WARN session cache miss rate above 40%`.

## Diagnosis

1. `redis-cli -h cache-cluster INFO memory`: compare `used_memory` with `maxmemory`.
2. `redis-cli --bigkeys` to find unexpectedly large keys. A feature that caches whole
   responses without a TTL is the usual cause.
3. Check `maxmemory-policy`; it must be `allkeys-lru` for the cache and `noeviction` for the
   separate `session-store`.

## Mitigation

1. Delete the offending key pattern in batches with `SCAN` and `UNLINK`; never use `KEYS` in
   production.
2. Temporarily raise `maxmemory` by 20% if the node has headroom.
3. Move sessions to the dedicated `session-store` instance if they were written to the shared
   cache by mistake.

## Prevention

Every cache write must set a TTL. The linter rule `cache-ttl-required` enforces this in CI.
