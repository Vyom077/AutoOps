---
title: Recommendations degraded while Qdrant replayed its WAL after a restart
project: demo-target
service: qdrant
category: dependency_down
tags: [qdrant, vector-db, readyz, wal, restart, healthcheck]
---

# Recommendations degraded while Qdrant replayed its WAL after a restart

## Symptoms
- api `/health` reported `qdrant: error: HTTPStatusError` and the api healthcheck went `unhealthy`.
- `GET http://qdrant:6333/readyz` returned 503 for ~90 s after the Qdrant container restarted.
- Product and cart endpoints were unaffected.

## Root cause
Qdrant was restarted after a host reboot and replayed a large write-ahead log before reporting
ready. The api's health endpoint treats Qdrant as a hard dependency, so the whole api looked
unhealthy even though only recommendations depend on it.

## Resolution
- Waited for Qdrant to finish recovery; no action needed. Restarting Qdrant again would have
  restarted the WAL replay.
- Follow-up: make Qdrant a soft dependency in `/health` (report `degraded`, not 503).

## Lessons
- Check `readyz` and Qdrant logs (`Recovering collection`) before restarting it.
