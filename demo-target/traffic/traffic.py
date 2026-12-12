"""Steady background shopper traffic for demo-target (stdlib only).

Real shops always have users, so failures show up in request metrics the moment they start and
stay visible until fixed. Hits only "healthy" paths at a low rate: product list, product pages
and non-empty carts.
"""

import os
import random
import time
import urllib.error
import urllib.request

TARGET = os.getenv("TARGET", "http://api:8000").rstrip("/")
RPS = float(os.getenv("RPS", "2"))
PATHS = (
    ["/products"] * 4
    + [f"/products/{i}" for i in (1, 2, 3, 4)]
    + ["/carts/1/summary", "/carts/2/summary"]
)

ok = err = 0
last_report = time.monotonic()
while True:
    path = random.choice(PATHS)
    try:
        with urllib.request.urlopen(TARGET + path, timeout=10) as resp:
            resp.read()
        ok += 1
    except urllib.error.HTTPError:
        err += 1
    except Exception:  # noqa: BLE001 - connection refused, timeouts while the api is down
        err += 1
        time.sleep(1)
    if time.monotonic() - last_report > 60:
        print(f"traffic: {ok} ok, {err} errors in the last minute", flush=True)
        ok = err = 0
        last_report = time.monotonic()
    time.sleep(random.expovariate(RPS))
