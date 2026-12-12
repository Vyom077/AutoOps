"""Minimal GitLab REST client (httpx, API v4): gitlab.com and self-hosted GitLab.

Same operations as the GitHub client; a GitLab *merge request* plays the role of a pull request.
Project paths may be nested (`group/subgroup/project`): the whole path, URL-encoded, is the id.
"""

from __future__ import annotations

import base64
import json
from typing import Any
from urllib.parse import quote

import httpx

from autoops.egress import get_recorder
from autoops.tools.archive import download_archive
from autoops.tools.git import GitError, PullRequest, split_repo_url

__all__ = ["GitLabClient", "GitLabError"]

_MAX_TREE_PAGES = 20  # 100 files per page


class GitLabError(GitError):
    pass


def _enc(value: str) -> str:
    return quote(value, safe="")


class GitLabClient:
    provider = "gitlab"
    label = "GitLab"
    pr_word = "merge request"
    access_hint = (
        "Check the token: use a personal, group or project access token with the `api` scope "
        "(or `read_repository` + `write_repository` + `api`), role Developer or higher on this "
        "project, and make sure it has not expired"
    )

    def __init__(
        self,
        token: str,
        api_url: str = "https://gitlab.com/api/v4",
        client: httpx.AsyncClient | None = None,
    ):
        self.api_url = api_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=15)
        self._headers = {"Accept": "application/json"}
        if token:
            self._headers["PRIVATE-TOKEN"] = token

    async def _req(self, method: str, path: str, **kwargs: Any) -> Any:
        if kwargs.get("json") is not None:  # only calls that carry content are accounted
            get_recorder().record("gitlab", len(json.dumps(kwargs["json"]).encode()), 0)
        try:
            r = await self._client.request(
                method, f"{self.api_url}{path}", headers=self._headers, **kwargs
            )
        except httpx.HTTPError as exc:
            raise GitLabError(f"GitLab unreachable: {exc}") from exc
        if r.status_code == 404:
            return None
        if r.status_code >= 400:
            raise GitLabError(f"GitLab {method} {path} -> {r.status_code}: {r.text[:300]}")
        return r.json() if r.content else {}

    @staticmethod
    def _project(repo_url: str) -> str:
        try:
            _, path = split_repo_url(repo_url)
        except GitError as exc:
            raise GitLabError(f"not a GitLab repository URL: {repo_url}") from exc
        return _enc(path)

    async def archive(self, repo_url: str, ref: str) -> bytes:
        """The source at `ref` (a commit sha or a branch) as a .tar.gz (size-capped)."""
        pid = self._project(repo_url)
        return await download_archive(
            self._client,
            f"{self.api_url}/projects/{pid}/repository/archive.tar.gz",
            self._headers,
            GitLabError,
            "GitLab",
            params={"sha": ref},
        )

    async def recent_commits(self, repo_url: str, branch: str, limit: int = 5) -> list[dict]:
        pid = self._project(repo_url)
        data = await self._req(
            "GET",
            f"/projects/{pid}/repository/commits",
            params={"ref_name": branch, "per_page": limit},
        )
        return [
            {
                "sha": (c.get("id") or "")[:7],
                "message": (c.get("title") or c.get("message") or "").splitlines()[0]
                if (c.get("title") or c.get("message"))
                else "",
                "author": c.get("author_name"),
                "date": c.get("committed_date") or c.get("created_at"),
            }
            for c in data or []
        ]

    async def pull_request(self, repo_url: str, number: int) -> dict[str, Any] | None:
        """{state: open|closed, merged: bool, merged_at, merged_by} or None (404 / no access)."""
        pid = self._project(repo_url)
        data = await self._req("GET", f"/projects/{pid}/merge_requests/{number}")
        if not data:
            return None
        gl_state = data.get("state", "opened")
        merged = gl_state == "merged" or bool(data.get("merged_at"))
        return {
            "state": "open" if gl_state in ("opened", "locked") else "closed",
            "merged": merged,
            "merged_at": data.get("merged_at"),
            "merged_by": (data.get("merged_by") or {}).get("username"),
            "title": data.get("title"),
            "merge_commit_sha": (data.get("merge_commit_sha") or data.get("squash_commit_sha"))
            if merged
            else None,
            "base_branch": data.get("target_branch"),
        }

    async def repository(self, repo_url: str) -> dict[str, Any] | None:
        """Project metadata (with a GitHub-style `default_branch`), or None on 404. A private
        project the token cannot access also answers 404."""
        data = await self._req("GET", f"/projects/{self._project(repo_url)}")
        return data

    async def branch_exists(self, repo_url: str, branch: str) -> bool:
        pid = self._project(repo_url)
        found = await self._req("GET", f"/projects/{pid}/repository/branches/{_enc(branch)}")
        return found is not None

    async def tree(self, repo_url: str, branch: str) -> list[str]:
        pid = self._project(repo_url)
        out: list[str] = []
        for page in range(1, _MAX_TREE_PAGES + 1):
            data = await self._req(
                "GET",
                f"/projects/{pid}/repository/tree",
                params={"ref": branch, "recursive": "true", "per_page": 100, "page": page},
            )
            if not data:
                break
            out.extend(t["path"] for t in data if t.get("type") == "blob")
            if len(data) < 100:
                break
        return out

    async def get_file(self, repo_url: str, path: str, ref: str) -> tuple[str, str] | None:
        """Return (content, blob id) or None."""
        pid = self._project(repo_url)
        data = await self._req(
            "GET", f"/projects/{pid}/repository/files/{_enc(path)}", params={"ref": ref}
        )
        if not data or "content" not in data:
            return None
        raw = base64.b64decode(data["content"]).decode("utf-8", errors="replace")
        return raw, data.get("blob_id") or data.get("content_sha256") or ""

    async def open_pull_request(
        self,
        repo_url: str,
        base: str,
        branch: str,
        title: str,
        body: str,
        files: list[dict[str, str]],
    ) -> PullRequest:
        pid = self._project(repo_url)
        if not await self.branch_exists(repo_url, base):
            raise GitLabError(f"base branch '{base}' not found")
        if not await self.branch_exists(repo_url, branch):
            await self._req(
                "POST",
                f"/projects/{pid}/repository/branches",
                params={"branch": branch, "ref": base},
            )
        actions = []
        for f in files:
            exists = await self.get_file(repo_url, f["path"], branch) is not None
            actions.append(
                {
                    "action": "update" if exists else "create",
                    "file_path": f["path"],
                    "content": f["content"],
                }
            )
        if actions:
            await self._req(
                "POST",
                f"/projects/{pid}/repository/commits",
                json={
                    "branch": branch,
                    "commit_message": ("autoops: update " + ", ".join(p["path"] for p in files))[
                        :200
                    ],
                    "actions": actions,
                },
            )
        # An open merge request for this branch (e.g. a retry) is reused, not duplicated.
        existing = await self._req(
            "GET",
            f"/projects/{pid}/merge_requests",
            params={"source_branch": branch, "target_branch": base, "state": "opened"},
        )
        if existing:
            mr = existing[0]
        else:
            mr = await self._req(
                "POST",
                f"/projects/{pid}/merge_requests",
                json={
                    "source_branch": branch,
                    "target_branch": base,
                    "title": title,
                    "description": body,
                    "remove_source_branch": True,
                },
            )
        return PullRequest(number=mr["iid"], url=mr["web_url"], branch=branch)
