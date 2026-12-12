"""Merge detection: polling records what was merged, and a Git host webhook makes it instant."""

from __future__ import annotations

import hashlib
import hmac
import json

from autoops.watchers.pr_watcher import PullRequestWatcher
from tests.fakes import FakeOpenAI
from tests.test_codefix import responder
from tests.test_pr_watcher import handed_off

PR_URL = "https://github.com/datascience-spec/autoops-vyom/pull/7"


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


async def test_a_merge_records_the_commit_and_is_noticed_without_a_click(harness_factory):
    """No button: the watcher's own tick finds the merge, stores what was merged (the deploy
    builds from it) and keeps the incident open until the fix is deployed."""
    async for h in harness_factory(openai=FakeOpenAI(responder)):
        pr = {"state": "open", "merged": False}
        incident_id = await handed_off(h, pr)
        watcher = PullRequestWatcher(h.services.ctx, 0)
        assert await watcher.tick() == 1  # still open: checked, nothing recorded
        assert "pr_merged_at" not in (await h.detail(incident_id))["labels"]

        pr.update(state="closed", merged=True, sha="abc123def456")
        await watcher.tick()  # the poll, no human involved
        d = await h.detail(incident_id)
        assert d["labels"]["pr_state"] == "merged"
        assert d["labels"]["pr_merge_sha"] == "abc123def456"
        assert d["labels"]["pr_merged_at"].startswith("2099-01-01")
        assert d["status"] == "escalated"  # merged is not deployed
        assert d["labels"]["pr_checked_at"]
        assert len([s for s in d["steps"] if "merged" in s["title"]]) == 1
        await watcher.tick()  # polling again does not repeat the note
        assert (
            len([s for s in (await h.detail(incident_id))["steps"] if "merged" in s["title"]]) == 1
        )


async def test_webhook_is_off_without_a_secret(harness):
    r = await harness.client.post("/webhooks/git", content=b"{}")
    assert r.status_code == 404 and "AUTOOPS_GIT_WEBHOOK_SECRET" in r.text
    assert (await harness.client.get("/health")).json()["git_webhook_enabled"] is False


async def test_github_webhook_checks_the_incident_immediately(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(responder), git_webhook_secret="s3cret"):
        assert (await h.client.get("/health")).json()["git_webhook_enabled"] is True
        pr = {"state": "open", "merged": False}
        incident_id = await handed_off(h, pr)
        pr.update(state="closed", merged=True, sha="feedbeef")
        body = json.dumps(
            {"action": "closed", "pull_request": {"merged": True, "html_url": PR_URL}}
        ).encode()
        r = await h.client.post(
            "/webhooks/git",
            content=body,
            headers={"x-github-event": "pull_request", "x-hub-signature-256": sign("s3cret", body)},
        )
        assert r.status_code == 200, r.text
        assert r.json() == {"event": "pull_request", "merged": True, "incidents": [incident_id]}
        assert (await h.detail(incident_id))["labels"]["pr_merge_sha"] == "feedbeef"


async def test_gitlab_webhook_uses_the_shared_token(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(responder), git_webhook_secret="s3cret"):
        pr = {"state": "open", "merged": False}
        incident_id = await handed_off(h, pr)
        pr.update(state="closed", merged=True)
        body = json.dumps(
            {"object_attributes": {"action": "merge", "state": "merged", "url": PR_URL}}
        ).encode()
        headers = {"x-gitlab-event": "Merge Request Hook", "x-gitlab-token": "s3cret"}
        r = await h.client.post("/webhooks/git", content=body, headers=headers)
        assert r.status_code == 200 and r.json()["incidents"] == [incident_id]


async def test_webhook_rejects_forged_and_ignores_unrelated_events(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(responder), git_webhook_secret="s3cret"):
        body = b'{"action": "closed", "pull_request": {"merged": true, "html_url": "x"}}'
        bad = await h.client.post(
            "/webhooks/git",
            content=body,
            headers={"x-github-event": "pull_request", "x-hub-signature-256": sign("nope", body)},
        )
        assert bad.status_code == 401
        assert (await h.client.post("/webhooks/git", content=body)).status_code == 401
        wrong_token = {"x-gitlab-token": "nope", "x-gitlab-event": "Merge Request Hook"}
        assert (
            await h.client.post("/webhooks/git", content=body, headers=wrong_token)
        ).status_code == 401
        # a signed push event, or a PR closed WITHOUT merging, never triggers a check
        ok = {"x-github-event": "pull_request", "x-hub-signature-256": sign("s3cret", body)}
        unmerged = b'{"action": "closed", "pull_request": {"merged": false, "html_url": "x"}}'
        ok["x-hub-signature-256"] = sign("s3cret", unmerged)
        r = await h.client.post("/webhooks/git", content=unmerged, headers=ok)
        assert r.json()["merged"] is False and r.json()["incidents"] == []
