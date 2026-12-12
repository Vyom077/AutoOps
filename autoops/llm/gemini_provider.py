"""Google Gemini through the official ``google-genai`` SDK.

Why the SDK and not Gemini's OpenAI-compatible endpoint: the SDK has first-class structured
output (``response_schema`` with the pydantic model), native embeddings and a real model list,
while the compatibility layer is documented as limited for structured output. Sampling is left at
the model default (Gemini 3 models are tuned for their default temperature).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from autoops.llm.providers import Reply

EMBED_BATCH = 100  # the embeddings API takes up to 100 texts per request


def make_client(api_key: str, base_url: str | None, timeout: float) -> Any:
    from google import genai
    from google.genai import types

    http = types.HttpOptions(timeout=int(timeout * 1000), base_url=base_url or None)
    return genai.Client(api_key=api_key, http_options=http)


class GeminiAdapter:
    provider = "gemini"

    def __init__(self, client: Any):
        self._client = client

    async def structured(
        self,
        *,
        model: str,
        system: str,
        user: str,
        schema: type[Any],
        temperature: float,  # noqa: ARG002  (provider default is used)
        sent: Callable[[int], None],
    ) -> Reply:
        from google.genai import types

        from autoops.llm.client import parse_model_output

        sent(len(system.encode()) + len(user.encode()))
        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_schema=schema,
        )
        response = await self._client.aio.models.generate_content(
            model=model, contents=user, config=config
        )
        parsed = getattr(response, "parsed", None)
        if not isinstance(parsed, schema):
            parsed = parse_model_output(getattr(response, "text", None) or "", schema)
        usage = getattr(response, "usage_metadata", None)
        tokens = getattr(usage, "total_token_count", None) if usage is not None else None
        return Reply(parsed, getattr(response, "model_version", None) or model, tokens)

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for i in range(0, len(texts), EMBED_BATCH):
            chunk = texts[i : i + EMBED_BATCH]
            response = await self._client.aio.models.embed_content(model=model, contents=chunk)
            vectors.extend(list(e.values or []) for e in response.embeddings or [])
        return vectors

    async def list_models(self) -> list[str]:
        ids: list[str] = []
        pager = await self._client.aio.models.list()
        async for m in pager:
            name = str(getattr(m, "name", "") or "").removeprefix("models/")
            actions = getattr(m, "supported_actions", None) or []
            if name and (not actions or {"generateContent", "embedContent"} & set(actions)):
                ids.append(name)
        return sorted(set(ids))

    async def ping(self, model: str, sent: Callable[[int], None]) -> None:
        prompt = "Reply with OK."
        sent(len(prompt.encode()))
        await self._client.aio.models.generate_content(model=model, contents=prompt)
