"""One incident = one trace tree: every graph node is a step, model calls sit under their node."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

from autoops.observability import tracing
from tests.test_graph import fire

_parent: ContextVar[str] = ContextVar("parent", default="")


class Recorder(tracing.Tracer):
    def __init__(self):
        self.seen: list[tuple[str, str]] = []  # (parent, name)

    @contextmanager
    def _observe(self, name, kind, **kwargs):
        self.seen.append((_parent.get(), name))
        token = _parent.set(name)
        try:
            yield tracing.Span()
        finally:
            _parent.reset(token)


async def test_incident_run_is_one_tree(harness_factory, monkeypatch):
    recorder = Recorder()
    monkeypatch.setattr("autoops.graph.builder.get_tracer", lambda _: recorder)
    monkeypatch.setattr("autoops.graph.runner.get_tracer", lambda _: recorder)
    async for h in harness_factory():
        await fire(h, "RedisMemoryHigh", "redis")
        await h.idle()
    roots = [name for parent, name in recorder.seen if not parent]
    assert roots == ["incident: RedisMemoryHigh on redis"]
    children = {name for parent, name in recorder.seen if parent == roots[0]}
    assert {"triage", "logs", "metrics", "changes", "knowledge", "rca", "planner"} <= children
