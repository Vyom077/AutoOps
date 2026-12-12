"""Langfuse tracing: off by default, never allowed to break or slow an incident.

``get_tracer(settings)`` returns a no-op :class:`Tracer` unless ``settings.tracing_enabled``; only
then is ``langfuse`` imported. Everything handed to the SDK (input, output, metadata, names,
comments, error text) first goes through :mod:`autoops.redact`. The SDK exports in background
threads; only :meth:`Tracer.flush` waits, and for a bounded time.

Exceptions raised inside a ``with`` body propagate unchanged. The SDK's context managers are
always exited cleanly, so OpenTelemetry never records the raw exception message or traceback.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, is_dataclass
from typing import Any

from autoops.redact import redact, redact_obj

log = logging.getLogger(__name__)

MAX_STRING = 20_000  # characters per string sent; keeps the export queue small
HTTP_TIMEOUT_SECONDS = 5
FLUSH_TIMEOUT_SECONDS = 5.0
UNSERIALISABLE = "[unserialisable]"

# set inside a trace; asyncio tasks inherit it, so parallel graph nodes stay in the same tree
_in_trace: ContextVar[bool] = ContextVar("autoops_in_trace", default=False)


def _jsonable(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, set | frozenset):
        return list(value)
    if isinstance(value, bytes | bytearray):
        return f"<{len(value)} bytes>"
    return str(value)


def _truncate(value: Any) -> Any:
    if isinstance(value, str):
        return value if len(value) <= MAX_STRING else value[:MAX_STRING] + "...[truncated]"
    if isinstance(value, dict):
        return {k: _truncate(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_truncate(v) for v in value]
    return value


def _clean(value: Any) -> Any:
    """A redacted, JSON-able copy of ``value``. On any failure a placeholder, never the raw data."""
    if value is None:
        return None
    try:
        plain = json.loads(json.dumps(value, default=_jsonable))
        return _truncate(redact_obj(plain).value)  # redact first: truncating could split a secret
    except Exception:  # noqa: BLE001
        return UNSERIALISABLE


def _text(value: Any, limit: int = 500) -> str:
    try:
        return redact(str(value)).text[:limit]
    except Exception:  # noqa: BLE001
        return UNSERIALISABLE


def _debug(what: str, exc: Exception) -> None:
    log.debug("tracing: %s failed (%s)", what, type(exc).__name__)


class Span:
    """One observation. Without an underlying SDK object every method does nothing."""

    def __init__(self, observation: Any = None):
        self._obs = observation

    @property
    def trace_id(self) -> str | None:
        try:
            return getattr(self._obs, "trace_id", None) or None
        except Exception:  # noqa: BLE001
            return None

    def update(
        self, *, output: Any = None, tokens: int | None = None, metadata: Any = None
    ) -> None:
        if self._obs is None:
            return
        try:
            kwargs: dict[str, Any] = {}
            if output is not None:
                kwargs["output"] = _clean(output)
            if tokens is not None:
                kwargs["usage_details"] = {"total": int(tokens)}
            if metadata is not None:
                kwargs["metadata"] = _clean(metadata)
            if kwargs:
                self._obs.update(**kwargs)
        except Exception as exc:  # noqa: BLE001
            _debug("update", exc)

    def _error(self, error: Exception) -> None:
        if self._obs is None:
            return
        try:
            message = _text(f"{type(error).__name__}: {error}")
            self._obs.update(level="ERROR", status_message=message)
        except Exception as exc:  # noqa: BLE001
            _debug("error update", exc)


class Tracer:
    """The no-op tracer, and the interface :class:`LangfuseTracer` fills in."""

    @contextmanager
    def trace(
        self,
        name: str,
        *,
        session_id: str | None = None,
        metadata: Any = None,
        seed: str | None = None,
        input: Any = None,  # noqa: A002
    ) -> Iterator[Span]:
        """A new trace, or just a child step when one is already open. Traces started with the
        same ``seed`` share one trace id (an incident paused for approval continues its tree)."""
        root = not _in_trace.get()
        token = _in_trace.set(True)
        try:
            with self._observe(
                name,
                "span",
                session_id=session_id,
                root=root,
                seed=seed if root else None,
                metadata=metadata,
                input=input,
            ) as s:
                yield s
        finally:
            _in_trace.reset(token)

    @contextmanager
    def span(self, name: str, *, input: Any = None) -> Iterator[Span]:  # noqa: A002
        with self._observe(name, "span", input=input) as s:
            yield s

    @contextmanager
    def generation(self, name: str, *, model: str, input: Any = None) -> Iterator[Span]:  # noqa: A002
        with self._observe(name, "generation", model=model, input=input) as s:
            yield s

    @contextmanager
    def _observe(self, name: str, kind: str, **kwargs: Any) -> Iterator[Span]:
        yield Span()

    def score(self, trace_id: str | None, name: str, value: float, comment: str = "") -> None:
        return None

    def flush(self) -> None:
        return None


class LangfuseTracer(Tracer):
    def __init__(self, client: Any, propagate: Any):
        self._client = client
        self._propagate = propagate  # langfuse.propagate_attributes

    @contextmanager
    def _observe(
        self,
        name: str,
        kind: str,
        *,
        session_id: str | None = None,
        root: bool = False,
        seed: str | None = None,
        model: str | None = None,
        input: Any = None,  # noqa: A002
        metadata: Any = None,
    ) -> Iterator[Span]:
        entered: list[Any] = []
        span = Span()
        try:
            label = _text(name, 200)
            if root:
                attributes: dict[str, Any] = {"trace_name": label}
                if session_id:
                    attributes["session_id"] = _text(session_id, 200)
                manager = self._propagate(**attributes)
                manager.__enter__()
                entered.append(manager)
            kwargs: dict[str, Any] = {"name": label, "as_type": kind}
            if model is not None:
                kwargs["model"] = _text(model, 200)
            if input is not None:
                kwargs["input"] = _clean(input)
            if metadata is not None:
                kwargs["metadata"] = _clean(metadata)
            if seed:
                kwargs["trace_context"] = {"trace_id": self._client.create_trace_id(seed=seed)}
            manager = self._client.start_as_current_observation(**kwargs)
            span = Span(manager.__enter__())
            entered.append(manager)
        except Exception as exc:  # noqa: BLE001
            _debug("start", exc)
        try:
            yield span
        except Exception as error:
            span._error(error)
            raise
        finally:
            for manager in reversed(entered):
                try:
                    manager.__exit__(None, None, None)
                except Exception as exc:  # noqa: BLE001
                    _debug("end", exc)

    def score(self, trace_id: str | None, name: str, value: float, comment: str = "") -> None:
        if not trace_id:
            return
        try:
            self._client.create_score(
                trace_id=trace_id,
                name=_text(name, 200),
                value=float(value),
                data_type="NUMERIC",
                comment=_text(comment, 2000) if comment else None,
            )
        except Exception as exc:  # noqa: BLE001
            _debug("score", exc)

    def flush(self) -> None:
        """Send what is queued, waiting at most ``FLUSH_TIMEOUT_SECONDS``."""

        def run() -> None:
            try:
                self._client.flush()
            except Exception as exc:  # noqa: BLE001
                _debug("flush", exc)

        try:
            worker = threading.Thread(target=run, name="langfuse-flush", daemon=True)
            worker.start()
            worker.join(FLUSH_TIMEOUT_SECONDS)
        except Exception as exc:  # noqa: BLE001
            _debug("flush", exc)


_NOOP = Tracer()
_tracers: dict[tuple[str, str, str], Tracer] = {}
_lock = threading.Lock()


def _build(public_key: str, secret_key: str, host: str) -> Tracer:
    try:
        from langfuse import Langfuse, propagate_attributes
        from opentelemetry.sdk.trace import TracerProvider

        client = Langfuse(
            public_key=public_key,
            secret_key=secret_key,
            base_url=host,
            timeout=HTTP_TIMEOUT_SECONDS,
            tracer_provider=TracerProvider(),  # private: leave the global OTel provider alone
        )
        return LangfuseTracer(client, propagate_attributes)
    except Exception as exc:  # noqa: BLE001
        log.warning("tracing disabled: Langfuse could not start (%s)", type(exc).__name__)
        return _NOOP


def get_tracer(settings: Any) -> Tracer:
    """The tracer for ``settings``; one per key pair and host, built on first use."""
    try:
        if not settings.tracing_enabled:
            return _NOOP
        key = (
            settings.langfuse_public_key.strip(),
            settings.langfuse_secret_key.strip(),
            settings.tracing_host,
        )
        with _lock:
            if key not in _tracers:
                _tracers[key] = _build(*key)
            return _tracers[key]
    except Exception as exc:  # noqa: BLE001
        _debug("setup", exc)
        return _NOOP
