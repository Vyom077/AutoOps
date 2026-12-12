---
title: API memory grew to 95% of its limit from an unbounded in-process cache
project: demo-target
service: api
category: resource_exhaustion
tags: [api, memory-leak, memory, container-memory, oom, cache, restart-container, python]
---

# API memory grew to 95% of its limit from an unbounded in-process cache

## Symptoms
- `ContainerMemoryHigh` fired for `demo-target-api`: working set 242 MiB of a 256 MiB limit.
- Memory rose in steps that matched traffic on `GET /recommendations`, and never went down.
- No errors yet; a previous occurrence ended in an `oom` Docker event and exit code 137.

## Root cause
`/recommendations` memoizes a ~1 MB candidate buffer in a module-level dict keyed by request id.
Request ids are unique, so the cache only grows (a memory leak). Under a traffic burst it consumed
the container's memory limit in under a minute.

## Resolution
- Restarted the api container (AutoOps action `restart_container`), which freed the memory
  immediately (working set back to ~60 MiB). Low risk: the api is stateless.
- Follow-up PR: bound the cache with an LRU (`functools.lru_cache(maxsize=256)`) keyed by user id.

## Lessons
- Monotonic memory growth correlated with one endpoint = leak. Restart is the mitigation, a code
  fix is the cure.
- Containers need a memory limit, or a leak takes the whole host down instead of one container.
