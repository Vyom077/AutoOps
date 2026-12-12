---
title: Shop API 500s after the Redis container stopped during host maintenance
project: demo-target
service: redis
category: dependency_down
tags: [redis, dependency, connection-refused, healthcheck, cache, start-container]
---

# Shop API 500s after the Redis container stopped during host maintenance

## Symptoms
- `RedisDown` fired (`redis_up == 0`), followed ~20 s later by `HighErrorRate` on the api.
- api logs full of `redis.exceptions.ConnectionError: Error -2 connecting to redis:6379` and
  `Connection closed by server` on `GET /products` and `GET /products/{id}`.
- The api Docker healthcheck went `unhealthy` (`/health` reported `redis: error: ConnectionError`).
- Postgres and Qdrant were healthy; no deploy in the previous 24 h.

## Root cause
During host maintenance an operator ran `docker stop` on the Redis container to free memory and
did not start it again. Because the container was stopped manually, Docker's
`restart: unless-stopped` policy did not bring it back. The api has no fallback when the cache is
unreachable: every product request reads/writes Redis first, so all of them failed.

## Resolution
- `docker start demo-target-redis` (AutoOps action `start_container` on `redis`).
- Error rate returned to 0 within one scrape interval; the healthcheck recovered on its next run.
- Cache warmed itself on the next requests; no data loss (Redis holds only cache and view counters).

## Timeline
- 10:02 Redis container stopped by operator.
- 10:02 `RedisDown` firing, api healthcheck unhealthy.
- 10:03 `HighErrorRate` firing (100% of `/products*` requests 500).
- 10:09 On-call starts Redis; alerts resolve at 10:10.

## Lessons
- A stopped dependency container is the first thing to check when `RedisDown` and api 5xx fire together.
- Treat the cache as optional in the api: fall back to Postgres when Redis is unreachable.
- Never stop shared containers during maintenance without a ticket.
