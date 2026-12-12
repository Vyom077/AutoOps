"""Tiny open-loop HTTP load generator (stdlib only) used by the `http_load` chaos step.

Fires requests at a fixed rate regardless of how slow responses are (up to --concurrency in
flight), so slow endpoints build up latency the way real traffic would.
"""

import argparse
import threading
import time
import urllib.error
import urllib.request
from collections import Counter

ap = argparse.ArgumentParser()
ap.add_argument("--url", required=True)
ap.add_argument("--rps", type=float, default=10)
ap.add_argument("--seconds", type=float, default=30)
ap.add_argument("--method", default="GET")
ap.add_argument("--concurrency", type=int, default=32)
a = ap.parse_args()

stats: Counter = Counter()
lock = threading.Lock()
slots = threading.BoundedSemaphore(a.concurrency)


def hit() -> None:
    try:
        req = urllib.request.Request(a.url, method=a.method)
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()
            key = str(resp.status)
    except urllib.error.HTTPError as exc:
        key = str(exc.code)
    except Exception as exc:  # noqa: BLE001
        key = exc.__class__.__name__
    finally:
        slots.release()
    with lock:
        stats[key] += 1


print(f"http_load: {a.method} {a.url} at {a.rps} rps for {a.seconds}s", flush=True)
start = time.monotonic()
sent = skipped = 0
next_report = start + 10
while (now := time.monotonic()) - start < a.seconds:
    due = start + sent / a.rps
    if due > now:
        time.sleep(min(due - now, 0.05))
        continue
    sent += 1
    if slots.acquire(blocking=False):
        threading.Thread(target=hit, daemon=True).start()
    else:
        skipped += 1
    if now >= next_report:
        with lock:
            print(f"  t+{now - start:4.0f}s sent={sent} results={dict(stats)}", flush=True)
        next_report += 10
deadline = time.monotonic() + 15
while time.monotonic() < deadline and threading.active_count() > 1:
    time.sleep(0.1)
print(f"http_load done: sent={sent} skipped(concurrency)={skipped} results={dict(stats)}")
