from datetime import UTC, datetime, timedelta

from autoops.alerts import Severity, from_alertmanager, parse_severity


def am_payload(status="firing", alertname="RedisMemoryHigh", **labels):
    return {
        "version": "4",
        "status": status,
        "receiver": "autoops",
        "commonLabels": {"alertname": alertname},
        "alerts": [
            {
                "status": status,
                "labels": {"alertname": alertname, "severity": "critical", **labels},
                "annotations": {"summary": "redis memory above 90% of maxmemory"},
                "startsAt": (datetime.now(UTC) - timedelta(seconds=30)).isoformat(),
                "endsAt": "0001-01-01T00:00:00Z",
            }
        ],
    }


def test_parse_severity():
    assert parse_severity("CRIT") == Severity.CRITICAL
    assert parse_severity(None) == Severity.WARNING


def test_from_alertmanager_resolves_service(registry):
    [alert] = from_alertmanager(am_payload(project="demo-target", service="redis"), registry)
    assert (alert.project, alert.service) == ("demo-target", "redis")
    assert alert.severity == Severity.CRITICAL
    assert alert.title == "[demo-target/redis] redis memory above 90% of maxmemory"


async def test_health(client):
    r = await client.get("/health")
    assert r.status_code == 200


async def test_projects(client):
    r = await client.get("/projects")
    assert [p["project"] for p in r.json()] == ["demo-target"]
    assert (await client.get("/projects/nope")).status_code == 404


async def test_incident_lifecycle(harness):
    client = harness.client
    labels = {"project": "demo-target", "service": "redis"}

    r = await client.post("/webhooks/alertmanager", json=am_payload(**labels))
    assert r.status_code == 200
    first = r.json()["results"][0]
    assert first["action"] == "created"

    # repeat of the same alert groups into the same incident
    r = await client.post("/webhooks/alertmanager", json=am_payload(**labels))
    second = r.json()["results"][0]
    assert second == {"action": "grouped", "incident_id": first["incident_id"]}

    await harness.idle()
    incident = (await client.get(f"/incidents/{first['incident_id']}")).json()
    assert incident["alert_count"] == 2
    assert incident["status"] == "awaiting_approval"  # the agent graph proposed a fix
    assert incident["service"] == "redis"

    # resolved notification closes it
    r = await client.post("/webhooks/alertmanager", json=am_payload(status="resolved", **labels))
    assert r.json()["results"][0]["action"] == "resolved"
    incident = (await client.get(f"/incidents/{first['incident_id']}")).json()
    assert incident["status"] == "resolved"
    assert incident["resolved_at"] is not None

    # a new firing after resolution opens a fresh incident
    r = await client.post("/webhooks/alertmanager", json=am_payload(**labels))
    assert r.json()["results"][0]["action"] == "created"
    assert len((await client.get("/incidents")).json()) == 2
    await harness.idle()
    active = (await client.get("/incidents", params={"status": "awaiting_approval"})).json()
    assert len(active) == 1


async def test_resolved_without_incident_is_ignored(client):
    r = await client.post(
        "/webhooks/alertmanager",
        json=am_payload(status="resolved", project="demo-target", service="api"),
    )
    assert r.json()["results"][0] == {"action": "ignored", "incident_id": None}


async def test_generic_webhook_maps_container(client):
    r = await client.post(
        "/webhooks/generic",
        json={"name": "HealthCheckFailed", "container": "demo-target-api", "severity": "high"},
    )
    incident_id = r.json()["results"][0]["incident_id"]
    incident = (await client.get(f"/incidents/{incident_id}")).json()
    assert (incident["project"], incident["service"], incident["severity"]) == (
        "demo-target",
        "api",
        "critical",
    )


async def test_grafana_webhook(client):
    r = await client.post(
        "/webhooks/grafana", json=am_payload(project="demo-target", service="api")
    )
    incident_id = r.json()["results"][0]["incident_id"]
    assert (await client.get(f"/incidents/{incident_id}")).json()["source"] == "grafana"


async def test_source_resolve_keeps_incident_while_a_pr_awaits_approval(harness):
    from sqlalchemy import select

    from autoops.db import ActionStatus, RemediationAction

    client = harness.client
    labels = {"project": "demo-target", "service": "api"}
    r = await client.post("/webhooks/alertmanager", json=am_payload(alertname="X", **labels))
    iid = r.json()["results"][0]["incident_id"]
    await harness.idle()
    db = harness.services.db
    async with db.session() as s:
        for a in (await s.execute(select(RemediationAction))).scalars():
            a.status = ActionStatus.REJECTED
        s.add(
            RemediationAction(
                incident_id=iid,
                action="open_pull_request",
                target="api",
                risk="medium",
                approval="human",
                status=ActionStatus.AWAITING_APPROVAL,
            )
        )
        await s.commit()
    await client.post(
        "/webhooks/alertmanager", json=am_payload(status="resolved", alertname="X", **labels)
    )
    inc = (await client.get(f"/incidents/{iid}")).json()
    assert inc["status"] != "resolved"
