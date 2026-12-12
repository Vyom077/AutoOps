"""LLM access with structured outputs, four modes and three hosted providers.

* ``off``    never builds a client; callers fall back to deterministic heuristics.
* ``openai`` HOSTED providers: OpenAI (or a compatible endpoint set via ``base_url``), Anthropic
             (Claude) and Google Gemini, each with its own key. Every role (fast / reasoning /
             code) and the embeddings pick a provider and a model; a role whose provider has no
             key falls back to the next provider that has one, then to the rule-based path.
* ``local``  an OpenAI-compatible server inside the network (``base_url``); the key is optional.
             Hosted providers are never called in this mode.
* ``auto``   ``openai`` (hosted) when any key is set, otherwise ``off``.

Everything that is sent, to ANY provider, goes through :mod:`autoops.egress`: the SYSTEM and USER
payload is redacted first (when ``llm_redact`` is on) and only metadata (size, redaction count) is
recorded, per destination. The model's answer is used as is. ``structured`` returns ``None`` when
the call is impossible or failed, so callers fall back to heuristics; ``last_error`` says why.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from autoops.egress import get_recorder
from autoops.llm import providers as prov
from autoops.llm.embeddings import OPENAI_DIMS, Embedder, HashEmbedder
from autoops.llm.providers import ProviderId, Reply, friendly_error, label_model
from autoops.observability.tracing import Tracer
from autoops.settings_store import RuntimeSettings

log = logging.getLogger(__name__)

Role = Literal["fast", "reasoning", "code"]
LOCAL_PLACEHOLDER_KEY = "not-needed"
MODELS_CACHE_SECONDS = 60.0


def _friendly_error(exc: Exception) -> str:
    """Kept for callers and tests that import it: the provider-neutral wording."""
    return friendly_error(exc)


@dataclass
class LLMResult[T]:
    value: T
    model: str  # OpenAI ids as they are; other providers as "anthropic/<id>", "gemini/<id>"
    tokens: int | None
    provider: ProviderId = "openai"


def _default_factory(api_key: str, base_url: str | None, timeout: float) -> Any:
    from openai import AsyncOpenAI

    return AsyncOpenAI(api_key=api_key, base_url=base_url, timeout=timeout, max_retries=1)


# ---- JSON extraction (local models often wrap or pad the JSON) ----

_FENCE = re.compile(r"```(?:json|JSON)?\s*(.*?)```", re.DOTALL)


def extract_json_candidates(text: str) -> list[Any]:
    """Every JSON object/array found in ``text``: the whole text, fenced blocks, then any
    object embedded in prose."""
    out: list[Any] = []
    text = (text or "").strip()
    if not text:
        return out
    try:
        return [json.loads(text)]
    except ValueError:
        pass
    pieces = [m.strip() for m in _FENCE.findall(text)] or [text]
    decoder = json.JSONDecoder()
    for piece in pieces:
        idx = 0
        while True:
            idx = piece.find("{", idx)
            if idx < 0:
                break
            try:
                obj, end = decoder.raw_decode(piece, idx)
            except ValueError:
                idx += 1
                continue
            out.append(obj)
            idx = end
    return out


def parse_model_output[T: BaseModel](text: str, schema: type[T]) -> T | None:
    for candidate in extract_json_candidates(text):
        try:
            return schema.model_validate(candidate)
        except ValidationError:
            continue
    return None


# ---- embeddings through the same guard ----


class _GuardedEmbeddings:
    def __init__(self, llm: LLM, raw: Any):
        self._llm = llm
        self._raw = raw

    async def create(self, model: str, input: Any, **kwargs: Any) -> Any:  # noqa: A002
        llm = self._llm
        texts = [input] if isinstance(input, str) else list(input)
        s = llm._settings()
        mode = llm.mode
        if mode == "openai":  # local servers and the hash embedder never leave the network
            rec = get_recorder()
            scrubbed = [rec.scrub(t, s.llm_redact) for t in texts]
            texts = [t for t, _ in scrubbed]
            rec.record("llm", sum(len(t.encode()) for t in texts), sum(n for _, n in scrubbed))
        try:
            response = await self._raw.embeddings.create(model=model, input=texts, **kwargs)
        except Exception as exc:
            if mode != "local":
                raise
            log.warning("local /embeddings failed (%s); using hash embeddings", exc)
            dim = OPENAI_DIMS.get(model) or llm._embed_dim or 512
            vectors = await HashEmbedder(dim).embed(texts)
            return SimpleNamespace(
                data=[SimpleNamespace(index=i, embedding=v) for i, v in enumerate(vectors)]
            )
        data = getattr(response, "data", None) or []
        if data:
            llm._embed_dim = len(data[0].embedding)
        return response


class _GuardedClient:
    """The raw client with embeddings routed through redaction / accounting."""

    def __init__(self, llm: LLM, raw: Any):
        self._raw = raw
        self.embeddings = _GuardedEmbeddings(llm, raw)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._raw, name)


class HostedEmbedder:
    """Embeddings from a hosted provider other than OpenAI (Gemini). Redacted and accounted like
    every other outbound payload; the vector size is learned from the first answer."""

    def __init__(self, llm: LLM, adapter: Any, provider: ProviderId, model: str):
        self._llm = llm
        self._adapter = adapter
        self.provider = provider
        self.model = model
        self.name = model
        self.dim = llm._dims.get((provider, model), 0)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        llm = self._llm
        rec = get_recorder()
        scrubbed = [rec.scrub(t, llm._settings().llm_redact) for t in texts]
        clean = [t for t, _ in scrubbed]
        rec.record(
            prov.PROVIDERS[self.provider].destination,
            sum(len(t.encode()) for t in clean),
            sum(n for _, n in scrubbed),
        )
        vectors = await self._adapter.embed(self.model, clean)
        if vectors and vectors[0]:
            self.dim = len(vectors[0])
            llm._dims[(self.provider, self.model)] = self.dim
        return vectors


class LLM:
    def __init__(
        self,
        settings: Callable[[], RuntimeSettings],
        base_url: str | None = None,
        timeout: float = 60.0,
        client_factory: Callable[[str, str | None, float], Any] | None = None,
        anthropic_factory: Callable[[str, str | None, float], Any] | None = None,
        gemini_factory: Callable[[str, str | None, float], Any] | None = None,
        tracer: Tracer | None = None,
    ):
        self._settings = settings
        self.tracer = tracer or Tracer()  # the base class does nothing
        self._base_url = base_url
        self._timeout = timeout
        self._factories: dict[str, Callable[[str, str | None, float], Any]] = {
            "openai": client_factory or _default_factory,
        }
        if anthropic_factory is not None:
            self._factories["anthropic"] = anthropic_factory
        if gemini_factory is not None:
            self._factories["gemini"] = gemini_factory
        self._clients: dict[str, tuple[tuple[str, str, str | None], Any]] = {}
        self._embed_dim = 0
        self._dims: dict[tuple[str, str], int] = {}  # (provider, model) -> vector size
        self._models_cache: dict[tuple[str, str], tuple[float, list[str]]] = {}
        self.last_error: str | None = None

    @property
    def _factory(self) -> Callable[[str, str | None, float], Any]:
        return self._factories["openai"]

    @_factory.setter
    def _factory(self, value: Callable[[str, str | None, float], Any]) -> None:
        self._factories["openai"] = value  # tests swap the OpenAI client factory

    @property
    def _client(self) -> Any:
        """The OpenAI client built so far (None when none): kept for diagnostics and tests."""
        cached = self._clients.get("openai")
        return cached[1] if cached else None

    # ---- mode and routing ----

    @property
    def mode(self) -> Literal["off", "openai", "local"]:
        return self._settings().resolved_llm_mode()

    @property
    def base_url(self) -> str | None:
        return self._settings().llm_base_url or (self._base_url or None)

    def routes(self, role: Role) -> list[tuple[ProviderId, str]]:
        """Provider + model candidates for a role, best first (see providers.routes). `local`
        mode has exactly one: the OpenAI-compatible server at the base URL."""
        s = self._settings()
        if s.resolved_llm_mode() == "local":
            if not self.base_url:
                return []
            return [("openai", str(getattr(s, f"model_{role}")))]
        return prov.routes(s, role)

    @property
    def online(self) -> bool:
        """True when a model will actually be called."""
        return bool(self.routes("fast"))

    def provider_online(self, provider: ProviderId) -> bool:
        """Would this provider be called (hosted mode and a key, or the local server)?"""
        mode = self.mode
        if mode == "off":
            return False
        if mode == "local":
            return provider == "openai" and bool(self.base_url)
        return prov.has_key(self._settings(), provider)

    @property
    def providers_in_use(self) -> list[ProviderId]:
        """Providers that answer at least one role right now, in the order openai, anthropic,
        gemini (plus 'openai' for the local server)."""
        used = {r[0][0] for role in prov.ROLES if (r := self.routes(role))}
        return [p for p in prov.PROVIDER_ORDER if p in used]

    @property
    def provider(self) -> str:
        """`offline`, `local`, or the provider that answers the fast role (`openai`, ...)."""
        chain = self.routes("fast")
        if not chain:
            return "offline"
        return "local" if self.mode == "local" else chain[0][0]

    def model_for(self, role: Role) -> str:
        """The model that answers `role` (the first route), else the configured one."""
        chain = self.routes(role)
        if chain:
            return chain[0][1]
        return str(getattr(self._settings(), f"model_{role}"))

    # ---- clients ----

    def _provider_key(self, provider: ProviderId) -> str:
        s = self._settings()
        key = str(getattr(s, f"{provider}_api_key", "") or "")
        return key or (LOCAL_PLACEHOLDER_KEY if provider == "openai" else "")

    def _provider_base(self, provider: ProviderId) -> str | None:
        s = self._settings()
        if provider == "openai":
            return self.base_url
        return getattr(s, f"{provider}_base_url", None) or None

    def _client_for(self, provider: ProviderId) -> Any:
        """Built lazily, only for a provider that would be called; `off` builds nothing."""
        if not self.provider_online(provider):
            self._clients.pop(provider, None)
            return None
        key, base = self._provider_key(provider), self._provider_base(provider)
        ident = (self.mode, key, base)
        cached = self._clients.get(provider)
        if cached is None or cached[0] != ident:
            factory = self._factories.get(provider)
            if factory is None:
                if provider == "anthropic":
                    from autoops.llm.anthropic_provider import make_client as factory
                else:
                    from autoops.llm.gemini_provider import make_client as factory
            self._clients[provider] = (ident, factory(key, base, self._timeout))
        return self._clients[provider][1]

    def _raw_client(self) -> Any:
        """The OpenAI(-compatible) client, or None when OpenAI is not in play."""
        return self._client_for("openai")

    @property
    def client(self) -> Any:
        raw = self._raw_client()
        return None if raw is None else _GuardedClient(self, raw)

    def _adapter(self, provider: ProviderId) -> Any:
        raw = self._client_for(provider)
        if raw is None:
            return None
        if provider == "anthropic":
            from autoops.llm.anthropic_provider import AnthropicAdapter

            return AnthropicAdapter(raw)
        if provider == "gemini":
            from autoops.llm.gemini_provider import GeminiAdapter

            return GeminiAdapter(raw)
        return None

    # ---- embeddings ----

    def make_embedder(self) -> Embedder | None:
        """The embedder the settings call for, or None = use the local hashing embedder (no key,
        a provider without embeddings such as Anthropic, or rule-based mode)."""
        target, model, _ = prov.embed_target(self._settings())
        if target is None:
            return None
        if target == "openai":
            from autoops.llm.embeddings import OpenAIEmbedder

            client = self.client
            return None if client is None else OpenAIEmbedder(client, model)
        adapter = self._adapter(target)
        return None if adapter is None else HostedEmbedder(self, adapter, target, model)

    # ---- structured output ----

    async def structured[T: BaseModel](
        self, role: Role, system: str, user: str, schema: type[T]
    ) -> LLMResult[T] | None:
        chain = self.routes(role)
        if not chain:
            return None
        s = self._settings()
        rec = get_recorder()
        system, n1 = rec.scrub(system, s.llm_redact)  # once, before ANY provider sees it
        user, n2 = rec.scrub(user, s.llm_redact)
        pending_redactions = n1 + n2
        errors: list[tuple[str, str]] = []
        for provider, model in chain:
            destination = prov.PROVIDERS[provider].destination

            def sent(nbytes: int, destination: Any = destination) -> None:
                nonlocal pending_redactions
                rec.record(destination, nbytes, pending_redactions)
                pending_redactions = 0  # retries carry the same (already counted) redactions

            try:
                with self.tracer.generation(
                    f"llm.{role}",
                    model=label_model(provider, model),
                    input={"system": system, "user": user},
                ) as span:
                    reply = await self._call(provider, model, system, user, schema, sent)
                    if reply is not None:
                        span.update(output=reply.parsed, tokens=reply.tokens)
            except Exception as exc:  # noqa: BLE001
                errors.append((provider, friendly_error(exc, provider)))
                log.warning("LLM call (%s/%s) failed: %s", provider, model, errors[-1][1])
                continue
            if reply is None or reply.parsed is None:
                errors.append((provider, "model returned no parsable output"))
                continue
            self.last_error = None
            return LLMResult(
                reply.parsed, label_model(provider, reply.model or model), reply.tokens, provider
            )  # type: ignore[arg-type]
        # one provider: its message as is; several: say which one said what
        self.last_error = (
            errors[0][1] if len(errors) == 1 else "; ".join(f"{p}: {m}" for p, m in errors)
        )
        return None

    async def _call(
        self,
        provider: ProviderId,
        model: str,
        system: str,
        user: str,
        schema: type[Any],
        sent: Callable[[int], None],
    ) -> Reply | None:
        s = self._settings()
        if provider == "openai":
            client = self._raw_client()
            if client is None:
                return None
            if s.resolved_llm_api() == "chat":
                parsed, response = await self._chat(client, model, system, user, schema, sent)
            else:
                parsed, response = await self._responses(client, model, system, user, schema, sent)
            usage = getattr(response, "usage", None)
            tokens = getattr(usage, "total_tokens", None) if usage is not None else None
            return Reply(parsed, getattr(response, "model", None) or model, tokens)
        adapter = self._adapter(provider)
        if adapter is None:
            return None
        return await adapter.structured(
            model=model,
            system=system,
            user=user,
            schema=schema,
            temperature=s.temperature,
            sent=sent,
        )

    async def _responses[T: BaseModel](
        self,
        client: Any,
        model: str,
        system: str,
        user: str,
        schema: type[T],
        sent: Callable[[int], None],
    ) -> tuple[T | None, Any]:
        kwargs: dict[str, Any] = {
            "model": model,
            "instructions": system,
            "input": user,
            "text_format": schema,
            "temperature": self._settings().temperature,
        }
        size = len(system.encode()) + len(user.encode())
        sent(size)
        try:
            response = await client.responses.parse(**kwargs)
        except Exception as exc:  # some reasoning models reject `temperature`
            if "temperature" not in str(exc).lower():
                raise
            kwargs.pop("temperature")
            sent(size)
            response = await client.responses.parse(**kwargs)
        return getattr(response, "output_parsed", None), response

    async def _chat[T: BaseModel](
        self,
        client: Any,
        model: str,
        system: str,
        user: str,
        schema: type[T],
        sent: Callable[[int], None],
    ) -> tuple[T | None, Any]:
        """chat.completions with a JSON-schema response_format; falls back to plain JSON-in-text."""
        schema_json = json.dumps(schema.model_json_schema())
        hint = (
            f"{system}\n\nRespond with ONLY a JSON object that matches this JSON schema, "
            f"no prose, no code fences:\n{schema_json}"
        )

        def kwargs(structured: bool, temperature: bool) -> dict[str, Any]:
            kw: dict[str, Any] = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system if structured else hint},
                    {"role": "user", "content": user},
                ],
            }
            if structured:
                kw["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": schema.__name__,
                        "schema": schema.model_json_schema(),
                        "strict": False,
                    },
                }
            if temperature:
                kw["temperature"] = self._settings().temperature
            return kw

        async def call(structured: bool) -> Any:
            temperature = True
            while True:
                kw = kwargs(structured, temperature)
                sent(sum(len(m["content"].encode()) for m in kw["messages"]))
                try:
                    return await client.chat.completions.create(**kw)
                except Exception as exc:
                    if temperature and "temperature" in str(exc).lower():
                        temperature = False
                        continue
                    raise

        response = None
        try:
            response = await call(structured=True)
            parsed = parse_model_output(_content(response), schema)
            if parsed is not None:
                return parsed, response
        except Exception as exc:  # noqa: BLE001  # server may not support response_format
            log.info(
                "chat completion with response_format failed (%s); retrying as plain JSON", exc
            )
        response = await call(structured=False)
        return parse_model_output(_content(response), schema), response

    # ---- diagnostics ----

    def _target_for_test(
        self, provider: ProviderId | None, role: str | None
    ) -> tuple[ProviderId, str]:
        s = self._settings()
        r: Role = role if role in prov.ROLES else "fast"  # type: ignore[assignment]
        if provider is None:
            chain = self.routes(r)
            if chain:
                return chain[0]
            provider = getattr(s, f"provider_{r}", "openai")
        return provider, prov.model_for_route(s, r, provider)

    async def test(
        self, provider: ProviderId | None = None, role: str | None = None
    ) -> dict[str, Any]:
        """Check that a provider answers. No arguments = the provider behind the fast role (the
        original behaviour). With `provider`, that provider is tested with the model the role
        would use there; hosted providers are never called in `off` or `local` mode."""
        s = self._settings()
        target, model = self._target_for_test(provider, role)
        out: dict[str, Any] = {"provider": target, "model": model, "latency_ms": 0}
        label = prov.PROVIDERS[target].label
        if provider is None and s.llm_mode == "off":
            return {"ok": True, "model": "rule-based", "latency_ms": 0}
        mode = self.mode
        if provider is not None and mode == "off":
            return {
                **out,
                "ok": False,
                "error": (
                    "LLM mode is off: no model is called. Set the mode to auto or hosted to test."
                ),
            }
        if provider is not None and mode == "local" and target != "openai":
            return {
                **out,
                "ok": False,
                "error": f"LLM mode is local: {label} (hosted) is never called.",
            }
        if mode == "off" or (mode == "openai" and not prov.has_key(s, target)):
            return {
                **out,
                "ok": False,
                "error": f"no {label} API key configured" if provider else "no API key configured",
            }
        if target == "openai":
            client = self._raw_client()
            if client is None:
                return {**out, "ok": False, "error": "no base URL configured for the local server"}
            prompt = "Reply with OK."
            get_recorder().record("llm", len(prompt.encode()), 0)
            start = time.perf_counter()
            try:
                if s.resolved_llm_api() == "chat":
                    await client.chat.completions.create(
                        model=model, messages=[{"role": "user", "content": prompt}], max_tokens=16
                    )
                else:
                    await client.responses.create(model=model, input=prompt, max_output_tokens=16)
            except Exception as exc:  # noqa: BLE001
                return {
                    **out,
                    "ok": False,
                    "latency_ms": round((time.perf_counter() - start) * 1000),
                    "error": (
                        f"{exc.__class__.__name__}: {exc}"
                        if provider is None
                        else friendly_error(exc, target)
                    ),
                }
            return {**out, "ok": True, "latency_ms": round((time.perf_counter() - start) * 1000)}
        adapter = self._adapter(target)
        if adapter is None:
            return {**out, "ok": False, "error": f"no {label} API key configured"}
        rec = get_recorder()
        destination = prov.PROVIDERS[target].destination
        start = time.perf_counter()
        try:
            await adapter.ping(model, lambda n: rec.record(destination, n, 0))
        except Exception as exc:  # noqa: BLE001
            return {
                **out,
                "ok": False,
                "latency_ms": round((time.perf_counter() - start) * 1000),
                "error": friendly_error(exc, target),
            }
        return {**out, "ok": True, "latency_ms": round((time.perf_counter() - start) * 1000)}

    async def list_models(self, provider: ProviderId = "openai") -> list[str]:
        """Model ids the provider's key can use (empty when it cannot say). Cached briefly."""
        if not self.provider_online(provider):
            return []
        key = hashlib.sha256(self._provider_key(provider).encode()).hexdigest()[:12]
        cached = self._models_cache.get((provider, key))
        if cached and time.monotonic() - cached[0] < MODELS_CACHE_SECONDS:
            return cached[1]
        ids: list[str] = []
        try:
            if provider == "openai":
                client = self._raw_client()
                if client is None:
                    return []
                page = await client.models.list()
                ids = [m.id async for m in page] if hasattr(page, "__aiter__") else []
                if not ids and hasattr(page, "data"):
                    ids = [m.id for m in page.data]
            else:
                adapter = self._adapter(provider)
                ids = await adapter.list_models() if adapter else []
        except Exception as exc:  # noqa: BLE001  # many local servers have no /models
            log.warning("listing %s models failed: %s", provider, friendly_error(exc, provider))
            return []
        result = sorted({i for i in ids if isinstance(i, str)})
        self._models_cache[(provider, key)] = (time.monotonic(), result)
        return result


def _content(response: Any) -> str:
    try:
        content = response.choices[0].message.content
    except (AttributeError, IndexError, TypeError):
        return ""
    if isinstance(content, list):  # content parts
        return "".join(
            getattr(p, "text", None) or (p.get("text", "") if isinstance(p, dict) else "")
            for p in content
        )
    return content or ""
