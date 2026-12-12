"""Agent graph behaviour: policy gate, approve/reject, verification, escalation, LLM path."""

from __future__ import annotations

from langgraph.checkpoint.memory import InMemorySaver

from autoops.agents.analysis import PlanOut
from autoops.agents.postmortem import PostmortemDraft
from autoops.graph.runner import IncidentRunner
from autoops.settings_store import SettingsIn
from autoops.triage_agent.agent import AgentTurn, FinalRCA
from tests.fakes import FakeOpenAI
from tests.test_alerts_api import am_payload


async def fire(h, alertname: str, service: str, status: str = "firing") -> str:
    r = await h.client.post(
        "/webhooks/alertmanager",
        json=am_payload(status=status, alertname=alertname, project="demo-target", service=service),
    )
    assert r.status_code == 200, r.text
    return r.json()["results"][0]["incident_id"]


async def test_autonomous_mode_auto_executes_low_risk(harness):
    h = harness
    await h.services.settings_store.update(SettingsIn(mode="autonomous"))
    h.docker.containers["demo-target-api"].state = "exited"
    h.docker.containers["demo-target-api"].exit_code = 1

    incident_id = await fire(h, "ServiceDown", "api")
    await h.idle()
    d = await h.detail(incident_id)
    assert d["status"] == "resolved", [(s["agent"], s["summary"]) for s in d["steps"]]
    assert d["resolved_by"] == "autoops"
    assert d["rca"]["category"] == "crash"
    first = d["actions"][0]
    # a stopped container is started, not restarted
    assert first["action"] == "start_container"
    assert first["decided_by"] == "autoops"
    assert first["status"] == "succeeded"
    assert ("start", "demo-target-api") in h.docker.calls
    # our own restart must not be picked up as a crash by the events watcher
    assert h.services.disruptions.is_expected("demo-target-api")


async def test_symptom_incident_links_to_sibling_fix(harness):
    """One root cause, several alerts. Once a sibling incident fixed redis, a second incident
    blaming redis must not run the fix again; it links to the sibling and only verifies."""
    h = harness
    await h.services.settings_store.update(SettingsIn(mode="autonomous"))
    h.docker.containers["demo-target-redis"].state = "exited"
    first = await fire(h, "RedisDown", "redis")
    await h.idle()
    d1 = await h.detail(first)
    assert d1["status"] == "resolved" and d1["actions"][0]["action"] == "start_container"
    calls_before = list(h.docker.calls)

    second = await fire(h, "RedisDown", "redis")  # re-fired: new incident, same root cause
    assert second != first
    await h.idle()
    d2 = await h.detail(second)
    lifecycle = [c for c in h.docker.calls[len(calls_before) :] if c[0] in ("start", "restart")]
    assert lifecycle == []  # nothing was started or restarted again
    assert d2["labels"]["linked_incident"] == first
    policy = [s for s in d2["steps"] if s["agent"] == "policy"]
    assert "Linked to incident" in policy[0]["summary"]
    assert d2["status"] == "resolved" and d2["resolved_by"] == "autoops"
    assert d2["actions"][0]["status"] == "rejected"
    assert "already ran for incident" in d2["actions"][0]["result"]


async def test_running_but_unhealthy_is_restarted(harness):
    h = harness
    await h.services.settings_store.update(SettingsIn(mode="autonomous"))
    h.docker.containers["demo-target-qdrant"].health = "unhealthy"
    incident_id = await fire(h, "ContainerUnhealthy", "qdrant")
    await h.idle()
    d = await h.detail(incident_id)
    assert d["actions"][0]["action"] == "restart_container"
    assert ("restart", "demo-target-qdrant") in h.docker.calls
    assert d["status"] == "resolved"


async def test_autonomous_but_kill_switch_off_pauses(harness):
    h = harness
    await h.services.settings_store.update(
        SettingsIn(mode="autonomous", auto_remediation_enabled=False)
    )
    incident_id = await fire(h, "ServiceDown", "api")
    await h.idle()
    d = await h.detail(incident_id)
    assert d["status"] == "awaiting_approval"
    policy = [s for s in d["steps"] if s["agent"] == "policy"][-1]
    assert "kill-switch" in policy["summary"]


async def test_rate_limit_pauses(harness):
    h = harness
    await h.services.settings_store.update(
        SettingsIn(mode="autonomous", max_auto_actions_per_hour=0)
    )
    incident_id = await fire(h, "ServiceDown", "api")
    await h.idle()
    d = await h.detail(incident_id)
    assert d["status"] == "awaiting_approval"
    assert "rate limit" in [s for s in d["steps"] if s["agent"] == "policy"][-1]["summary"]


async def test_project_mode_override(harness):
    h = harness
    profile = h.services.projects.get("demo-target").model_copy(
        update={"mode_override": "autonomous"}
    )
    await h.services.projects.replace("demo-target", profile)
    incident_id = await fire(h, "ServiceDown", "web")
    await h.idle()
    assert (await h.detail(incident_id))["status"] == "resolved"


async def test_reject_moves_to_next_action_then_escalates(harness):
    h = harness
    incident_id = await fire(h, "RedisMemoryHigh", "redis")
    await h.idle()
    d = await h.detail(incident_id)
    first, second = d["actions"][0], d["actions"][1]
    assert (first["action"], second["action"]) == ("flush_redis_keys", "restart_container")

    r = await h.client.post(f"/incidents/{incident_id}/actions/{first['id']}/reject", json={})
    assert r.json()["status"] == "rejected"
    await h.idle()
    d = await h.detail(incident_id)
    assert d["status"] == "awaiting_approval"
    assert d["actions"][1]["status"] == "awaiting_approval"

    # deciding twice is a conflict
    again = await h.client.post(f"/incidents/{incident_id}/actions/{first['id']}/approve")
    assert again.status_code == 409

    await h.client.post(
        f"/incidents/{incident_id}/actions/{second['id']}/reject", json={"note": "no"}
    )
    await h.idle()
    d = await h.detail(incident_id)
    assert d["status"] == "escalated"
    assert "no" in d["actions"][1]["result"]
    assert not [
        c for c in h.docker.calls if c[0] == "exec" and ("FLUSHALL" in c[2] or "DEL" in c[2])
    ]


async def test_verification_failure_tries_next_action_then_escalates(harness):
    h = harness
    await h.services.settings_store.update(SettingsIn(mode="autonomous"))
    # api health keeps failing even after restarts
    h.http.health["http://demo-target-api:8000/health"] = (503, '{"detail": "boom"}')
    incident_id = await fire(h, "ServiceDown", "api")
    await h.idle()
    d = await h.detail(incident_id)
    assert d["status"] == "escalated"
    assert all(a["status"] == "failed" for a in d["actions"]), d["actions"]
    assert "verification failed" in d["actions"][0]["result"]
    verifiers = [s for s in d["steps"] if s["agent"] == "verifier"]
    assert verifiers and all(s["status"] == "failed" for s in verifiers)


async def test_unknown_project_escalates(harness):
    h = harness
    r = await h.client.post(
        "/webhooks/generic", json={"name": "Mystery", "project": "nope", "service": "x"}
    )
    incident_id = r.json()["results"][0]["incident_id"]
    await h.idle()
    d = await h.detail(incident_id)
    assert d["status"] == "escalated"
    assert d["actions"] == []


async def test_approve_resumes_without_checkpoint(harness):
    """Simulates a restart with the in-memory checkpointer: approval rebuilds from the DB."""
    h = harness
    incident_id = await fire(h, "RedisMemoryHigh", "redis")
    await h.idle()
    h.services.runner.graph = IncidentRunner(h.services.ctx, InMemorySaver()).graph
    action = (await h.detail(incident_id))["actions"][0]
    r = await h.client.post(f"/incidents/{incident_id}/actions/{action['id']}/approve")
    assert r.status_code == 200
    await h.idle()
    d = await h.detail(incident_id)
    assert d["status"] == "resolved"
    assert d["actions"][0]["status"] == "succeeded"


async def test_source_resolve_while_awaiting_closes_pending_actions(harness):
    h = harness
    incident_id = await fire(h, "RedisMemoryHigh", "redis")
    await h.idle()
    await fire(h, "RedisMemoryHigh", "redis", status="resolved")
    d = await h.detail(incident_id)
    assert d["status"] == "resolved"
    assert d["resolved_by"] == "source"
    assert {a["status"] for a in d["actions"]} == {"rejected"}


async def test_disabled_project_alerts_are_ignored(harness):
    h = harness
    profile = h.services.projects.get("demo-target").model_copy(update={"enabled": False})
    await h.services.projects.replace("demo-target", profile)
    r = await h.client.post(
        "/webhooks/alertmanager", json=am_payload(project="demo-target", service="redis")
    )
    assert r.json()["results"][0] == {"action": "ignored", "incident_id": None}


def _llm_responder(schema, _input):
    if schema is AgentTurn:
        rca = FinalRCA(
            root_cause="Redis is full.",
            explanation="Redis is full.",
            confidence=0.9,
            category="resource_exhaustion",
            affected_services=["redis", "not-a-service"],
        )
        return AgentTurn(tool_request=None, rca=rca)
    if schema is PlanOut:
        return PlanOut.model_validate(
            {
                "actions": [
                    {
                        "action": "stop_container",
                        "target": "api",
                        "params_json": "{}",
                        "reason": "x",
                    },
                    {
                        "action": "flush_redis_keys",
                        "target": "redis",
                        "params_json": '{"pattern": "cache:*"}',
                        "reason": "free memory",
                    },
                ]
            }
        )
    if schema is PostmortemDraft:
        return PostmortemDraft(
            title="LLM postmortem", symptoms="s", root_cause="r", resolution="f", tags=["Redis"]
        )
    return schema.model_validate({"summary": "llm log summary"})


async def test_llm_path_uses_structured_outputs_and_allowlist(harness_factory):
    fake = FakeOpenAI(_llm_responder)
    async for h in harness_factory(openai=fake):
        incident_id = await fire(h, "RedisMemoryHigh", "redis")
        await h.idle()
        d = await h.detail(incident_id)
        assert d["rca"]["root_cause"] == "Redis is full."
        assert d["rca"]["affected_services"] == ["redis"]  # unknown service dropped
        rca_step = next(s for s in d["steps"] if s["agent"] == "rca")
        assert rca_step["model"] == "gpt-6-luna" and rca_step["tokens"] == 42
        # stop_container on api is not allowlisted -> dropped
        assert [(a["action"], a["params"]) for a in d["actions"]] == [
            ("flush_redis_keys", {"pattern": "cache:*"})
        ]
        assert "--scan --pattern" in d["actions"][0]["dry_run"]
        await h.client.post(f"/incidents/{incident_id}/actions/{d['actions'][0]['id']}/approve")
        await h.idle()
        d = await h.detail(incident_id)
        assert d["status"] == "resolved"
        pm = (await h.client.get(f"/postmortems/{d['postmortem_id']}")).json()
        assert pm["title"] == "LLM postmortem"
        assert pm["tags"] == ["redis"]
        assert (await h.client.get("/health")).json()["llm"] == "openai"


async def test_llm_failure_falls_back_to_heuristics(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(fail=True)):
        incident_id = await fire(h, "RedisMemoryHigh", "redis")
        await h.idle()
        d = await h.detail(incident_id)
        assert d["rca"]["category"] == "resource_exhaustion"
        assert d["actions"][0]["action"] == "flush_redis_keys"
        assert h.services.llm.last_error


async def test_failed_model_call_is_labelled_rule_based(harness_factory):
    def broken(schema, _input):
        raise RuntimeError("quota exceeded")

    async for h in harness_factory(openai=FakeOpenAI(broken)):
        incident_id = await fire(h, "RedisMemoryHigh", "redis")
        await h.idle()
        steps = (await h.detail(incident_id))["steps"]
        summary = next(s for s in steps if s["agent"] == "rca")["summary"]
        assert "Rule-based result" in summary
