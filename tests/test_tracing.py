"""Tracing: no-op when off, redacted when on, never breaks the caller. Fake Langfuse, no network."""

from __future__ import annotations

import sys
from contextlib import contextmanager
from types import ModuleType, SimpleNamespace

import pytest
from pydantic import BaseModel

from autoops.llm.client import LLM
from autoops.observability import tracing
from autoops.observability.tracing import Span, Tracer, get_tracer
from autoops.settings_store import RuntimeSettings

SECRET = "ghp_" + "a1B2" * 10
EMAIL = "jane.doe@example.com"


class FakeObservation:
    trace_id = "0" * 31 + "1"

    def __init__(self, kwargs):
        self.start = kwargs
        self.updates: list[dict] = []
        self.exit_args = None

    def update(self, **kwargs):
        self.updates.append(kwargs)


class FakeLangfuse:
    instances: list[FakeLangfuse] = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.observations: list[FakeObservation] = []
        self.scores: list[dict] = []
        self.propagated: list[dict] = []
        self.flushed = 0
        FakeLangfuse.instances.append(self)

    @contextmanager
    def start_as_current_observation(self, **kwargs):
        obs = FakeObservation(kwargs)
        self.observations.append(obs)
        try:
            yield obs
        except BaseException as exc:  # the tracer must never let the SDK see the exception
            obs.exit_args = exc
            raise

    def create_score(self, **kwargs):
        self.scores.append(kwargs)

    def flush(self):
        self.flushed += 1


class Boom:
    """Every SDK call fails."""

    def __getattr__(self, name):
        def fail(*args, **kwargs):
            raise RuntimeError("langfuse is down")

        return fail


def settings(**over):
    base = {
        "tracing_enabled": True,
        "langfuse_public_key": "pk-lf-test",
        "langfuse_secret_key": "sk-lf-test",
        "tracing_host": "http://localhost:3100",
    }
    return SimpleNamespace(**{**base, **over})


@pytest.fixture
def fake(monkeypatch):
    module = ModuleType("langfuse")
    module.Langfuse = FakeLangfuse

    @contextmanager
    def propagate_attributes(**kwargs):
        FakeLangfuse.instances[-1].propagated.append(kwargs)
        yield

    module.propagate_attributes = propagate_attributes
    monkeypatch.setitem(sys.modules, "langfuse", module)
    monkeypatch.setattr(tracing, "_tracers", {})
    FakeLangfuse.instances = []
    return FakeLangfuse


def test_disabled_is_a_noop_and_imports_nothing(monkeypatch):
    monkeypatch.setitem(sys.modules, "langfuse", None)  # importing it would raise
    tracer = get_tracer(settings(tracing_enabled=False))
    assert type(tracer) is Tracer
    with tracer.trace("t", session_id="s") as span:
        span.update(output="x", tokens=1)
        assert span.trace_id is None
    with tracer.span("s"), tracer.generation("g", model="m"):
        pass
    tracer.score(None, "n", 1.0)
    tracer.flush()


def test_one_client_per_configuration(fake):
    assert get_tracer(settings()) is get_tracer(settings())
    assert len(fake.instances) == 1
    assert fake.instances[0].kwargs["base_url"] == "http://localhost:3100"


def test_everything_sent_is_redacted(fake):
    class Out(BaseModel):
        note: str

    tracer = get_tracer(settings())
    with tracer.trace("incident", session_id="inc-1", metadata={"password": "hunter2"}) as root:
        with tracer.generation("llm", model="m", input=f"token {SECRET} by {EMAIL}") as gen:
            gen.update(output=Out(note=EMAIL), tokens=7, metadata={"who": {EMAIL}})
        assert root.trace_id == FakeObservation.trace_id
    tracer.score(root.trace_id, "eval", 1, comment=f"see {EMAIL}")
    tracer.flush()

    client = fake.instances[0]
    sent = repr(
        [(o.start, o.updates) for o in client.observations] + client.scores + client.propagated
    )
    assert SECRET not in sent and EMAIL not in sent and "hunter2" not in sent
    assert client.propagated == [{"trace_name": "incident", "session_id": "inc-1"}]
    gen_obs = client.observations[1]
    assert gen_obs.start["as_type"] == "generation" and gen_obs.start["model"] == "m"
    assert gen_obs.updates[0]["usage_details"] == {"total": 7}
    assert client.scores[0]["value"] == 1.0
    assert client.flushed == 1


def test_long_text_is_cut(fake):
    tracer = get_tracer(settings())
    with tracer.span("s", input="x" * (tracing.MAX_STRING + 100)):
        pass
    assert len(fake.instances[0].observations[0].start["input"]) < tracing.MAX_STRING + 50


def test_exception_propagates_unchanged_and_is_redacted(fake):
    tracer = get_tracer(settings())
    error = ValueError(f"bad login for {EMAIL}")
    with pytest.raises(ValueError) as caught, tracer.trace("t"):
        raise error
    assert caught.value is error
    obs = fake.instances[0].observations[0]
    assert obs.exit_args is None
    assert obs.updates[0]["level"] == "ERROR"
    assert EMAIL not in obs.updates[0]["status_message"]


def test_sdk_failures_never_reach_the_caller():
    tracer = tracing.LangfuseTracer(Boom(), Boom().propagate)
    with tracer.trace("t", session_id="s") as span:
        span.update(output="x")
        assert span.trace_id is None
    with pytest.raises(KeyError), tracer.span("s"):
        raise KeyError("mine")
    Span(Boom()).update(output="x")
    tracer.score("abc", "n", 1.0)
    tracer.flush()


def test_client_that_cannot_start_gives_a_noop(fake, monkeypatch):
    monkeypatch.setattr(sys.modules["langfuse"], "Langfuse", Boom().Langfuse)
    assert type(get_tracer(settings())) is Tracer


def test_flush_does_not_wait_forever(monkeypatch):
    import threading

    release = threading.Event()
    monkeypatch.setattr(tracing, "FLUSH_TIMEOUT_SECONDS", 0.05)
    tracing.LangfuseTracer(SimpleNamespace(flush=release.wait), None).flush()
    release.set()


class Answer(BaseModel):
    text: str


def llm_with(reply, tracer):
    async def parse(**kwargs):
        if isinstance(reply, Exception):
            raise reply
        return reply

    raw = SimpleNamespace(responses=SimpleNamespace(parse=parse))
    current = RuntimeSettings(openai_api_key="test-key", llm_mode="openai", llm_redact=False)
    return LLM(lambda: current, client_factory=lambda *a: raw, tracer=tracer)


async def test_llm_call_is_recorded_as_a_generation(fake):
    reply = SimpleNamespace(
        output_parsed=Answer(text="ok"),
        model="gpt-test",
        usage=SimpleNamespace(total_tokens=42),
    )
    llm = llm_with(reply, get_tracer(settings()))
    result = await llm.structured("fast", "system", f"mail {EMAIL}", Answer)
    assert result is not None and result.value.text == "ok"
    obs = fake.instances[0].observations[0]
    assert obs.start["name"] == "llm.fast" and obs.start["as_type"] == "generation"
    assert EMAIL not in obs.start["input"]["user"]
    assert obs.updates == [{"output": {"text": "ok"}, "usage_details": {"total": 42}}]


async def test_llm_failure_behaves_the_same_with_tracing(fake):
    plain = llm_with(RuntimeError("nope"), None)
    traced = llm_with(RuntimeError("nope"), get_tracer(settings()))
    assert await plain.structured("fast", "s", "u", Answer) is None
    assert await traced.structured("fast", "s", "u", Answer) is None
    assert traced.last_error == plain.last_error
    assert fake.instances[0].observations[0].updates[0]["level"] == "ERROR"
