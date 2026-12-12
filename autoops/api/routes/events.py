from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from autoops.api.deps import get_services
from autoops.services import Services

router = APIRouter(tags=["events"])


@router.get("/events/stream")
async def event_stream(
    request: Request, services: Services = Depends(get_services)
) -> StreamingResponse:
    async def gen() -> AsyncIterator[str]:
        async for message in services.bus.stream(services.env.sse_ping_seconds):
            if await request.is_disconnected():
                break
            yield message

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
