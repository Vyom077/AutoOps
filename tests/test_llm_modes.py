"""LLM modes (off / openai / local), redaction before sending, egress accounting, settings."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from pydantic import BaseModel

from autoops.egress import get_recorder
from autoops.llm.client import extract_json_candidates, parse_model_output
from autoops.tools.github import GitHubClient
from tests.fakes import FakeOpenAI
from tests.test_alerts_api import am_payload
from tests.test_graph import _llm_responder

SK = "sk-abcdefghijklmnopqrstuvwxyz0123456789"
PW = "hunter2-very-secret"
LOCAL = "http://llm.internal:8080/v1"


class Answer(BaseModel):
    summary: str
    score: int = 0


class FakeChat:
    """An OpenAI-compatible chat-completions server (the subset AutoOps uses)."""

    def __init__(self, replies: list[Any] | None = None, reject_response_format: bool = False):
        self.replies = list(replies or ['{"summary": "ok", "score": 3}'])
        self.reject_response_format = reject_response_format
        self.calls: list[dict[str, Any]] = []
        self.embed_calls: list[dict[str, Any]] = []
        self.fail_embeddings = False
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        self.embeddings = SimpleNamespace(create=self._embed)
        self.models = SimpleNamespace(list=self._models)

    async def _create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.reject_response_format and "response_format" in kwargs:
            raise RuntimeError("400: response_format json_schema is not supported")
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(
            model="local-model",
            usage=SimpleNamespace(total_tokens=7),
            choices=[SimpleNamespace(message=SimpleNamespace(content=reply))],
        )

    async def _embed(self, model: str, input: list[str]) -> Any:  # noqa: A002
        self.embed_calls.append({"model": model, "input": input})
        if self.fail_embeddings:
            raise RuntimeError("404 no /embeddings")
        return SimpleNamespace(
            data=[SimpleNamespace(index=i, embedding=[0.1] * 8) for i, _ in enumerate(input)]
        )

    async def _models(self) -> Any:
        raise RuntimeError("404 no /models")


def payload_text(call: dict[str, Any]) -> str:
    return json.dumps(call, default=str)


async def set_llm(h: Any, **llm: Any) -> dict[str, Any]:
    r = await h.client.patch("/settings", json={"llm": llm})
    assert r.status_code == 200, r.text
    return r.json()


# ---------------- settings ----------------


async def test_settings_round_trip_new_fields(client) -> None:
    llm = (await client.get("/settings")).json()["llm"]
    assert (llm["mode"], llm["api"], llm["redact"], llm["base_url"]) == (
        "auto",
        "responses",
        True,
        None,
    )
    s = (
        await client.put(
            "/settings",
            json={"llm": {"mode": "local", "base_url": LOCAL + "/", "redact": False}},
        )
    ).json()
    assert s["llm"]["mode"] == "local" and s["llm"]["base_url"] == LOCAL
    assert s["llm"]["api"] == "chat"  # default for local
    assert s["llm"]["redact"] is False
    # PATCH merges: siblings and unrelated secrets are kept
    s = (
        await client.patch("/settings", json={"llm": {"api_key": "sk-1", "model_fast": "m"}})
    ).json()
    assert s["llm"]["mode"] == "local" and s["llm"]["redact"] is False and s["llm"]["api_key_set"]
    assert "api_key" not in s["llm"] and "sk-1" not in json.dumps(s)
    # the dashboard echoes the resolved default back: that must not pin `responses`
    await client.put("/settings", json={"llm": {"api": "chat", "mode": "local"}})
    s = (await client.put("/settings", json={"llm": {"mode": "openai", "api": "responses"}})).json()
    assert s["llm"]["mode"] == "openai" and s["llm"]["api"] == "responses"
    s = (await client.put("/settings", json={"llm": {"mode": "local", "api": "chat"}})).json()
    assert s["llm"]["api"] == "chat"
    # explicit null / empty clears the base url
    s = (await client.patch("/settings", json={"llm": {"base_url": None}})).json()
    assert s["llm"]["base_url"] is None
    assert (await client.patch("/settings", json={"llm": {"mode": "bogus"}})).status_code == 422
    # persisted
    again = (await client.get("/settings")).json()["llm"]
    assert (again["mode"], again["redact"]) == ("local", False)


async def test_settings_survive_restart(harness) -> None:
    await set_llm(harness, mode="local", base_url=LOCAL, api="chat", redact=False)
    reloaded = await harness.services.settings_store.load()
    assert (reloaded.llm_mode, reloaded.llm_base_url, reloaded.llm_api, reloaded.llm_redact) == (
        "local",
        LOCAL,
        "chat",
        False,
    )


# ---------------- off mode ----------------


async def test_off_mode_never_builds_a_client_and_records_nothing(harness_factory) -> None:
    fake = FakeOpenAI(_llm_responder)
    built: list[Any] = []

    async for h in harness_factory(openai=fake):
        h.services.llm._factory = lambda *a: built.append(a) or fake
        await set_llm(h, mode="off")
        get_recorder().reset()  # startup (auto mode + key) may have indexed postmortems
        r = await h.client.post(
            "/webhooks/alertmanager", json=am_payload(project="demo-target", service="redis")
        )
        incident_id = r.json()["results"][0]["incident_id"]
        await h.idle()
        d = await h.detail(incident_id)
        assert d["rca"] and d["actions"]  # the rule-based path still diagnoses and plans
        assert built == [] and fake.calls == []
        assert h.services.llm.client is None and h.services.llm._client is None
        assert h.services.llm.provider == "offline"
        eg = (await h.client.get("/egress")).json()
        assert eg["llm_mode"] == "off"
        assert eg["last_calls"] == [] and eg["totals_24h"] == {
            "calls": 0,
            "bytes": 0,
            "redactions": 0,
        }
        llm_dest = next(d for d in eg["destinations"] if d["id"] == "llm")
        assert llm_dest["enabled"] is False
        assert [d["id"] for d in eg["destinations"]] == ["llm"]  # no github / slack configured
        # test-llm in off mode is free and instant
        assert (await h.client.post("/settings/test-llm")).json() == {
            "ok": True,
            "model": "rule-based",
            "latency_ms": 0,
        }
        assert (await h.client.get("/settings/models")).json() == []
        assert fake.calls == []


async def test_auto_mode_follows_the_key(harness) -> None:
    llm = harness.services.llm
    assert llm.mode == "off" and llm.provider == "offline"
    r = (await harness.client.post("/settings/test-llm")).json()
    assert r["ok"] is False and "API key" in r["error"]  # v1 behaviour
    await harness.client.put("/settings", json={"llm": {"api_key": "sk-x"}})
    assert llm.mode == "openai" and llm.provider == "openai"


# ---------------- openai mode: redaction + accounting ----------------


async def test_openai_payload_is_redacted_and_accounted(harness_factory) -> None:
    fake = FakeOpenAI(_llm_responder)
    async for h in harness_factory(openai=fake):
        labels = {
            "project": "demo-target",
            "service": "redis",
            "api_key": SK,
            "note": f"password={PW}",
        }
        r = await h.client.post("/webhooks/alertmanager", json=am_payload(**labels))
        incident_id = r.json()["results"][0]["incident_id"]
        await h.idle()
        assert fake.calls, "the LLM path must have been exercised"
        for call in fake.calls:
            text = payload_text(call)
            assert SK not in text and PW not in text
        assert any("[REDACTED:" in payload_text(c) for c in fake.calls)
        eg = (await h.client.get("/egress")).json()
        assert eg["llm_mode"] == "openai" and eg["redact"] is True
        assert eg["totals_24h"]["calls"] >= len(fake.calls)
        assert eg["totals_24h"]["redactions"] > 0 and eg["totals_24h"]["bytes"] > 0
        newest = eg["last_calls"][0]
        assert set(newest) == {"at", "destination", "bytes", "redactions"}
        assert newest["destination"] == "llm"
        assert SK not in json.dumps(eg) and PW not in json.dumps(eg)  # metadata only
        llm_dest = eg["destinations"][0]
        assert llm_dest["id"] == "llm" and llm_dest["host"] == "api.openai.com"
        assert llm_dest["enabled"] is True and llm_dest["data"]
        # the model's answer is used as is
        d = await h.detail(incident_id)
        assert d["rca"]["root_cause"] == "Redis is full."


async def test_ring_buffer_keeps_last_50(harness_factory) -> None:
    async for h in harness_factory(openai=FakeOpenAI(_llm_responder)):
        get_recorder().reset()
        for _ in range(60):
            get_recorder().record("llm", 10, 1)
        eg = (await h.client.get("/egress")).json()
        assert len(eg["last_calls"]) == 50
        assert eg["totals_24h"] == {"calls": 60, "bytes": 600, "redactions": 60}


async def test_redact_off_sends_as_is(harness_factory) -> None:
    fake = FakeOpenAI(lambda schema, _i: schema.model_validate({"summary": "s"}))
    async for h in harness_factory(openai=fake):
        await set_llm(h, redact=False)
        res = await h.services.llm.structured("fast", "sys", f"key {SK}", _Summary)
        assert res is not None
        assert SK in payload_text(fake.calls[-1])
        eg = (await h.client.get("/egress")).json()
        assert eg["redact"] is False and eg["totals_24h"]["redactions"] == 0
        assert "WITHOUT redaction" in " ".join(eg["destinations"][0]["data"])


class _Summary(BaseModel):
    summary: str


async def test_openai_base_url_host_in_egress(harness_factory) -> None:
    async for h in harness_factory(
        openai=FakeOpenAI(), openai_base_url="https://llm.proxy.corp/v1"
    ):
        eg = (await h.client.get("/egress")).json()
        assert eg["destinations"][0]["host"] == "llm.proxy.corp"


async def test_openai_embeddings_are_redacted_and_accounted(harness_factory) -> None:
    fake = FakeOpenAI()
    seen: list[list[str]] = []
    orig = fake.embeddings.create

    async def spy(model: str, input: list[str]) -> Any:  # noqa: A002
        seen.append(list(input))
        return await orig(model=model, input=input)

    fake.embeddings.create = spy
    async for h in harness_factory(openai=fake):
        get_recorder().reset()
        await h.services.llm.client.embeddings.create(
            model="text-embedding-3-small", input=[f"redis token={PW}", "plain text"]
        )
        assert PW not in json.dumps(seen)
        t = get_recorder().totals_24h()
        assert t.calls == 1 and t.redactions == 1


# ---------------- slack / github ----------------


async def test_slack_is_redacted_and_accounted(harness) -> None:
    h = harness
    await h.client.put(
        "/settings",
        json={
            "integrations": {
                "slack_webhook": "https://hooks.slack.com/services/T0/B0/xxxxxxxxxxxxxxxxxxxxxxxx"
            }
        },
    )
    ok = await h.services.notifier.notify(f"redis down, contact ops@example.com token={PW}")
    assert ok
    sent = [r for r in h.http.requests if "hooks.slack.com" in str(r.url)]
    body = sent[-1].content.decode()
    assert PW not in body and "ops@example.com" not in body and "[REDACTED:email]" in body
    eg = (await h.client.get("/egress")).json()
    assert [d["id"] for d in eg["destinations"]] == ["llm", "slack"]
    slack = eg["destinations"][1]
    assert slack["host"] == "hooks.slack.com" and "xxxxxxxx" not in json.dumps(slack)
    call = next(c for c in eg["last_calls"] if c["destination"] == "slack")
    assert call["redactions"] == 2 and call["bytes"] > 0


async def test_github_destination_and_content_calls_are_accounted(harness) -> None:
    h = harness
    await h.client.put("/settings", json={"integrations": {"github_token": "ghp_" + "a" * 36}})
    eg = (await h.client.get("/egress")).json()
    gh = next(d for d in eg["destinations"] if d["id"] == "github")
    assert gh["host"] == "api.github.com" and gh["enabled"] is True
    client = GitHubClient("t", client=h.http.client())
    await client._req("GET", "/repos/o/r")  # reads carry no content
    assert get_recorder().totals_24h().calls == 0
    await client._req("PUT", "/repos/o/r/contents/f", json={"content": "abc", "message": "m"})
    t = get_recorder().totals_24h()
    assert t.calls == 1 and t.bytes > 10
    assert get_recorder().last_calls()[0].destination == "github"


# ---------------- redact preview ----------------


async def test_redact_preview_endpoint(client) -> None:
    text = f"Authorization: Bearer abc123def456ghi789 mail bob@example.com ip 10.0.0.5 {SK}"
    r = (await client.post("/egress/redact-preview", json={"text": text})).json()
    assert r["redacted"].startswith("Authorization: Bearer [REDACTED:auth_header]")
    assert "bob@example.com" not in r["redacted"] and SK not in r["redacted"]
    assert "10.0.0.5" in r["redacted"]  # IPs are off by default
    assert {(f["kind"], f["count"]) for f in r["findings"]} == {
        ("auth_header", 1),
        ("email", 1),
        ("api_key", 1),
    }
    get_recorder().redact_ips = True
    r = (await client.post("/egress/redact-preview", json={"text": "peer 10.0.0.5"})).json()
    assert r == {
        "redacted": "peer [REDACTED:ip_address]",
        "findings": [{"kind": "ip_address", "count": 1}],
    }
    assert get_recorder().totals_24h().calls == 0  # previews never count as egress


# ---------------- local mode ----------------


async def _local(h: Any, fake: FakeChat, api: str = "chat") -> None:
    h.services.llm._factory = lambda *a: fake
    await set_llm(h, mode="local", base_url=LOCAL, api=api)


async def test_local_chat_uses_json_schema_response_format(harness) -> None:
    fake = FakeChat()
    await _local(harness, fake)
    llm = harness.services.llm
    assert llm.mode == "local" and llm.provider == "local" and llm.online
    res = await llm.structured("fast", "be brief", f"user {SK} says hi", Answer)
    assert res is not None and res.value == Answer(summary="ok", score=3)
    assert res.model == "local-model" and res.tokens == 7 and llm.last_error is None
    [call] = fake.calls
    rf = call["response_format"]
    assert rf["type"] == "json_schema" and rf["json_schema"]["name"] == "Answer"
    assert "summary" in rf["json_schema"]["schema"]["properties"]
    assert SK not in payload_text(call)  # redacted even for local servers
    assert [m["role"] for m in call["messages"]] == ["system", "user"]
    eg = (await harness.client.get("/egress")).json()
    assert eg["llm_mode"] == "local"
    d = eg["destinations"][0]
    assert d["host"] == "llm.internal:8080" and d["enabled"] and "Local" in d["name"]
    assert eg["totals_24h"]["calls"] == 1 and eg["totals_24h"]["redactions"] == 1


async def test_local_mode_key_is_optional(harness) -> None:
    seen: list[tuple[Any, ...]] = []
    fake = FakeChat()
    harness.services.llm._factory = lambda *a: seen.append(a) or fake
    await set_llm(harness, mode="local", base_url=LOCAL)
    await harness.services.llm.structured("fast", "s", "u", Answer)
    key, base, _timeout = seen[0]
    assert key and base == LOCAL  # a placeholder key, never empty


async def test_local_chat_parses_fenced_and_prose_json(harness) -> None:
    fake = FakeChat(['Sure! Here you go:\n```json\n{"summary": "fenced", "score": 1}\n```\nBye'])
    await _local(harness, fake)
    res = await harness.services.llm.structured("fast", "s", "u", Answer)
    assert res is not None and res.value.summary == "fenced"
    fake.replies = ['The answer is {"summary": "inline", "score": 2} as requested.']
    res = await harness.services.llm.structured("fast", "s", "u", Answer)
    assert res is not None and res.value.summary == "inline"


async def test_local_chat_falls_back_when_response_format_is_rejected(harness) -> None:
    fake = FakeChat(['{"summary": "plain"}'], reject_response_format=True)
    await _local(harness, fake)
    res = await harness.services.llm.structured("fast", "s", "u", Answer)
    assert res is not None and res.value.summary == "plain"
    assert len(fake.calls) == 2 and "response_format" in fake.calls[0]
    assert "response_format" not in fake.calls[1]
    assert "JSON schema" in fake.calls[1]["messages"][0]["content"]


async def test_local_chat_unparsable_output_falls_back_to_none(harness) -> None:
    fake = FakeChat(["I cannot help with that."])
    await _local(harness, fake)
    llm = harness.services.llm
    assert await llm.structured("fast", "s", "u", Answer) is None
    assert llm.last_error == "model returned no parsable output"


async def test_local_chat_server_error_keeps_fallback_behaviour(harness) -> None:
    fake = FakeChat([RuntimeError("connection refused")])
    await _local(harness, fake)
    llm = harness.services.llm
    assert await llm.structured("fast", "s", "u", Answer) is None
    assert "connection refused" in (llm.last_error or "")


async def test_local_chat_drops_temperature_when_rejected(harness) -> None:
    fake = FakeChat([RuntimeError("unsupported parameter: temperature"), '{"summary": "t"}'])
    await _local(harness, fake)
    res = await harness.services.llm.structured("fast", "s", "u", Answer)
    assert res is not None and "temperature" in fake.calls[0] and "temperature" not in fake.calls[1]


async def test_local_responses_api_keeps_v1_path(harness) -> None:
    fake = FakeOpenAI(lambda schema, _i: schema.model_validate({"summary": "v1"}))
    harness.services.llm._factory = lambda *a: fake
    await set_llm(harness, mode="local", base_url=LOCAL)
    s = await set_llm(harness, api="responses")
    assert s["llm"]["api"] == "responses"
    res = await harness.services.llm.structured("fast", "s", "u", _Summary)
    assert (
        res is not None and res.value.summary == "v1" and fake.calls[0]["text_format"] is _Summary
    )


async def test_local_test_llm_makes_one_tiny_call(harness) -> None:
    fake = FakeChat(["OK"])
    await _local(harness, fake)
    r = (await harness.client.post("/settings/test-llm")).json()
    assert r["ok"] is True and r["latency_ms"] >= 0 and r["model"] == "gpt-6-luna"
    [call] = fake.calls
    assert call["max_tokens"] == 16 and "response_format" not in call
    fake.replies = [RuntimeError("refused")]
    r = (await harness.client.post("/settings/test-llm")).json()
    assert r["ok"] is False and "refused" in r["error"]


async def test_local_without_base_url_is_offline(harness) -> None:
    await set_llm(harness, mode="local")
    llm = harness.services.llm
    assert not llm.online and llm.client is None
    assert await llm.structured("fast", "s", "u", Answer) is None
    r = (await harness.client.post("/settings/test-llm")).json()
    assert r["ok"] is False and "base URL" in r["error"]


async def test_local_models_listing_tolerates_missing_endpoint(harness) -> None:
    await _local(harness, FakeChat())
    assert (await harness.client.get("/settings/models")).json() == []


async def test_local_embeddings_try_server_then_fall_back_to_hash(harness) -> None:
    fake = FakeChat()
    await _local(harness, fake)
    client = harness.services.llm.client
    out = await client.embeddings.create(model="nomic-embed", input=["a", "b"])
    assert [d.index for d in out.data] == [0, 1] and len(out.data[0].embedding) == 8
    fake.fail_embeddings = True
    out = await client.embeddings.create(model="nomic-embed", input=["a"])
    assert len(out.data[0].embedding) == 8  # same dimension as the last good answer
    out = await client.embeddings.create(model="text-embedding-3-small", input=["a"])
    assert len(out.data[0].embedding) == 1536
    assert get_recorder().totals_24h().calls == 0  # in-network embeddings are not egress


async def test_incident_runs_through_a_local_chat_model(harness) -> None:
    def rca_json() -> str:
        return json.dumps(
            {
                "root_cause": "Redis hit maxmemory.",
                "category": "resource_exhaustion",
                "confidence": 0.9,
                "affected_services": ["redis"],
                "evidence": ["used_memory high"],
            }
        )

    fake = FakeChat([rca_json()])
    await _local(harness, fake)
    r = await harness.client.post(
        "/webhooks/alertmanager", json=am_payload(project="demo-target", service="redis")
    )
    incident_id = r.json()["results"][0]["incident_id"]
    await harness.idle()
    d = await harness.detail(incident_id)
    assert d["status"] in ("awaiting_approval", "escalated", "resolved")
    assert fake.calls  # the local server was used
    assert all(c["messages"][0]["role"] == "system" for c in fake.calls)


# ---------------- helpers ----------------


def test_extract_json_candidates() -> None:
    assert extract_json_candidates('{"a": 1}') == [{"a": 1}]
    assert {"a": 1} in extract_json_candidates('x ```json\n{"a": 1}\n``` y')
    assert {"b": {"c": 2}} in extract_json_candidates('noise {"b": {"c": 2}} tail')
    assert extract_json_candidates("no json here {oops") == []
    assert parse_model_output('{"summary": 5}', Answer) is None
    assert parse_model_output('junk {"x": 1} {"summary": "ok"}', Answer) == Answer(summary="ok")
