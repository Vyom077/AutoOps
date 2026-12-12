---
title: API p95 latency above 1s during month-end sales report polling
project: demo-target
service: api
category: resource_exhaustion
tags: [api, latency, p95, slow-query, postgres, missing-index, connection-pool, reports]
---

# API p95 latency above 1s during month-end sales report polling

## Symptoms
- `HighLatency` on the api: p95 rose from ~10 ms to ~1.8 s; no 5xx.
- Almost all slow requests were `GET /reports/sales`; `GET /products` latency also rose because
  requests waited for a free Postgres pool connection.
- `pg_stat_activity` showed 5-7 `active` sessions running the sales aggregate; no locks, no idle leak.
- CPU and memory of all containers normal; no deploy.

## Root cause
The finance dashboard polls `GET /reports/sales` every few seconds at month-end. The report
re-aggregates the whole `orders` table on each call (no index on `orders.created_at`, no caching),
taking 1.2-1.8 s per call. The polling traffic kept most of the api's 10-connection pool busy.

## Resolution
- No safe automatic runtime fix: restarting the api does not help and Postgres was healthy.
  Escalated to the on-call engineer (AutoOps `noop_escalate`), who asked finance to pause polling.
- Long-term: added `CREATE INDEX CONCURRENTLY orders_created_at_idx ON orders (created_at)` and a
  60 s Redis cache for the report.

## Lessons
- High latency without errors and with many `active` (not `idle`) Postgres sessions points to slow
  queries, not leaks. Look at which path dominates `http_request_duration_seconds`.
- Expensive reporting endpoints need caching or a separate read replica.
