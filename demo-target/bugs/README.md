# Seeded code bugs

The demo shop carries six deliberate, realistic code bugs so the **code-fix flow** (stack trace →
AutoOps reads the file from GitHub → the model writes a fix → pull request → you merge → you
redeploy → AutoOps resolves) can be demonstrated and tested whenever you like.

| Scenario (Chaos Lab / `make chaos SCENARIO=…`) | Route | What breaks | Exception | A correct fix |
|---|---|---|---|---|
| `code-bug` | `GET /carts/3/summary` | empty cart: average price divides by the item count | `ZeroDivisionError` | guard `item_count == 0` |
| `code-bug-search` | `GET /products/search?q=mouse` | `min_price` is documented as optional but indexed directly | `KeyError: 'min_price'` | treat it as optional |
| `code-bug-order` | `GET /orders/999999` | unknown order is passed to `order_view` as `None` | `TypeError: 'NoneType' object is not subscriptable` | return 404 |
| `code-bug-loyalty` | `GET /customers/7/loyalty?points=450` | one tier per 100 points but only 3 tiers | `IndexError: list index out of range` | cap at the top tier |
| `code-bug-checkout` | `GET /checkout/preview?qty=3` | the query string `qty` is a `str` compared with `10` | `TypeError: '>' not supported between 'str' and 'int'` | convert `qty` to `int` |
| `code-bug-delivery` | `GET /delivery-estimate?ship_date=2026-11-02T10:30:00` | only `YYYY-MM-DD` is parsed, partners send timestamps | `ValueError: unconverted data remains` | accept ISO timestamps |

Each scenario sends 80 s of errors at 6–8 requests/s on top of the shop's normal traffic, which
fires the `HighErrorRate` alert in about 40 s. Normal requests to the same routes keep working
(for example `/products/search?q=mouse&min_price=10`), so only the bug is to blame.

## Using them

1. **One at a time.** Run one `code-bug*` scenario, let AutoOps open its PR, merge it, redeploy
   (`git pull`, then `docker compose -f demo-target/docker-compose.yml up -d --build api`), and wait
   for the incident to resolve. Two at once share one alert and one incident, and the stack traces
   of the earlier bug stay in the logs for a while.
2. **Re-arm** when you want them back (a merged fix removes its bug from `main`):

   ```bash
   git checkout main && git pull
   make rearm-bugs
   ```

   This restores `demo-target/bugs/app.armed.py` (the pristine, all-bugs-armed app) as
   `demo-target/api/app.py`, commits it to `main` (AutoOps reads and patches `main`) and rebuilds
   the demo api. It refuses to run on another branch or with uncommitted changes to the app.

## Notes

- `demo-target/api/app.py` is what runs. `app.armed.py` is the reference copy; if you change the
  demo app on purpose, change both.
- The tests (`tests/test_demo_bugs.py`) load `app.armed.py` with a fake database and check that every
  scenario's URL crashes, that normal requests work, and that the re-arm script behaves.
