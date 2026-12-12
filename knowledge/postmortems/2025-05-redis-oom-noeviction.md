---
title: Redis hit maxmemory (noeviction) after a session import job, writes failed with OOM
project: demo-target
service: redis
category: resource_exhaustion
tags: [redis, oom, maxmemory, noeviction, memory, flush, session, flush-redis-keys]
---

# Redis hit maxmemory (noeviction) after a session import job, writes failed with OOM

## Symptoms
- `RedisMemoryHigh` fired: `redis_memory_used_bytes / redis_memory_max_bytes` above 100%.
- `HighErrorRate` on the api shortly after. api logs:
  `redis.exceptions.OutOfMemoryError: OOM command not allowed when used memory > 'maxmemory'.`
  on `INCR views:*` and `SET products:all`.
- `redis-cli INFO keyspace` showed thousands of large `session:bulk:*` keys with no TTL.

## Root cause
A one-off session import job wrote ~1 MB session blobs under `session:bulk:*` without a TTL. Redis
runs with `maxmemory 64mb` and `maxmemory-policy noeviction`, so once memory was full Redis rejected
every write command instead of evicting. The api's product cache and view counters are writes, so
shopper requests started failing.

## Resolution
- Deleted the offending keys: `redis-cli --scan --pattern 'session:bulk:*' | xargs redis-cli DEL`
  (AutoOps action `flush_redis_keys` with `pattern: "session:bulk:*"`).
- Memory dropped from 70 MB to 2 MB, writes succeeded immediately, error rate back to 0.
- Did NOT flush the whole database: view counters are not reproducible.

## Lessons
- With `noeviction`, Redis memory full == all writes fail. Find the big key prefix with
  `redis-cli --bigkeys` / `--scan` before flushing anything.
- Every key written by batch jobs must have a TTL.
- Consider `allkeys-lru` for cache-only Redis instances.
