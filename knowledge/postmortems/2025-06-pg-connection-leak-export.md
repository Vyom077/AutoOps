---
title: Postgres max_connections nearly exhausted by leaked export connections
project: demo-target
service: postgres
category: resource_exhaustion
tags: [postgres, connections, max_connections, connection-leak, idle, pg_stat_activity, kill-idle-connections]
---

# Postgres max_connections nearly exhausted by leaked export connections

## Symptoms
- `PostgresConnectionsHigh` fired: 27 of 30 connections in use (90%).
- `pg_stat_activity` showed ~24 sessions in state `idle` with `application_name = 'shop-export'`,
  all idle for minutes; the api's own pool used only 2-3 connections.
- Shortly after, new connections started failing with
  `FATAL: sorry, too many clients already` / `asyncpg.exceptions.TooManyConnectionsError`.

## Root cause
`GET /orders/export` opens a dedicated asyncpg connection per export (to avoid holding a pool slot)
and stores it in a module-level registry of "running exports" so it can be cancelled. Entries are
never removed and the connection is never closed, so every export leaks one idle server
connection. Month-end the finance team ran ~25 exports in a few seconds.

## Resolution
- Terminated the idle leaked sessions:
  `SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE state = 'idle' AND state_change < now() - interval '20 seconds';`
  (AutoOps action `kill_idle_pg_connections`, `idle_seconds: 20`).
- Connections dropped back to 3; no restart of Postgres or the api was needed.
- Follow-up fix: close the connection in a `finally` block and remove it from the registry.

## Lessons
- When connection count is high, group `pg_stat_activity` by `application_name` and `state` first:
  many `idle` sessions from one client = leak, many `active` = slow queries.
- Killing idle sessions is safe and fast; restarting Postgres is not needed.
