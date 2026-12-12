"""End-to-end: alert webhook -> offline agent graph -> approval -> execution -> verification
-> resolved -> postmortem in the knowledge base."""

from __future__ import annotations

import json

from tests.test_alerts_api import am_payload


async def test_redis_oom_end_to_end_offline(harness):
    h = harness
    h.docker.logs_by_name["demo-target-api"] = [
        "2026-11-02T10:00:01Z ERROR redis.exceptions.ResponseError: OOM command not allowed "
        "when used memory > 'maxmemory'.",
        '2026-11-02T10:00:02Z INFO: 172.18.0.5 - "GET /products HTTP/1.1" 500',
    ] * 5
    h.prom.values["redis_memory_used_bytes"] = 0.97  # memory ratio before the fix
    h.prom.firing.add("RedisMemoryHigh")

    def on_exec(name, cmd):
        if "FLUSHALL" in json.dumps(cmd):
            h.prom.values["redis_memory_used_bytes"] = 0.1
            h.prom.firing.discard("RedisMemoryHigh")
        return 0, "OK\n"

    h.docker.exec_handler = on_exec

    r = await h.client.post(
        "/webhooks/alertmanager",
        json=am_payload(project="demo-target", service="redis"),
    )
    assert r.status_code == 200
    incident_id = r.json()["results"][0]["incident_id"]
    await h.idle()

    detail = await h.detail(incident_id)
    assert detail["status"] == "awaiting_approval"
    agents = [s["agent"] for s in detail["steps"]]
    for agent in ("triage", "logs", "metrics", "changes", "knowledge", "rca", "planner", "policy"):
        assert agent in agents, agents
    assert all(s["status"] in ("completed", "skipped") for s in detail["steps"]), detail["steps"]
    assert detail["rca"]["category"] == "resource_exhaustion"
    assert detail["rca"]["affected_services"] == ["redis"]
    assert detail["rca"]["evidence_refs"]
    assert detail["similar_postmortems"][0]["title"] == "Redis OOM took down the product cache"
    logs_step = next(s for s in detail["steps"] if s["agent"] == "logs")
    assert any(e["kind"] == "log" for e in logs_step["evidence"])
    metrics_step = next(s for s in detail["steps"] if s["agent"] == "metrics")
    assert any(e.get("data") for e in metrics_step["evidence"])

    action = detail["actions"][0]
    assert action["action"] == "flush_redis_keys"
    assert action["target"] == "redis"
    assert action["status"] == "awaiting_approval"
    assert action["approval"] == "human"
    assert "FLUSHALL" in action["dry_run"]
    assert not [
        c for c in h.docker.calls if c[0] == "exec" and ("FLUSHALL" in c[2] or "DEL" in c[2])
    ]

    r = await h.client.post(
        f"/incidents/{incident_id}/actions/{action['id']}/approve", json={"note": "go"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved"
    assert r.json()["decided_by"] == "user"
    await h.idle()

    detail = await h.detail(incident_id)
    assert detail["status"] == "resolved", [(s["agent"], s["summary"]) for s in detail["steps"]]
    assert detail["resolved_by"] == "autoops"
    # unused fallback actions are closed, nothing is left looking pending
    assert not [a for a in detail["actions"] if a["status"] in ("proposed", "awaiting_approval")]
    assert detail["mttr_seconds"] is not None
    executed = detail["actions"][0]
    assert executed["status"] == "succeeded"
    assert executed["executed_at"] is not None
    assert "verified" in executed["result"]
    assert any(c[0] == "exec" and "FLUSHALL" in c[2] for c in h.docker.calls)
    for agent in ("executor", "verifier", "postmortem"):
        assert agent in [s["agent"] for s in detail["steps"]]

    pm_id = detail["postmortem_id"]
    assert pm_id
    pm = (await h.client.get(f"/postmortems/{pm_id}")).json()
    assert pm["source"] == "generated"
    assert pm["incident_id"] == incident_id
    assert pm["category"] == "resource_exhaustion"
    assert "## Root cause" in pm["markdown"]

    # the learning loop: the new postmortem is searchable
    matches = (
        await h.client.post("/postmortems/search", json={"query": "RedisMemoryHigh redis"})
    ).json()
    assert pm_id in [m["postmortem_id"] for m in matches]

    audit = (await h.client.get("/audit", params={"incident_id": incident_id})).json()
    actions = {a["action"] for a in audit}
    assert {"incident_created", "approve", "execute:flush_redis_keys", "resolve"} <= actions

    stats = (await h.client.get("/stats")).json()
    assert stats["resolved_incidents"] == 1
    assert stats["autonomy_rate"] == 1.0
    assert stats["actions_executed"] == 1
    assert stats["by_category"] == {"resource_exhaustion": 1}
    assert stats["estimated_minutes_saved"] > 0
