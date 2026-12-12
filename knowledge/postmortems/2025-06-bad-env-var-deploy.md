---
title: API crash loop after a deploy shipped a wrong DATABASE_URL
project: demo-target
service: api
category: bad_deploy
tags: [deploy, env-var, config, crashloop, restart-loop, DATABASE_URL, rollback]
---

# API crash loop after a deploy shipped a wrong DATABASE_URL

## Symptoms
- Repeated Docker `die` events for the api with exit code 3, `RestartCount` increasing every few
  seconds; healthcheck never reached `healthy`.
- api logs at startup: `socket.gaierror: [Errno -2] Name or service not known` raised from
  `asyncpg.create_pool` in the lifespan handler, then `Application startup failed. Exiting.`
- `docker inspect` showed `DATABASE_URL=postgresql://shop:shop@postgres-primary:5432/shop`;
  the previous container used host `postgres`.

## Root cause
A deploy changed `DATABASE_URL` to point at `postgres-primary`, a hostname that only exists in the
staging stack. The api cannot start without its database pool, so it exited on startup and
Docker's restart policy restarted it in a loop.

## Resolution
- Rolled back to the previous container configuration (previous image tag + env), which started
  cleanly. AutoOps action `rollback_image` (human-approved).
- Added a startup config check in CI that resolves every hostname in the env file.

## Lessons
- Crash loop right after a deploy with an error in startup code: diff the env/config against the
  previous container before looking at the code.
