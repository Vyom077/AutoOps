"""Code-bug flow end to end: stack trace -> read the file from GitHub -> model writes the fix ->
pull request. Every way it can fail must say WHY (the dashboard shows that reason)."""

from __future__ import annotations

import base64

import httpx

from autoops.agents.analysis import PlanOut
from autoops.agents.codefix import CodeFixOut
from autoops.agents.postmortem import PostmortemDraft
from autoops.triage_agent.agent import AgentTurn, FinalRCA, ToolRequest
from tests.fakes import FakeOpenAI
from tests.test_graph import fire

REPO_API = "https://api.github.com/repos/datascience-spec/autoops-vyom"
SOURCE = "def cart_summary(items):\n    return total / len(items)\n"
FIXED = "def cart_summary(items):\n    return total / len(items) if items else 0\n"
TRACE = [
    "Traceback (most recent call last):",
    '  File "/app/app.py", line 250, in cart_summary',
    "    return total / len(items)",
    "ZeroDivisionError: division by zero",
]


def responder(schema, prompt):
    if schema is AgentTurn:
        if "## Your tool results" not in str(prompt):  # read the stack trace first
            request = ToolRequest(name="get_logs", service="api", query=None, lines=None)
            return AgentTurn(tool_request=request, rca=None)
        rca = FinalRCA(
            root_cause="ZeroDivisionError on an empty cart.",
            explanation="GET /carts/3/summary divides by len(items).",
            confidence=0.94,
            category="code_bug",
            affected_services=["api"],
        )
        return AgentTurn(tool_request=None, rca=rca)
    if schema is PlanOut:
        return PlanOut.model_validate({"actions": []})
    if schema is CodeFixOut:
        return CodeFixOut(
            title="Fix ZeroDivisionError on empty carts",
            body="Root cause: empty cart. Fix: guard the division.",
            files=[{"path": "demo-target/api/app.py", "content": FIXED}],
        )
    if schema is PostmortemDraft:
        return PostmortemDraft(
            title="Empty cart bug", symptoms="s", root_cause="r", resolution="f", tags=["code"]
        )
    return schema.model_validate({"summary": "ok"})


def github(
    h,
    *,
    tree="ok",
    status=200,
    branch_files=("demo-target/api/app.py",),
    repo_visible=True,
    branch_exists=True,
    pr=None,
):
    """Route the GitHub API calls of the fake HTTP layer."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/repos/datascience-spec/autoops-vyom")
        if status >= 400:
            return httpx.Response(status, json={"message": "Bad credentials"})
        if path == "":
            if not repo_visible:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json={"default_branch": "trunk"})
        if path.startswith("/branches/"):
            return httpx.Response(200 if branch_exists else 404, json={})
        if request.method == "GET" and path.startswith("/pulls/"):
            state = pr or {"state": "open", "merged": False}
            return httpx.Response(
                200,
                json={
                    "state": state["state"],
                    "merged": state["merged"],
                    "merged_at": "2099-01-01T10:00:00Z" if state["merged"] else None,
                    "merged_by": {"login": "vyom"} if state["merged"] else None,
                    "title": "Fix ZeroDivisionError on empty carts",
                    "merge_commit_sha": state.get("sha"),
                    "base": {"ref": "main"},
                },
            )
        if path.startswith("/git/trees/"):
            if tree == "missing":
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(
                200, json={"tree": [{"path": p, "type": "blob"} for p in branch_files]}
            )
        if request.method == "GET" and path.startswith("/contents/"):
            content = base64.b64encode(SOURCE.encode()).decode()
            return httpx.Response(200, json={"content": content, "sha": "s1"})
        if path == "/git/ref/heads/main":
            return httpx.Response(200, json={"object": {"sha": "abc"}})
        if path.startswith("/git/ref/heads/"):
            return httpx.Response(404)
        if path.endswith("/pulls"):
            return httpx.Response(
                201,
                json={
                    "number": 7,
                    "html_url": "https://github.com/datascience-spec/autoops-vyom/pull/7",
                },
            )
        return httpx.Response(201, json={})

    h.http.routes[REPO_API] = handler


async def start(h, *, token=True, **gh):
    h.docker.logs_by_name["demo-target-api"] = TRACE * 3
    github(h, **gh)
    if token:
        r = await h.client.put("/settings", json={"integrations": {"github_token": "tok"}})
        assert r.status_code == 200
    incident_id = await fire(h, "HighErrorRate", "api")
    await h.idle()
    return incident_id, await h.detail(incident_id)


def planner_text(d) -> str:
    return next(s for s in d["steps"] if s["agent"] == "planner")["summary"]


def escalation_text(d) -> str:
    return next(s for s in d["steps"] if "Escalat" in s["title"])["summary"]


async def test_code_bug_opens_a_fix_pull_request(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(responder)):
        incident_id, d = await start(h)
        assert d["rca"]["category"] == "code_bug"
        [action] = d["actions"]
        assert action["action"] == "open_pull_request" and action["target"] == "api"
        assert action["params"]["files"][0]["path"] == "demo-target/api/app.py"
        assert action["params"]["files"][0]["content"] == FIXED
        assert action["params"]["branch"].startswith("autoops/fix-api-")
        # Approval mode: a human decides before anything is written to the repository
        assert action["status"] == "awaiting_approval"
        assert not [r for r in h.http.requests if r.url.path.endswith("/pulls")]

        await h.client.post(f"/incidents/{incident_id}/actions/{action['id']}/approve")
        await h.idle()
        d = await h.detail(incident_id)
        action = d["actions"][0]
        assert action["status"] == "succeeded", action
        assert "#7" in action["result"]
        # the bug is still live until a human merges: not "resolved", no fake recovery time
        assert d["status"] == "escalated" and d["resolved_by"] is None
        assert (
            d["labels"]["pull_request"] == "https://github.com/datascience-spec/autoops-vyom/pull/7"
        )
        handoff = next(s for s in d["steps"] if "Handed to a human" in s["title"])
        assert "pull/7" in handoff["summary"] and "does not mark" in handoff["summary"]
        assert not [s for s in d["steps"] if s["agent"] == "verifier"]
        pulls = [r for r in h.http.requests if r.url.path.endswith("/pulls")]
        assert len(pulls) == 1 and b"Fix ZeroDivisionError" in pulls[0].content
        assert any(r.method == "PUT" and "/contents/demo-target/api/app.py" in r.url.path
                   for r in h.http.requests)  # fmt: skip


async def test_no_github_token_says_so(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(responder)):
        _, d = await start(h, token=False)
        assert d["status"] == "escalated" and d["actions"] == []
        assert "No fix pull request" in planner_text(d)
        assert "no GitHub token is configured" in planner_text(d)
        assert "no GitHub token is configured" in escalation_text(d)
        assert "recreate the autoops container" in escalation_text(d)


async def test_token_cannot_see_private_repo_says_so(harness_factory):
    """GitHub answers 404 (not 403) for a private repo the token has no access to."""
    async for h in harness_factory(openai=FakeOpenAI(responder)):
        _, d = await start(h, tree="missing", repo_visible=False)
        text = escalation_text(d)
        assert "GitHub cannot see" in text and "resource owner" in text
        assert "Contents + Pull requests" in text and "approve it" in text


async def test_missing_branch_names_the_default_branch(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(responder)):
        _, d = await start(h, tree="missing", branch_exists=False)
        text = escalation_text(d)
        assert "branch `main` does not exist" in text
        assert "default branch is `trunk`" in text and "Projects → Repository" in text


async def test_empty_branch_says_so(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(responder)):
        _, d = await start(h, branch_files=())
        assert "branch `main`" in escalation_text(d) and "has no files" in escalation_text(d)


async def test_file_not_on_branch_says_so(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(responder)):
        _, d = await start(h, branch_files=("README.md", "docs/API.md"))
        assert "none of the files in the stack trace (/app/app.py) exist" in escalation_text(d)


async def test_github_refusal_says_so(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(responder)):
        _, d = await start(h, status=401)
        text = escalation_text(d)
        assert "GitHub refused the request" in text and "Contents + Pull requests" in text


async def test_model_failure_says_so(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(fail=True)):
        _, d = await start(h)
        text = escalation_text(d)
        assert "returned no usable fix" in text and "upstream error" in text
        assert "Settings" in text


async def test_no_stack_trace_says_so(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(responder)):
        h.services.env.eval_threshold = 0.0  # the claim is unsupported; grading is tested below
        h.docker.logs_by_name["demo-target-api"] = ["INFO all good"]
        github(h)
        await h.client.put("/settings", json={"integrations": {"github_token": "tok"}})
        incident_id = await fire(h, "HighErrorRate", "api")
        await h.idle()
        assert "no Python stack trace" in escalation_text(await h.detail(incident_id))


async def test_unsupported_diagnosis_escalates_without_actions(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(responder)):
        h.docker.logs_by_name["demo-target-api"] = ["INFO all good"]  # nothing backs the claim
        github(h)
        incident_id = await fire(h, "HighErrorRate", "api")
        await h.idle()
        d = await h.detail(incident_id)
        assert d["status"] == "escalated" and d["actions"] == []
        assert "failed its quality check" in escalation_text(d)


async def test_pull_request_not_allowlisted_says_so(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(responder)):
        project = (await h.client.get("/projects/demo-target")).json()
        project["remediation"] = [
            r for r in project["remediation"] if r["action"] != "open_pull_request"
        ]
        assert (await h.client.put("/projects/demo-target", json=project)).status_code == 200
        _, d = await start(h)
        assert "`open_pull_request` is not allowed for `api`" in escalation_text(d)
