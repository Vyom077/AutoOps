---
title: 5xx storm on /products caused by a truncated JSON value in the Redis cache
project: demo-target
service: api
category: data_corruption
tags: [api, redis, cache, json, JSONDecodeError, 5xx, error-rate, poisoned-cache, flush-redis-keys]
---

# 5xx storm on /products caused by a truncated JSON value in the Redis cache

## Symptoms
- `HighErrorRate` on the api: 100% of `GET /products` returned 500; other endpoints were fine.
- api logs: `json.decoder.JSONDecodeError: Unterminated string starting at: line 1 column 32`
  raised from `list_products` in `app.py`.
- `redis-cli GET products:all` returned a truncated document: `[{"id": 1, "name": "keyboard", "pri`.
- Redis, Postgres and the api container were all healthy.

## Root cause
A writer process crashed half-way while writing the product list into the `products:all` cache key
and left a partial value without a TTL. `GET /products` trusts the cache and calls `json.loads()`
on whatever it finds, with no fallback to the database, so every request failed until the key was
removed. A marketing e-mail sent the same hour amplified the impact.

## Resolution
- Deleted the poisoned key: `redis-cli DEL products:all` (AutoOps action `flush_redis_keys`,
  `pattern: "products:*"`). The next request rebuilt the cache from Postgres; errors stopped at once.
- Follow-up PR: treat an undecodable cache entry as a miss (delete it and read from Postgres).

## Lessons
- 500s on a single cached endpoint while every dependency is healthy: inspect the cache value.
- Deleting cache keys is safe; the source of truth is Postgres.
