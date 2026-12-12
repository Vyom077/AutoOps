"""After AutoOps opens a fix PR the incident waits for a human. A merge alone must not resolve it
(merging is not deploying): the incident resolves only once the service has really recovered."""

from __future__ import annotations

from datetime import UTC, datetime

from autoops.watchers.pr_watcher import parse_pr_url
from tests.fakes import FakeOpenAI
from tests.test_codefix import github, responder, start

MERGED_AT = datetime(2099, 1, 1, 10, 0, tzinfo=UTC)  # what the fake GitHub reports


def deploy(h, when=datetime(2099, 1, 1, 11, 0, tzinfo=UTC)):
    """Simulate `docker compose up --build api` after the merge: a new container is created."""
    h.docker.containers["demo-target-api"].created_at = when


async def handed_off(h, pr):
    """Run a code bug through to 'fix PR opened, waiting for a human'."""
    github(h, pr=pr)
    incident_id, d = await start(h, pr=pr)
    [action] = d["actions"]
    await h.client.post(f"/incidents/{incident_id}/actions/{action['id']}/approve")
    await h.idle()
    d = await h.detail(incident_id)
    assert d["status"] == "escalated" and d["labels"]["pull_request"].endswith("/pull/7")
    return incident_id


def test_parse_pr_url():
    assert parse_pr_url("https://github.com/a/b/pull/7") == ("https://github.com/a/b", 7)
    assert parse_pr_url("https://github.com/a/b/pull/12#issuecomment-1") == (
        "https://github.com/a/b",
        12,
    )
    assert parse_pr_url("nope") is None


async def test_open_pr_changes_nothing(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(responder)):
        pr = {"state": "open", "merged": False}
        incident_id = await handed_off(h, pr)
        r = (await h.client.post(f"/incidents/{incident_id}/check-pr")).json()
        assert r["pr_state"] == "open" and r["resolved"] is False
        d = await h.detail(incident_id)
        assert d["status"] == "escalated" and d["labels"]["pr_state"] == "open"


async def test_merge_alone_never_resolves_even_when_the_alert_went_quiet(harness_factory):
    """Regression (seen live): the chaos traffic stopped, the alert cleared, and the incident
    'resolved' 4 s after the merge although nothing had been deployed."""
    async for h in harness_factory(openai=FakeOpenAI(responder)):
        pr = {"state": "open", "merged": False}
        incident_id = await handed_off(h, pr)
        pr.update(state="closed", merged=True)
        assert not h.prom.firing  # alert quiet, service healthy: still must not resolve
        r = (await h.client.post(f"/incidents/{incident_id}/check-pr")).json()
        assert r["pr_state"] == "merged" and r["resolved"] is False
        assert "not deployed yet" in r["detail"]
        d = await h.detail(incident_id)
        assert d["status"] == "escalated" and d["resolved_by"] is None
        assert not [s for s in d["steps"] if s["agent"] == "postmortem"]


async def test_merge_then_deploy_then_recovery_resolves(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(responder)):
        pr = {"state": "open", "merged": False}
        incident_id = await handed_off(h, pr)
        pr.update(state="closed", merged=True)

        # deployed (new container after the merge), but the alert is still firing: wait
        deploy(h)
        h.prom.firing.add("HighErrorRate")
        r = (await h.client.post(f"/incidents/{incident_id}/check-pr")).json()
        assert r["pr_state"] == "merged" and r["resolved"] is False
        assert "merged, waiting for the fix to be deployed" in r["detail"]
        d = await h.detail(incident_id)
        assert d["status"] == "escalated" and d["resolved_by"] is None
        merge_steps = [s for s in d["steps"] if "merged" in s["title"]]
        assert len(merge_steps) == 1 and "does not deploy" in merge_steps[0]["summary"]

        # polling again must not repeat the timeline step
        await h.client.post(f"/incidents/{incident_id}/check-pr")
        d = await h.detail(incident_id)
        assert len([s for s in d["steps"] if "merged" in s["title"]]) == 1

        # the alert clears -> resolved by AutoOps, with a postmortem
        h.prom.firing.clear()
        r = (await h.client.post(f"/incidents/{incident_id}/check-pr")).json()
        assert r["resolved"] is True and "verified" in r["detail"]
        d = await h.detail(incident_id)
        assert d["status"] == "resolved" and d["resolved_by"] == "autoops"
        assert d["postmortem_id"]
        audit = (await h.client.get("/audit", params={"incident_id": incident_id})).json()
        assert "pr_merged" in [a["action"] for a in audit]


async def test_a_different_image_also_counts_as_deployed(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(responder)):
        pr = {"state": "open", "merged": False}
        h.docker.containers["demo-target-api"].image_id = "sha256:before-the-fix"
        incident_id = await handed_off(h, pr)
        d = await h.detail(incident_id)
        assert d["labels"]["pr_image_id"] == "sha256:before-the-fix"  # remembered at hand-off
        pr.update(state="closed", merged=True)
        h.docker.containers["demo-target-api"].image_id = "sha256:rebuilt-with-the-fix"
        r = (await h.client.post(f"/incidents/{incident_id}/check-pr")).json()
        assert r["resolved"] is True


async def test_the_human_can_confirm_the_deploy(harness_factory):
    """No Docker proof available (or a deploy the watcher cannot see): 'I deployed it' counts,
    but the alert / health must still be fine."""
    async for h in harness_factory(openai=FakeOpenAI(responder)):
        pr = {"state": "open", "merged": False}
        incident_id = await handed_off(h, pr)
        pr.update(state="closed", merged=True)
        h.prom.firing.add("HighErrorRate")
        r = (
            await h.client.post(f"/incidents/{incident_id}/check-pr", json={"deployed": True})
        ).json()
        assert r["resolved"] is False and "waiting for the fix to be deployed" in r["detail"]
        h.prom.firing.clear()
        r = (
            await h.client.post(f"/incidents/{incident_id}/check-pr", json={"deployed": True})
        ).json()
        assert r["resolved"] is True


async def test_pr_closed_without_merging_stays_with_the_human(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(responder)):
        pr = {"state": "open", "merged": False}
        incident_id = await handed_off(h, pr)
        pr.update(state="closed", merged=False)
        r = (await h.client.post(f"/incidents/{incident_id}/check-pr")).json()
        assert r["pr_state"] == "closed" and "without merging" in r["detail"]
        d = await h.detail(incident_id)
        assert d["status"] == "escalated"
        assert any("closed without merging" in s["title"] for s in d["steps"])
        # the watcher stops polling a closed PR
        assert await h.services.pr_watcher.tick() == 0


async def test_watcher_tick_resolves_a_merged_and_recovered_incident(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(responder)):
        pr = {"state": "open", "merged": False}
        incident_id = await handed_off(h, pr)
        assert await h.services.pr_watcher.tick() == 1  # open: still watched
        pr.update(state="closed", merged=True)
        assert await h.services.pr_watcher.tick() == 1  # merged, not deployed: stays
        assert (await h.detail(incident_id))["status"] == "escalated"
        deploy(h)
        assert await h.services.pr_watcher.tick() == 1
        assert (await h.detail(incident_id))["status"] == "resolved"
        assert await h.services.pr_watcher.tick() == 0  # nothing left to watch


async def test_check_pr_edge_cases(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(responder)):
        assert (await h.client.post("/incidents/nope/check-pr")).status_code == 404
        # an incident without a fix PR
        from tests.test_graph import fire

        incident_id = await fire(h, "RedisMemoryHigh", "redis")
        await h.idle()
        r = (await h.client.post(f"/incidents/{incident_id}/check-pr")).json()
        assert r["pr_state"] == "unknown" and "no fix pull request" in r["detail"]
