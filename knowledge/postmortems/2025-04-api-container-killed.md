---
title: Shop API container died (exit 137) and stayed down
project: demo-target
service: api
category: crash
tags: [api, crash, exit-137, sigkill, die, container-down, restart-container, service-down]
---

# Shop API container died (exit 137) and stayed down

## Symptoms
- Docker `die` event for `demo-target-api` with `exitCode=137`, no `oom` event.
- `ServiceDown` fired: Prometheus could not scrape `demo-target-api:8000` (`up == 0`).
- nginx returned `502 Bad Gateway` for `/api/*`; the container was in state `exited`.
- No error or traceback in the last api log lines: the process was killed, it did not crash itself.

## Root cause
The api process received SIGKILL from outside (a cleanup script run with `docker kill` against the
wrong container name filter). Exit code 137 = 128 + 9 (SIGKILL). Because the container was killed
through the Docker API, Docker treats it as manually stopped and the `unless-stopped` restart policy
does not restart it.

## Resolution
- `docker restart demo-target-api` (AutoOps action `restart_container` on `api`).
- Healthcheck `healthy` after ~5 s, `ServiceDown` resolved on the next scrape.

## Lessons
- Exit 137 without an `oom` event means an external SIGKILL; check who issued it (`docker events`).
- A killed container stays down regardless of restart policy; restarting it is low-risk and fast.
