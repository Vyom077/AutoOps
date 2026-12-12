---
title: Postgres stopped accepting writes when the host disk filled up with container logs
project: billing
service: postgres
category: resource_exhaustion
tags: [disk, disk-full, ENOSPC, postgres, logs, json-file, log-rotation]
---

# Postgres stopped accepting writes when the host disk filled up with container logs

## Symptoms
- Postgres logs: `PANIC: could not write to file "pg_wal/xlogtemp.123": No space left on device`,
  then the container restarted in a loop.
- `df -h /var/lib/docker` at 100%; `/var/lib/docker/containers/*/*-json.log` used 38 GB.
- All writes from the api failed with `asyncpg.exceptions.ConnectionDoesNotExistError`.

## Root cause
A debug log level left enabled on the worker produced ~2 GB of logs per hour. Docker's default
`json-file` log driver has no size limit, so the log file filled the disk that also holds the
Postgres volume.

## Resolution
- Truncated the runaway log file and set the worker back to `INFO`.
- Added `logging: {driver: json-file, options: {max-size: 10m, max-file: "3"}}` to every service.
- Postgres recovered by itself after space was freed (WAL replay, no data loss).

## Lessons
- `No space left on device` from a database is usually caused by something else on the same disk.
- Always cap container log size.
