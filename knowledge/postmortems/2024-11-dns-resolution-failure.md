---
title: Intermittent "Name or service not known" after the Docker network was recreated
project: billing
service: worker
category: network
tags: [dns, network, docker-network, name-resolution, gaierror, compose]
---

# Intermittent "Name or service not known" after the Docker network was recreated

## Symptoms
- Billing worker logs: `socket.gaierror: [Errno -2] Name or service not known` when connecting to
  `postgres` and `rabbitmq`, roughly every other attempt.
- `HighErrorRate` on the worker's job metrics; the database itself was healthy.
- `docker network inspect billing_default` showed two containers named `postgres` attached
  (an old orphan from a previous compose project name).

## Root cause
The compose project was renamed, leaving orphaned containers from the old project attached to a
shared external network. Docker's embedded DNS returned both the orphan (stopped database with no
data) and the live container for the alias `postgres`, so name resolution alternated between them.

## Resolution
- Removed the orphans: `docker compose -p billing-old down --remove-orphans`.
- Pinned explicit, unique `container_name`s and network aliases for shared networks.

## Lessons
- `gaierror` / flapping connections to a healthy service: check `docker network inspect` for
  duplicate aliases before blaming the service.
