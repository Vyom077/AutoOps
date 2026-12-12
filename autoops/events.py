"""In-process pub/sub that feeds the `/events/stream` Server-Sent Events endpoint."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Event:
    type: str
    data: dict[str, Any]

    def encode(self) -> str:
        return f"event: {self.type}\ndata: {json.dumps(self.data, default=str)}\n\n"


class EventBus:
    def __init__(self, queue_size: int = 1000):
        self._subscribers: set[asyncio.Queue[Event]] = set()
        self._queue_size = queue_size

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def publish(self, type_: str, data: BaseModel | dict[str, Any]) -> None:
        payload = data.model_dump(mode="json") if isinstance(data, BaseModel) else data
        event = Event(type_, payload)
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                log.warning("dropping SSE event %s for a slow subscriber", type_)

    def subscribe(self) -> asyncio.Queue[Event]:
        queue: asyncio.Queue[Event] = asyncio.Queue(self._queue_size)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[Event]) -> None:
        self._subscribers.discard(queue)

    async def stream(
        self, ping_seconds: float = 15.0, stop: asyncio.Event | None = None
    ) -> AsyncIterator[str]:
        """Yield encoded SSE messages forever, with a `ping` event when idle."""
        queue = self.subscribe()
        try:
            yield Event("ping", {}).encode()
            while stop is None or not stop.is_set():
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=ping_seconds)
                except TimeoutError:
                    event = Event("ping", {})
                yield event.encode()
        finally:
            self.unsubscribe(queue)
