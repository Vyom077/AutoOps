"""Anthropic (Claude) through the official SDK.

Structured output uses ``messages.parse`` with the pydantic schema (JSON outputs), never forced
tool use: newer Claude models reject a forced ``tool_choice``. Sampling parameters are not sent
(Claude 5.x models reject non-default ``temperature``); thinking is left at the model default.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from autoops.llm.providers import ModelRefused, Reply

MAX_TOKENS = 16000  # room for adaptive thinking plus the JSON answer; stays under HTTP timeouts


def make_client(api_key: str, base_url: str | None, timeout: float) -> Any:
    from anthropic import AsyncAnthropic

    return AsyncAnthropic(
        api_key=api_key, base_url=base_url or None, timeout=timeout, max_retries=1
    )


class AnthropicAdapter:
    provider = "anthropic"

    def __init__(self, client: Any):
        self._client = client

    async def structured(
        self,
        *,
        model: str,
        system: str,
        user: str,
        schema: type[Any],
        temperature: float,  # noqa: ARG002  (Claude 5.x rejects non-default sampling)
        sent: Callable[[int], None],
    ) -> Reply:
        sent(len(system.encode()) + len(user.encode()))
        response = await self._client.messages.parse(
            model=model,
            max_tokens=MAX_TOKENS,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_format=schema,
        )
        if getattr(response, "stop_reason", None) == "refusal":
            details = getattr(response, "stop_details", None)
            raise ModelRefused(str(getattr(details, "category", None) or "refusal"))
        usage = getattr(response, "usage", None)
        tokens = None
        if usage is not None:
            tokens = (getattr(usage, "input_tokens", 0) or 0) + (
                getattr(usage, "output_tokens", 0) or 0
            )
        return Reply(
            getattr(response, "parsed_output", None), getattr(response, "model", model), tokens
        )

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:  # pragma: no cover
        raise NotImplementedError("Anthropic has no embeddings API")

    async def list_models(self) -> list[str]:
        ids: list[str] = []
        async for m in self._client.models.list(limit=100):
            ids.append(m.id)
        return sorted(set(ids))

    async def ping(self, model: str, sent: Callable[[int], None]) -> None:
        prompt = "Reply with OK."
        sent(len(prompt.encode()))
        await self._client.messages.create(
            model=model, max_tokens=64, messages=[{"role": "user", "content": prompt}]
        )
