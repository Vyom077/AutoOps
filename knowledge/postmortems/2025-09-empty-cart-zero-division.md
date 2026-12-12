---
title: ZeroDivisionError in cart summary for users with empty carts
project: demo-target
service: api
category: code_bug
tags: [api, code-bug, ZeroDivisionError, 500, traceback, cart, pull-request, python]
---

# ZeroDivisionError in cart summary for users with empty carts

## Symptoms
- `HighErrorRate` on the api; all errors on `GET /carts/{cart_id}/summary`.
- api logs contained the same traceback on every failing request:
  ```
  File "/app/app.py", line 250, in cart_summary
      average_price = total / item_count
  ZeroDivisionError: division by zero
  ```
- Only carts with no items failed (new sign-ups from a campaign); carts with items were fine.
- No infrastructure signal: containers, Postgres and Redis healthy, no recent restart.

## Root cause
`cart_summary` in `demo-target/api/app.py` computes the average item price as
`total / item_count` without handling an empty cart, where `item_count == 0`. The bug shipped
with the "average item price" UI feature and stayed hidden until a campaign brought in many new
users whose carts were empty.

## Resolution
- Code fix via pull request: return `average_item_price = 0` (or `null`) when `item_count == 0`
  and add a unit test for the empty cart.
- Restarting or rolling back the container does not fix a deterministic code bug; the fix had to
  be deployed.

## Lessons
- A traceback that repeats identically on one endpoint and depends on input = code bug: open a PR
  instead of restarting.
- Add tests for empty collections on every aggregate computation.
