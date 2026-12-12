"""Anthropic and Gemini next to OpenAI: routing per role, fallback, embeddings, redaction,
egress, settings shape, test-connection, friendly errors. All with fake provider clients; the
real endpoints were also called with a bogus key to check the error shapes."""

from __future__ import annotations

import httpx2
import pytest
from pydantic import BaseModel

from autoops.egress import EgressRecorder, get_recorder, set_recorder
from autoops.llm import providers as prov
from autoops.llm.client import LLM, _friendly_error, parse_model_output
from autoops.llm.providers import friendly_error
from autoops.settings_store import RuntimeSettings
from tests.fakes import FakeAnthropic, FakeGemini, FakeOpenAI

SECRET = "sk-proj-abcdefghijklmnopqrstuvwx"


class Answer(BaseModel):
    text: str


def responder(schema, prompt):
    return Answer(text=f"echo:{prompt[:20]}")


def settings(**kw) -> RuntimeSettings:
    base = {"llm_mode": "auto", "llm_redact": True}
    base.update(kw)
    return RuntimeSettings.model_validate(base)


def make_llm(s: RuntimeSettings, openai=None, anthropic=None, gemini=None) -> LLM:
    return LLM(
        lambda: s,
        client_factory=(lambda *_a: openai) if openai else None,
        anthropic_factory=(lambda *_a: anthropic) if anthropic else None,
        gemini_factory=(lambda *_a: gemini) if gemini else None,
    )


@pytest.fixture(autouse=True)
def fresh_recorder():
    old = get_recorder()
    set_recorder(EgressRecorder())
    yield
    set_recorder(old)


# ------------------------------------------------------------------ one provider each


async def test_anthropic_structured_round_trip_and_request_shape():
    fake = FakeAnthropic(responder)
    llm = make_llm(settings(anthropic_api_key="sk-ant-x"), anthropic=fake)
    assert llm.online and llm.provider == "anthropic" and llm.providers_in_use == ["anthropic"]
    res = await llm.structured("reasoning", "be brief", "hello world", Answer)
    assert res is not None and res.value.text.startswith("echo:hello")
    assert (res.provider, res.model, res.tokens) == (
        "anthropic",
        "anthropic/claude-sonnet-5-5",
        42,
    )
    [call] = fake.calls
    assert call["model"] == "claude-sonnet-5-5" and call["output_format"] is Answer
    assert call["system"] == "be brief" and call["messages"] == [
        {"role": "user", "content": "hello world"}
    ]
    for forbidden in ("temperature", "top_p", "top_k", "tool_choice"):  # Claude 5.x 400s on these
        assert forbidden not in call


async def test_gemini_structured_round_trip_and_request_shape():
    fake = FakeGemini(responder)
    llm = make_llm(settings(gemini_api_key="AIza-x"), gemini=fake)
    assert llm.provider == "gemini"
    res = await llm.structured("code", "sys", "fix this", Answer)
    assert res is not None and (res.provider, res.model) == (
        "gemini",
        "gemini/gemini-3.1-pro-preview",
    )
    assert res.tokens == 55
    [call] = fake.calls
    cfg = call["config"]
    assert call["model"] == "gemini-3.1-pro-preview" and call["contents"] == "fix this"
    assert cfg.system_instruction == "sys" and cfg.response_mime_type == "application/json"
    assert cfg.response_schema is Answer


async def test_gemini_text_fallback_when_the_sdk_does_not_parse():
    fake = FakeGemini(responder)

    async def text_only(model, contents, config=None):
        from types import SimpleNamespace

        return SimpleNamespace(parsed=None, text='```json\n{"text": "t"}\n```', usage_metadata=None)

    fake.aio.models.generate_content = text_only
    llm = make_llm(settings(gemini_api_key="k"), gemini=fake)
    res = await llm.structured("fast", "s", "u", Answer)
    assert res is not None and res.value.text == "t"


async def test_anthropic_refusal_is_a_failure_not_an_answer():
    fake = FakeAnthropic(responder, stop_reason="refusal")
    llm = make_llm(settings(anthropic_api_key="k"), anthropic=fake)
    assert await llm.structured("fast", "s", "u", Answer) is None
    assert "declined" in (llm.last_error or "")


# ------------------------------------------------------------------ per-role routing


async def test_each_role_uses_its_own_provider_and_model():
    oa, an, ge = FakeOpenAI(responder_openai), FakeAnthropic(responder), FakeGemini(responder)
    s = settings(
        openai_api_key="sk-o",
        anthropic_api_key="sk-ant-a",
        gemini_api_key="AIza-g",
        provider_fast="gemini",
        model_fast="gemini-3.5-flash-lite",
        provider_reasoning="anthropic",
        model_reasoning="claude-opus-5-5",
        provider_code="openai",
        model_code="gpt-6-sol",
    )
    llm = make_llm(s, oa, an, ge)
    assert llm.routes("fast") == [
        ("gemini", "gemini-3.5-flash-lite"),
        ("openai", "gpt-6-luna"),  # the others follow as fallbacks, with their own presets
        ("anthropic", "claude-haiku-5-5"),
    ]
    assert (await llm.structured("fast", "s", "u", Answer)).provider == "gemini"
    assert (
        await llm.structured("reasoning", "s", "u", Answer)
    ).model == "anthropic/claude-opus-5-5"
    assert (await llm.structured("code", "s", "u", Answer)).model == "gpt-6-sol"
    assert (len(ge.calls), len(an.calls), len(oa.calls)) == (1, 1, 1)
    assert llm.providers_in_use == ["openai", "anthropic", "gemini"]


def responder_openai(schema, prompt):
    return Answer(text="from-openai")


async def test_role_without_a_key_falls_back_to_a_provider_that_has_one():
    an = FakeAnthropic(responder)
    s = settings(anthropic_api_key="k", provider_code="openai", model_code="gpt-6-sol")
    llm = make_llm(s, anthropic=an)
    # the role points at OpenAI (no key) -> Claude answers with ITS code preset, not a gpt id
    assert llm.routes("code") == [("anthropic", "claude-opus-5-5")]
    res = await llm.structured("code", "s", "u", Answer)
    assert res is not None and res.model == "anthropic/claude-opus-5-5"
    assert an.calls[0]["model"] == "claude-opus-5-5"


async def test_a_gpt_model_id_is_never_sent_to_another_provider():
    s = settings(anthropic_api_key="k", provider_fast="anthropic", model_fast="gpt-6-luna")
    assert make_llm(s).routes("fast") == [("anthropic", "claude-haiku-5-5")]


async def test_failing_provider_falls_through_to_the_next_and_errors_are_plain():
    bad = FakeAnthropic(responder, error=_auth_error())
    good = FakeGemini(responder)
    s = settings(anthropic_api_key="sk-ant-secret", gemini_api_key="k", provider_fast="anthropic")
    llm = make_llm(s, anthropic=bad, gemini=good)
    res = await llm.structured("fast", "s", "u", Answer)
    assert res is not None and res.provider == "gemini"
    only_bad = make_llm(settings(anthropic_api_key="sk-ant-secret"), anthropic=bad)
    assert await only_bad.structured("fast", "s", "u", Answer) is None
    assert only_bad.last_error.startswith("401") and "sk-ant" not in only_bad.last_error
    assert "Anthropic" in only_bad.last_error


async def test_off_and_local_never_call_a_hosted_provider():
    an, ge = FakeAnthropic(responder), FakeGemini(responder)
    for mode, extra in (("off", {}), ("local", {"llm_base_url": ""})):
        s = settings(llm_mode=mode, anthropic_api_key="k", gemini_api_key="k", **extra)
        llm = make_llm(s, anthropic=an, gemini=ge)
        assert llm.routes("fast") == [] and not llm.online
        assert await llm.structured("fast", "s", "u", Answer) is None
        assert (await llm.test(provider="anthropic"))["ok"] is False
        assert await llm.list_models("gemini") == []
    assert an.calls == [] and ge.calls == []
    # local mode with a server: OpenAI-compatible only, hosted providers still untouched
    local = FakeOpenAI(responder_openai)
    s = settings(llm_mode="local", llm_base_url="http://ollama:11434/v1", anthropic_api_key="k")
    llm = make_llm(s, openai=local, anthropic=an)
    assert [r[0] for r in llm.routes("fast")] == ["openai"] and llm.provider == "local"
    assert (await llm.test(provider="anthropic"))["error"].startswith("LLM mode is local")


def test_hosted_is_an_alias_for_the_openai_mode_and_auto_sees_any_key():
    assert settings(llm_mode="hosted").llm_mode == "openai"
    assert settings(gemini_api_key="k").resolved_llm_mode() == "openai"
    assert settings().resolved_llm_mode() == "off"


# ------------------------------------------------------------------ redaction + egress


async def test_secrets_are_redacted_before_every_provider_and_accounted_per_destination():
    oa, an, ge = FakeOpenAI(responder_openai), FakeAnthropic(responder), FakeGemini(responder)
    s = settings(openai_api_key="sk-o", anthropic_api_key="sk-ant-a", gemini_api_key="AIza-g")
    llm = make_llm(s, oa, an, ge)
    text = f"OPENAI_API_KEY={SECRET} password=hunter2 mail ops@example.com"
    for provider in ("openai", "anthropic", "gemini"):
        object.__setattr__(s, "provider_fast", provider)
        assert await llm.structured("fast", f"system {SECRET}", text, Answer) is not None
    sent = [
        str(oa.calls[0]),
        str(an.calls[0]["system"]) + str(an.calls[0]["messages"]),
        str(ge.calls[0]["contents"]) + str(ge.calls[0]["config"].system_instruction),
    ]
    for payload in sent:
        assert (
            SECRET not in payload and "hunter2" not in payload and "ops@example.com" not in payload
        )
    rec = get_recorder()
    destinations = {c.destination for c in rec.last_calls()}
    assert destinations == {"llm", "anthropic", "gemini"}
    assert rec.totals_24h().redactions >= 3


async def test_redaction_can_be_switched_off_for_every_provider():
    an = FakeAnthropic(responder)
    llm = make_llm(settings(anthropic_api_key="k", llm_redact=False), anthropic=an)
    await llm.structured("fast", "s", f"key {SECRET}", Answer)
    assert SECRET in an.calls[0]["messages"][0]["content"]


# ------------------------------------------------------------------ embeddings


def test_embeddings_target_follows_the_settings_and_falls_back_to_hashing():
    # Anthropic has no embeddings API: hashing, and the note says why
    s = settings(anthropic_api_key="k", embed_provider="anthropic")
    target, _, note = prov.embed_target(s)
    assert target is None and "no embeddings API" in note
    # configured provider has no key: another one with embeddings and a key is used
    s = settings(gemini_api_key="k", embed_provider="openai", embed_model="text-embedding-3-small")
    assert prov.embed_target(s)[:2] == ("gemini", "gemini-embedding-2")
    s = settings(
        openai_api_key="k",
        gemini_api_key="k",
        embed_provider="gemini",
        embed_model="gemini-embedding-001",
    )
    assert prov.embed_target(s)[:2] == ("gemini", "gemini-embedding-001")
    # a gpt embedding id is never sent to Gemini
    s = settings(gemini_api_key="k", embed_provider="gemini", embed_model="text-embedding-3-small")
    assert prov.embed_target(s)[:2] == ("gemini", "gemini-embedding-2")
    assert prov.embed_target(settings())[0] is None


async def test_gemini_embedder_redacts_accounts_and_learns_its_size():
    ge = FakeGemini(responder, dim=24)
    llm = make_llm(settings(gemini_api_key="k", embed_provider="gemini"), gemini=ge)
    emb = llm.make_embedder()
    assert emb is not None and emb.provider == "gemini" and emb.name == "gemini-embedding-2"
    vectors = await emb.embed([f"postmortem {SECRET}", "b"])
    assert len(vectors) == 2 and len(vectors[0]) == 24 and emb.dim == 24
    assert SECRET not in str(ge.calls[0]["contents"])
    assert llm.make_embedder().dim == 24  # remembered across embedder instances
    assert {c.destination for c in get_recorder().last_calls()} == {"gemini"}


def test_no_embedder_for_anthropic_only_keys():
    llm = make_llm(settings(anthropic_api_key="k", embed_provider="anthropic"))
    assert llm.make_embedder() is None


async def test_knowledge_base_uses_gemini_and_survives_a_dimension_change(harness):
    h = harness
    ge = FakeGemini(responder, dim=16)
    h.services.llm._factories["gemini"] = lambda *a: ge
    r = await h.client.put(
        "/settings",
        json={
            "llm": {
                "providers": {"gemini": {"api_key": "AIza-test"}},
                "embed": {"provider": "gemini"},
            }
        },
    )
    assert r.status_code == 200, r.text
    kb = h.services.knowledge
    emb = kb.embedder
    assert emb.provider == "gemini"
    name = kb.collection_for(emb)
    assert name == "postmortems__gemini-gemini-embedding-2"
    assert (await kb.qdrant.count(name)).count == 2  # re-indexed from the database
    first = await kb.search("redis maxmemory OOM")
    assert first and first[0].title == "Redis OOM took down the product cache"
    # the same model name now produces another vector size: a sized collection, no crash
    ge.dim = 32
    h.services.llm._dims.clear()
    kb._ready_collection = None
    await kb.sync_index()
    sized = [c.name for c in (await kb.qdrant.get_collections()).collections]
    assert "postmortems__gemini-gemini-embedding-2-d32" in sized
    assert "postmortems__gemini-gemini-embedding-2" in sized  # the old index is left alone
    assert (await kb.search("redis maxmemory OOM"))[0].title.startswith("Redis OOM")
    # the database stays the source of truth
    assert len((await h.client.get("/postmortems")).json()) == 2


async def test_knowledge_base_with_anthropic_only_uses_local_hashing(harness):
    h = harness
    h.services.llm._factories["anthropic"] = lambda *a: FakeAnthropic(responder)
    await h.client.put(
        "/settings", json={"llm": {"providers": {"anthropic": {"api_key": "sk-ant-x"}}}}
    )
    kb = h.services.knowledge
    assert kb.collection_for(kb.embedder) == "postmortems__hash512"
    assert (await kb.search("redis maxmemory OOM"))[0].title.startswith("Redis OOM")


# ------------------------------------------------------------------ settings API


async def test_settings_shape_keys_write_only_trimmed_with_sources(harness_factory):
    async for h in harness_factory(anthropic_api_key="sk-ant-from-env"):
        s = (await h.client.get("/settings")).json()["llm"]
        assert s["providers"]["anthropic"]["api_key_set"] is True
        assert s["providers"]["anthropic"]["api_key_source"] == "env"
        assert s["providers"]["gemini"]["api_key_set"] is False
        assert s["providers"]["gemini"]["api_key_source"] == "none"
        assert s["providers"]["anthropic"]["embeddings"] is False
        assert s["providers"]["openai"]["host"] == "api.openai.com"
        r = await h.client.put(
            "/settings",
            json={"llm": {"providers": {"gemini": {"api_key": "  AIzaSecret123\n"}}}},
        )
        assert "AIzaSecret123" not in r.text and "sk-ant-from-env" not in r.text
        out = r.json()["llm"]["providers"]
        assert out["gemini"]["api_key_set"] and out["gemini"]["api_key_source"] == "dashboard"
        assert h.services.settings_store.current.gemini_api_key == "AIzaSecret123"
        # empty string clears the dashboard value (and the env one beneath it stays cleared)
        r = await h.client.put(
            "/settings", json={"llm": {"providers": {"gemini": {"api_key": ""}}}}
        )
        assert r.json()["llm"]["providers"]["gemini"]["api_key_set"] is False


async def test_roles_embed_and_presets_in_the_settings_payload(harness_factory):
    async for h in harness_factory(anthropic_api_key="sk-ant-x"):
        llm = (await h.client.get("/settings")).json()["llm"]
        # backward compatible fields are all still there
        assert llm["model_fast"] == "gpt-6-luna" and llm["api_key_set"] is False
        # roles default to OpenAI, which has no key: Claude answers, and the UI can say so
        code = llm["roles"]["code"]
        assert code["provider"] == "openai" and code["fallback"] is True
        assert (code["effective_provider"], code["effective_model"]) == (
            "anthropic",
            "claude-opus-5-5",
        )
        assert "No OpenAI key" in code["warning"] and code["help"]
        assert llm["embed"]["effective_provider"] is None and "hashing" in llm["embed"]["note"]
        # pick providers per role: a new provider without a model gets its preset
        r = await h.client.put(
            "/settings",
            json={
                "llm": {
                    "roles": {
                        "fast": {"provider": "gemini"},
                        "reasoning": {"provider": "anthropic", "model": "claude-opus-5-5"},
                    },
                    "embed": {"provider": "gemini"},
                }
            },
        )
        roles = r.json()["llm"]["roles"]
        assert (roles["fast"]["provider"], roles["fast"]["model"]) == (
            "gemini",
            "gemini-3.5-flash-lite",
        )
        assert (
            roles["reasoning"]["model"] == "claude-opus-5-5"
            and roles["reasoning"]["fallback"] is False
        )
        assert roles["fast"]["warning"].startswith("No Google Gemini key")
        assert r.json()["llm"]["embed"]["provider"] == "gemini"
        assert r.json()["llm"]["embed"]["model"] == "gemini-embedding-2"
        presets = (await h.client.get("/settings/llm-presets")).json()
        assert presets["providers"]["anthropic"]["defaults"]["reasoning"] == "claude-sonnet-5-5"
        assert presets["providers"]["gemini"]["embed_models"][0] == "gemini-embedding-2"
        assert set(presets["roles"]) == {"fast", "reasoning", "code"}


async def test_legacy_openai_fields_still_work_and_hosted_mode_is_accepted(harness):
    r = await harness.client.put(
        "/settings", json={"llm": {"api_key": "sk-legacy", "model_code": "gpt-x", "mode": "hosted"}}
    )
    llm = r.json()["llm"]
    assert llm["api_key_set"] and llm["providers"]["openai"]["api_key_set"]
    assert llm["model_code"] == "gpt-x" and llm["mode"] == "openai"


# ------------------------------------------------------------------ test connection


async def test_test_connection_per_provider_lists_models_and_is_plain(harness):
    h = harness
    h.services.llm._factories["anthropic"] = lambda *a: FakeAnthropic(responder)
    h.services.llm._factories["gemini"] = lambda *a: FakeGemini(responder)
    await h.client.put(
        "/settings",
        json={
            "llm": {
                "providers": {"anthropic": {"api_key": "sk-ant-x"}, "gemini": {"api_key": "AIza-x"}}
            }
        },
    )
    r = (await h.client.post("/settings/test-llm", json={"provider": "anthropic"})).json()
    assert r["ok"] is True and r["provider"] == "anthropic" and r["model"] == "claude-haiku-5-5"
    assert "claude-opus-5-5" in r["models"]
    r = (
        await h.client.post("/settings/test-llm", json={"provider": "gemini", "role": "code"})
    ).json()
    assert r["ok"] is True and r["model"] == "gemini-3.1-pro-preview"
    assert r["models"] == ["gemini-3.1-pro-preview", "gemini-3.8-flash"]  # prefix stripped
    r = (await h.client.post("/settings/test-llm", json={"provider": "openai"})).json()
    assert r["ok"] is False and r["error"] == "no OpenAI API key configured"
    models = (await h.client.get("/settings/models", params={"provider": "gemini"})).json()
    assert {"id": "gemini-3.8-flash"} in models


async def test_test_connection_failure_says_what_to_do_without_echoing_the_key(harness):
    h = harness
    h.services.llm._factories["anthropic"] = lambda *a: FakeAnthropic(error=_auth_error())
    await h.client.put(
        "/settings", json={"llm": {"providers": {"anthropic": {"api_key": "sk-ant-oops"}}}}
    )
    r = (await h.client.post("/settings/test-llm", json={"provider": "anthropic"})).json()
    assert r["ok"] is False and r["error"].startswith("401") and "Settings" in r["error"]
    assert "sk-ant" not in str(r)


async def test_models_are_cached_briefly(harness):
    h = harness
    fake = FakeAnthropic(responder)
    h.services.llm._factories["anthropic"] = lambda *a: fake
    await h.client.put("/settings", json={"llm": {"providers": {"anthropic": {"api_key": "k"}}}})
    n = 0
    real = fake._list

    def counting(**kw):
        nonlocal n
        n += 1
        return real(**kw)

    fake.models.list = counting
    await h.client.get("/settings/models", params={"provider": "anthropic"})
    await h.client.get("/settings/models", params={"provider": "anthropic"})
    assert n == 1


# ------------------------------------------------------------------ egress + readiness


async def test_egress_lists_each_hosted_provider(harness):
    h = harness
    await h.client.put(
        "/settings",
        json={
            "llm": {
                "providers": {
                    "anthropic": {"api_key": "sk-ant-x"},
                    "gemini": {"api_key": "AIza-x"},
                },
                "roles": {"fast": {"provider": "gemini"}},
                "embed": {"provider": "gemini"},
            }
        },
    )
    eg = (await h.client.get("/egress")).json()
    dests = {d["id"]: d for d in eg["destinations"]}
    assert dests["anthropic"]["host"] == "api.anthropic.com" and dests["anthropic"]["enabled"]
    assert dests["gemini"]["host"] == "generativelanguage.googleapis.com"
    assert any("embeddings" in line for line in dests["gemini"]["data"])
    assert not any("embeddings" in line for line in dests["anthropic"]["data"])
    assert "Answers: fast" in dests["gemini"]["purpose"]
    assert dests["llm"]["enabled"] is False  # no OpenAI key: nothing goes to OpenAI
    await h.client.put("/settings", json={"llm": {"mode": "off"}})
    eg = {d["id"]: d for d in (await h.client.get("/egress")).json()["destinations"]}
    assert eg["gemini"]["enabled"] is False and "not called" in eg["gemini"]["data"][0]


async def test_readiness_names_the_providers_in_use(harness):
    h = harness
    await h.client.put(
        "/settings", json={"llm": {"providers": {"anthropic": {"api_key": "sk-ant-x"}}}}
    )
    checks = (await h.client.get("/projects/demo-target/readiness")).json()["checks"]
    llm = next(c for c in checks if c["id"] == "llm")
    assert llm["status"] == "ok" and "Anthropic (Claude)" in llm["detail"]
    assert "reasoning: claude-sonnet-5-5" in llm["detail"]


async def test_agents_record_which_provider_answered(harness_factory):
    from tests.test_graph import fire

    async for h in harness_factory():
        an = FakeAnthropic(lambda schema, _prompt: _any(schema))
        h.services.llm._factories["anthropic"] = lambda *_a, fake=an: fake
        await h.client.put(
            "/settings", json={"llm": {"providers": {"anthropic": {"api_key": "sk-ant-x"}}}}
        )
        incident_id = await fire(h, "RedisMemoryHigh", "redis")
        await h.idle()
        d = await h.detail(incident_id)
        models = {s["model"] for s in d["steps"] if s.get("model")}
        assert models and all(m.startswith("anthropic/claude-") for m in models), models


def _any(schema):
    """A minimal valid instance of any schema AutoOps asks for."""
    from autoops.agents.analysis import PlanOut
    from autoops.agents.postmortem import PostmortemDraft
    from autoops.triage_agent.agent import AgentTurn, FinalRCA

    if schema is AgentTurn:
        rca = FinalRCA(
            root_cause="Redis is out of memory.",
            explanation="maxmemory reached",
            confidence=0.9,
            category="resource_exhaustion",
            affected_services=["redis"],
        )
        return AgentTurn(tool_request=None, rca=rca)
    if schema is PlanOut:
        return PlanOut.model_validate({"actions": []})
    if schema is PostmortemDraft:
        return PostmortemDraft(title="t", symptoms="s", root_cause="r", resolution="f", tags=["x"])
    return schema.model_validate({"summary": "ok"})


# ------------------------------------------------------------------ friendly errors


def _auth_error():
    import anthropic

    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    resp = httpx2.Response(401, request=req, json={"error": {"type": "authentication_error"}})
    return anthropic.AuthenticationError(
        "Error code: 401 - invalid x-api-key sk-ant-api03-abcdef", response=resp, body=None
    )


def test_anthropic_errors_in_words():
    import anthropic

    msg = friendly_error(_auth_error(), "anthropic")
    assert msg.startswith("401") and "Anthropic" in msg and "sk-ant" not in msg
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    for status, cls, start in (
        (403, anthropic.PermissionDeniedError, "403"),
        (404, anthropic.NotFoundError, "404"),
        (429, anthropic.RateLimitError, "429"),
    ):
        resp = httpx2.Response(status, request=req, json={})
        assert friendly_error(cls("x", response=resp, body=None), "anthropic").startswith(start)


def test_gemini_errors_in_words_including_the_400_invalid_key_shape():
    from google.genai import errors

    # the real answer of generativelanguage.googleapis.com to a bogus key (HTTP 400)
    real = errors.ClientError(
        400,
        {
            "error": {
                "code": 400,
                "message": "API key not valid. Please pass a valid API key.",
                "status": "INVALID_ARGUMENT",
                "details": [{"reason": "API_KEY_INVALID"}],
            }
        },
    )
    msg = friendly_error(real, "gemini")
    assert msg.startswith("401") and "Google Gemini" in msg
    for code, status, start in (
        (403, "PERMISSION_DENIED", "403"),
        (404, "NOT_FOUND", "404"),
        (429, "RESOURCE_EXHAUSTED", "429"),
    ):
        exc = errors.ClientError(code, {"error": {"code": code, "message": "m", "status": status}})
        assert friendly_error(exc, "gemini").startswith(start)
    srv = errors.ServerError(
        503, {"error": {"code": 503, "message": "overloaded", "status": "UNAVAILABLE"}}
    )
    assert friendly_error(srv, "gemini").startswith("503")


def test_unknown_errors_are_shortened_and_scrubbed():
    msg = friendly_error(
        RuntimeError("boom Bearer sk-live-123456 AIzaSyABCDEFGHIJKLMNOP " + "x" * 400)
    )
    assert "sk-live" not in msg and "AIzaSy" not in msg and len(msg) <= 241
    assert _friendly_error(RuntimeError("upstream error")) == "RuntimeError: upstream error"


def test_labels_and_presets_are_consistent():
    assert prov.label_model("openai", "gpt-6-sol") == "gpt-6-sol"
    assert prov.label_model("gemini", "x") == "gemini/x"
    for pid in prov.PROVIDER_ORDER:
        assert all(prov.PRESETS[pid][r] for r in prov.ROLES)
    assert prov.PRESETS["anthropic"]["embed"] is None and not prov.PROVIDERS["anthropic"].embeddings
    assert parse_model_output('{"text": "a"}', Answer).text == "a"


async def test_every_failing_provider_is_named_in_last_error():
    s = settings(anthropic_api_key="sk-ant-a", gemini_api_key="AIza-g", provider_fast="anthropic")
    llm = make_llm(
        s,
        anthropic=FakeAnthropic(error=_auth_error()),
        gemini=FakeGemini(error=RuntimeError("quota gone")),
    )
    assert await llm.structured("fast", "s", "u", Answer) is None
    assert llm.last_error.startswith("anthropic: 401") and "gemini: RuntimeError: quota gone" in (
        llm.last_error
    )
