"""Central egress accounting: *what leaves the network, how much, how much was redacted*.

Only metadata is recorded (destination, size, number of redactions), never content. Every
LLM call, Slack message and content-carrying GitHub call goes through :func:`get_recorder`.
The recorder is process-wide; ``create_app`` installs a fresh one.
"""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from autoops.redact import redact

Destination = Literal["llm", "anthropic", "gemini", "github", "gitlab", "slack"]
LAST_CALLS = 50
WINDOW = timedelta(hours=24)


@dataclass(frozen=True)
class EgressCall:
    at: datetime
    destination: Destination
    bytes: int
    redactions: int


@dataclass
class Totals:
    calls: int = 0
    bytes: int = 0
    redactions: int = 0


class EgressRecorder:
    def __init__(self, *, redact_ips: bool = False) -> None:
        self.redact_ips = redact_ips
        self._calls: deque[EgressCall] = deque(maxlen=LAST_CALLS)
        # per-minute buckets keep the 24 h totals bounded regardless of call volume
        self._buckets: dict[datetime, Totals] = {}
        self._lock = threading.Lock()

    def record(self, destination: Destination, nbytes: int, redactions: int = 0) -> None:
        now = datetime.now(UTC)
        call = EgressCall(now, destination, max(0, int(nbytes)), max(0, int(redactions)))
        minute = now.replace(second=0, microsecond=0)
        with self._lock:
            self._calls.append(call)
            b = self._buckets.setdefault(minute, Totals())
            b.calls += 1
            b.bytes += call.bytes
            b.redactions += call.redactions
            self._prune(now)

    def _prune(self, now: datetime) -> None:
        cutoff = now - WINDOW
        for k in [k for k in self._buckets if k < cutoff.replace(second=0, microsecond=0)]:
            del self._buckets[k]

    def last_calls(self) -> list[EgressCall]:
        """Newest first."""
        with self._lock:
            return list(reversed(self._calls))

    def totals_24h(self) -> Totals:
        with self._lock:
            self._prune(datetime.now(UTC))
            t = Totals()
            for b in self._buckets.values():
                t.calls += b.calls
                t.bytes += b.bytes
                t.redactions += b.redactions
            return t

    def scrub(self, text: str, enabled: bool) -> tuple[str, int]:
        """Redact ``text`` when ``enabled``; returns (text, number of redactions)."""
        if not enabled:
            return text, 0
        r = redact(text, ips=self.redact_ips)
        return r.text, r.count

    def reset(self) -> None:
        with self._lock:
            self._calls.clear()
            self._buckets.clear()


_recorder = EgressRecorder()


def get_recorder() -> EgressRecorder:
    return _recorder


def set_recorder(recorder: EgressRecorder) -> None:
    global _recorder
    _recorder = recorder
