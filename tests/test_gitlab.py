"""GitLab support (gitlab.com and self-hosted), provider detection, observe mode, and
de-duplicated fix PRs. GitLab is faked at the HTTP layer, like GitHub in test_codefix."""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from autoops.agents.codefix import CodeFixOut
from autoops.config import Mode
from autoops.tools.git import (
    GitError,
    detect_provider,
    make_client,
    parse_pr_url,
    split_repo_url,
)
from autoops.tools.gitlab import GitLabClient
from tests.fakes import FakeOpenAI
from tests.test_codefix import FIXED, SOURCE, TRACE, escalation_text, planner_text, responder
from tests.test_graph import fire

API = "https://gitlab.com/api/v4"
PROJECT = "/projects/acme%2Fplatform%2Fshop"
MR_URL = "https://gitlab.com/acme/platform/shop/-/merge_requests/12"


# ---------------------------------------------------------------- pure helpers


@pytest.mark.parametrize(
    ("url", "host", "path"),
    [
        ("https://github.com/acme/shop", "github.com", "acme/shop"),
        ("https://github.com/acme/shop.git", "github.com", "acme/shop"),
        ("git@github.com:acme/shop.git", "github.com", "acme/shop"),
        ("https://gitlab.com/acme/platform/shop/", "gitlab.com", "acme/platform/shop"),
        ("ssh://git@git.corp.example:2222/acme/shop.git", "git.corp.example", "acme/shop"),
    ],
)
def test_split_repo_url(url, host, path):
    assert split_repo_url(url) == (host, path)


@pytest.mark.parametrize("bad", ["", "not a url", "https://gitlab.com/onlyone"])
def test_split_repo_url_rejects_garbage(bad):
    with pytest.raises(GitError):
        split_repo_url(bad)


def test_detect_provider():
    assert detect_provider("https://github.com/a/b") == "github"
    assert detect_provider("https://gitlab.com/a/b") == "gitlab"
    assert detect_provider("https://gitlab.corp.example/a/b") == "gitlab"
    assert detect_provider("https://git.corp.example/a/b", "gitlab") == "gitlab"
    with pytest.raises(GitError, match="Provider"):
        detect_provider("https://git.corp.example/a/b")  # self-hosted, name says nothing


def test_parse_pr_url_github_and_gitlab():
    assert parse_pr_url("https://github.com/a/b/pull/7") == ("https://github.com/a/b", 7)
    assert parse_pr_url(MR_URL) == ("https://gitlab.com/acme/platform/shop", 12)
    assert parse_pr_url("https://git.corp.example/a/b/-/merge_requests/3#note_1") == (
        "https://git.corp.example/a/b",
        3,
    )
    assert parse_pr_url("https://example.com/nothing") is None


def test_make_client_picks_provider_and_token():
    kw = {
        "github_api_url": "https://api.github.com",
        "gitlab_api_url": "",
        "http": None,
    }
    gl = make_client(
        "https://gitlab.corp.example/a/b",
        explicit_provider=None,
        token="",
        github_token="gh",
        gitlab_token="glpat-x",
        **kw,
    )
    assert gl is not None and gl.provider == "gitlab"
    assert gl.api_url == "https://gitlab.corp.example/api/v4"  # self-hosted: from the repo URL
    assert gl._headers["PRIVATE-TOKEN"] == "glpat-x"
    # a GitLab repo never borrows the GitHub token
    assert make_client(
        "https://gitlab.com/a/b", explicit_provider=None, token="", github_token="gh",
        gitlab_token="", **kw,
    ) is None  # fmt: skip
    # the project's own token wins
    gh = make_client(
        "https://github.com/a/b", explicit_provider=None, token="own", github_token="g",
        gitlab_token="l", **kw,
    )  # fmt: skip
    assert gh is not None and gh.provider == "github"
    assert gh._headers["Authorization"] == "Bearer own"
    ghe = make_client(
        "https://ghe.corp.example/a/b", explicit_provider="github", token="t", github_token="",
        gitlab_token="", **kw,
    )  # fmt: skip
    assert ghe is not None and ghe.api_url == "https://ghe.corp.example/api/v3"


# ------------------------------------------------------------- the GitLab client


def fake_gitlab(*, mr_state="opened", existing_mr=False, files=("app.py",), merged=False):
    calls: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode().split("?")[0].removeprefix("/api/v4")
        body = json.loads(request.content) if request.content else {}
        calls.append((request.method, path, body))
        assert request.headers["PRIVATE-TOKEN"] == "glpat-test"
        if path == PROJECT:
            return httpx.Response(200, json={"default_branch": "main", "id": 1})
        if path.startswith(f"{PROJECT}/repository/branches/"):
            name = path.rsplit("/", 1)[1]
            return httpx.Response(200 if name in ("main", "autoops%2Ffix-1") else 404, json={})
        if request.method == "POST" and path == f"{PROJECT}/repository/branches":
            return httpx.Response(201, json={})
        if path == f"{PROJECT}/repository/tree":
            page = int(request.url.params["page"])
            if page == 1:
                return httpx.Response(
                    200,
                    json=[{"path": f"f{i}.py", "type": "blob"} for i in range(100)],
                )
            return httpx.Response(
                200,
                json=[{"path": p, "type": "blob"} for p in files] + [{"path": "d", "type": "tree"}],
            )
        if path.startswith(f"{PROJECT}/repository/files/"):
            return httpx.Response(
                200,
                json={"content": base64.b64encode(SOURCE.encode()).decode(), "blob_id": "b1"},
            )
        if path == f"{PROJECT}/repository/commits" and request.method == "POST":
            return httpx.Response(201, json={})
        if path == f"{PROJECT}/repository/commits":
            return httpx.Response(
                200, json=[{"id": "abcdef123456", "title": "fix cart", "author_name": "Vy"}]
            )
        if path == f"{PROJECT}/merge_requests" and request.method == "GET":
            return httpx.Response(
                200, json=[{"iid": 5, "web_url": "https://gitlab.com/x/-/merge_requests/5"}]
                if existing_mr else []
            )  # fmt: skip
        if path == f"{PROJECT}/merge_requests" and request.method == "POST":
            return httpx.Response(201, json={"iid": 12, "web_url": MR_URL})
        if path == f"{PROJECT}/merge_requests/12":
            return httpx.Response(
                200,
                json={
                    "state": mr_state,
                    "merged_at": "2026-11-02T10:00:00Z" if merged else None,
                    "merged_by": {"username": "vyom"} if merged else None,
                    "merge_commit_sha": "mrsha123" if merged else None,
                    "target_branch": "main",
                    "title": "t",
                },
            )
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return GitLabClient("glpat-test", API, client), calls


REPO = "https://gitlab.com/acme/platform/shop"


async def test_client_reads_repository_with_nested_groups():
    gl, _ = fake_gitlab()
    assert (await gl.repository(REPO))["default_branch"] == "main"
    assert await gl.branch_exists(REPO, "main") is True
    assert await gl.branch_exists(REPO, "nope") is False
    assert (await gl.recent_commits(REPO, "main"))[0] == {
        "sha": "abcdef1", "message": "fix cart", "author": "Vy", "date": None,
    }  # fmt: skip
    content, blob = await gl.get_file(REPO, "demo-target/app.py", "main")
    assert content == SOURCE and blob == "b1"


async def test_client_tree_pages_and_skips_directories():
    gl, calls = fake_gitlab(files=("a/b.py", "c.py"))
    tree = await gl.tree(REPO, "main")
    assert len(tree) == 102 and "a/b.py" in tree and "d" not in tree
    assert [c for c in calls if c[1].endswith("/tree")]  # paged


async def test_client_opens_a_merge_request_in_one_commit():
    gl, calls = fake_gitlab()
    mr = await gl.open_pull_request(
        REPO, "main", "autoops/fix-2", "Fix it", "body", [{"path": "app.py", "content": FIXED}]
    )
    assert (mr.number, mr.url, mr.branch) == (12, MR_URL, "autoops/fix-2")
    posts = {c[1].removeprefix(PROJECT): c[2] for c in calls if c[0] == "POST"}
    commit = posts["/repository/commits"]
    assert commit["branch"] == "autoops/fix-2"
    assert commit["actions"] == [{"action": "update", "file_path": "app.py", "content": FIXED}]
    assert posts["/merge_requests"]["source_branch"] == "autoops/fix-2"
    assert posts["/merge_requests"]["target_branch"] == "main"


async def test_client_reuses_an_open_merge_request_for_the_branch():
    gl, calls = fake_gitlab(existing_mr=True)
    mr = await gl.open_pull_request(REPO, "main", "autoops/fix-1", "t", "b", [])
    assert mr.number == 5
    assert not [c for c in calls if c[0] == "POST" and c[1].endswith("/merge_requests")]


async def test_client_merge_request_states():
    gl, _ = fake_gitlab(mr_state="merged", merged=True)
    pr = await gl.pull_request(REPO, 12)
    assert pr["merged"] is True and pr["merged_by"] == "vyom" and pr["state"] == "closed"
    assert pr["merge_commit_sha"] == "mrsha123" and pr["base_branch"] == "main"
    gl, _ = fake_gitlab(mr_state="opened")
    assert (await gl.pull_request(REPO, 12))["state"] == "open"
    gl, _ = fake_gitlab(mr_state="closed")
    pr = await gl.pull_request(REPO, 12)
    assert pr["state"] == "closed" and pr["merged"] is False
    assert await gl.pull_request(REPO, 99) is None  # 404


# ------------------------------------------------------------------ end to end


async def use_gitlab(h, *, token=True, files=("demo-target/api/app.py",), **gl):
    """Point the demo project at a GitLab repository and route the fake API."""
    project = (await h.client.get("/projects/demo-target")).json()
    project["repository"] = {"url": REPO, "default_branch": "main", "provider": "auto"}
    assert (await h.client.put("/projects/demo-target", json=project)).status_code == 200
    client, calls = fake_gitlab(files=files, **gl)
    transport = client._client._transport
    h.http.routes[API] = transport.handler
    if token:
        r = await h.client.put("/settings", json={"integrations": {"gitlab_token": "glpat-test"}})
        assert r.status_code == 200
    h.docker.logs_by_name["demo-target-api"] = TRACE * 3
    return calls


def gitlab_responder(schema, prompt):
    out = responder(schema, prompt)
    if schema is CodeFixOut:
        return out
    return out


async def test_code_bug_opens_a_gitlab_merge_request(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(gitlab_responder)):
        calls = await use_gitlab(h, files=("demo-target/api/app.py",))
        incident_id = await fire(h, "HighErrorRate", "api")
        await h.idle()
        d = await h.detail(incident_id)
        [action] = d["actions"]
        assert action["action"] == "open_pull_request" and action["status"] == "awaiting_approval"
        assert not [c for c in calls if c[0] == "POST" and c[1].endswith("/merge_requests")]

        await h.client.post(f"/incidents/{incident_id}/actions/{action['id']}/approve")
        await h.idle()
        d = await h.detail(incident_id)
        assert d["actions"][0]["status"] == "succeeded", d["actions"][0]
        assert d["status"] == "escalated" and d["labels"]["pull_request"] == MR_URL
        assert d["labels"]["pr_signature"].startswith("api|ZeroDivisionError|")

        # the merge watcher understands merge requests: a merge is not a deploy
        calls.clear()
        client, _ = fake_gitlab(mr_state="merged", merged=True)
        transport = client._client._transport
        h.http.routes[API] = transport.handler
        r = await h.client.post(f"/incidents/{incident_id}/check-pr", json={})
        assert r.status_code == 200 and r.json()["pr_state"] == "merged"


async def test_gitlab_without_token_names_gitlab(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(gitlab_responder)):
        await use_gitlab(h, token=False)
        # a GitHub token must not be borrowed for a GitLab repository
        await h.client.put("/settings", json={"integrations": {"github_token": "ghp_" + "a" * 36}})
        incident_id = await fire(h, "HighErrorRate", "api")
        await h.idle()
        d = await h.detail(incident_id)
        assert "no GitLab token is configured" in planner_text(d)
        assert "no GitLab token is configured" in escalation_text(d)


async def test_gitlab_invisible_project_says_gitlab(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(gitlab_responder)):
        await use_gitlab(h)
        h.http.routes[API] = lambda req: httpx.Response(404, json={"message": "404 Not found"})
        incident_id = await fire(h, "HighErrorRate", "api")
        await h.idle()
        text = escalation_text(await h.detail(incident_id))
        assert "GitLab cannot see" in text and "`api` scope" in text


async def test_unknown_self_hosted_host_asks_for_a_provider(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(gitlab_responder)):
        project = (await h.client.get("/projects/demo-target")).json()
        project["repository"] = {"url": "https://git.corp.example/a/b", "default_branch": "main"}
        await h.client.put("/projects/demo-target", json=project)
        await h.client.put("/settings", json={"integrations": {"gitlab_token": "glpat-test"}})
        h.docker.logs_by_name["demo-target-api"] = TRACE * 3
        incident_id = await fire(h, "HighErrorRate", "api")
        await h.idle()
        assert "Provider" in escalation_text(await h.detail(incident_id))


async def test_readiness_and_egress_know_gitlab(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(gitlab_responder)):
        await use_gitlab(h)
        r = await h.client.get("/projects/demo-target/readiness")
        repo = next(c for c in r.json()["checks"] if c["id"] == "repository")
        assert repo["status"] == "ok" and "GitLab sees" in repo["detail"], repo
        eg = (await h.client.get("/egress")).json()
        gl = next(d for d in eg["destinations"] if d["id"] == "gitlab")
        assert gl["host"] == "gitlab.com" and "merge request" in gl["purpose"]
        assert not [d for d in eg["destinations"] if d["id"] == "github"]


async def test_settings_report_gitlab_token_write_only(harness):
    r = await harness.client.put(
        "/settings", json={"integrations": {"gitlab_token": "  glpat-secret\n"}}
    )
    assert r.status_code == 200 and "glpat-secret" not in r.text
    assert r.json()["integrations"]["gitlab_token_set"] is True
    assert harness.services.settings_store.current.gitlab_token == "glpat-secret"  # trimmed


# -------------------------------------------------------------- production safety


async def test_observe_mode_investigates_but_never_acts(harness):
    h = harness
    await h.client.put("/settings", json={"mode": "observe"})
    assert h.services.settings_store.current.mode == Mode.OBSERVE
    h.docker.containers["demo-target-api"].state = "exited"
    h.docker.containers["demo-target-api"].exit_code = 1
    incident_id = await fire(h, "ServiceDown", "api")
    await h.idle()
    d = await h.detail(incident_id)
    assert d["rca"] is not None  # it did investigate
    assert d["status"] == "escalated"
    assert d["actions"] and all(a["status"] == "rejected" for a in d["actions"])
    assert all("observe mode" in (a["result"] or "") for a in d["actions"])
    assert h.docker.containers["demo-target-api"].state == "exited"  # nothing was started
    step = next(s for s in d["steps"] if "Observe mode" in s["title"])
    assert "never acts" in step["summary"]


async def test_observe_mode_per_project_override(harness):
    h = harness
    project = (await h.client.get("/projects/demo-target")).json()
    project["mode_override"] = "observe"
    assert (await h.client.put("/projects/demo-target", json=project)).status_code == 200
    await h.client.put("/settings", json={"mode": "autonomous"})
    h.docker.containers["demo-target-api"].state = "exited"
    incident_id = await fire(h, "ServiceDown", "api")
    await h.idle()
    assert h.docker.containers["demo-target-api"].state == "exited"
    assert (await h.detail(incident_id))["status"] == "escalated"


async def test_second_incident_does_not_open_a_duplicate_fix_pr(harness_factory):
    async for h in harness_factory(openai=FakeOpenAI(responder)):
        from tests.test_codefix import github

        h.docker.logs_by_name["demo-target-api"] = TRACE * 3
        github(h)
        await h.client.put("/settings", json={"integrations": {"github_token": "tok"}})
        first = await fire(h, "HighErrorRate", "api")
        await h.idle()
        action = (await h.detail(first))["actions"][0]
        await h.client.post(f"/incidents/{first}/actions/{action['id']}/approve")
        await h.idle()
        assert (await h.detail(first))["labels"].get("pr_signature")

        second = await fire(h, "ServiceDown", "api")  # same bug, different alert
        await h.idle()
        d = await h.detail(second)
        assert d["actions"] == []
        assert "a fix is already open for this bug" in escalation_text(d)
        assert "pull/7" in escalation_text(d)


def test_provider_errors_are_friendly_and_leak_no_key():
    from autoops.llm.client import _friendly_error

    class AuthenticationError(Exception):
        status_code = 401

    msg = _friendly_error(AuthenticationError("Incorrect API key provided: sk-proj-****abcd"))
    assert msg.startswith("401") and "sk-" not in msg and "Settings" in msg
    odd = _friendly_error(RuntimeError("boom Bearer sk-live-123456 " + "x" * 500))
    assert "sk-live" not in odd and len(odd) <= 241


async def test_settings_say_where_a_key_comes_from(harness_factory):
    async for h in harness_factory(github_token="ghp_" + "e" * 36):
        s = (await h.client.get("/settings")).json()
        assert s["integrations"]["github_token_source"] == "env"
        assert s["integrations"]["gitlab_token_source"] == "none"
        assert s["llm"]["api_key_source"] == "none"
        r = await h.client.put(
            "/settings",
            json={"llm": {"api_key": "sk-dashboard"}, "integrations": {"github_token": "ghp_x"}},
        )
        s = r.json()
        assert s["llm"]["api_key_source"] == "dashboard"
        assert s["integrations"]["github_token_source"] == "dashboard"  # the dashboard wins
