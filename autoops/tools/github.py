"""Minimal GitHub REST client (httpx): recent commits, file contents, pull requests."""

from __future__ import annotations

import base64
import json
from typing import Any

import httpx

from autoops.egress import get_recorder
from autoops.tools.archive import download_archive
from autoops.tools.git import GitError, PullRequest, split_repo_url

__all__ = ["GitHubClient", "GitHubError", "PullRequest", "parse_repo"]


class GitHubError(GitError):
    pass


def parse_repo(url: str) -> tuple[str, str]:
    try:
        _, path = split_repo_url(url)
    except GitError as exc:
        raise GitHubError(f"not a GitHub repository URL: {url}") from exc
    owner, _, repo = path.partition("/")
    if not owner or not repo or "/" in repo:
        raise GitHubError(f"not a GitHub repository URL: {url}")
    return owner, repo


class GitHubClient:
    provider = "github"
    label = "GitHub"
    pr_word = "pull request"
    access_hint = (
        "Check the token: its resource owner must be the organization / user that owns the "
        "repository, the repository must be selected, and it needs Contents + Pull requests "
        "read/write; an organization owner may have to approve it"
    )

    def __init__(
        self,
        token: str,
        api_url: str = "https://api.github.com",
        client: httpx.AsyncClient | None = None,
    ):
        self.api_url = api_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=15)
        self._headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if token:
            self._headers["Authorization"] = f"Bearer {token}"

    async def _req(self, method: str, path: str, **kwargs: Any) -> Any:
        if kwargs.get("json") is not None:  # only calls that carry content are accounted
            get_recorder().record("github", len(json.dumps(kwargs["json"]).encode()), 0)
        try:
            r = await self._client.request(
                method, f"{self.api_url}{path}", headers=self._headers, **kwargs
            )
        except httpx.HTTPError as exc:
            raise GitHubError(f"GitHub unreachable: {exc}") from exc
        if r.status_code == 404:
            return None
        if r.status_code >= 400:
            raise GitHubError(f"GitHub {method} {path} -> {r.status_code}: {r.text[:300]}")
        return r.json() if r.content else {}

    async def archive(self, repo_url: str, ref: str) -> bytes:
        """The source at `ref` (a commit sha or a branch) as a .tar.gz (size-capped)."""
        owner, repo = parse_repo(repo_url)
        return await download_archive(
            self._client,
            f"{self.api_url}/repos/{owner}/{repo}/tarball/{ref}",
            self._headers,
            GitHubError,
            "GitHub",
        )

    async def recent_commits(self, repo_url: str, branch: str, limit: int = 5) -> list[dict]:
        owner, repo = parse_repo(repo_url)
        data = await self._req(
            "GET", f"/repos/{owner}/{repo}/commits", params={"sha": branch, "per_page": limit}
        )
        return [
            {
                "sha": c["sha"][:7],
                "message": (c["commit"]["message"] or "").splitlines()[0],
                "author": (c["commit"].get("author") or {}).get("name"),
                "date": (c["commit"].get("author") or {}).get("date"),
            }
            for c in data or []
        ]

    async def pull_request(self, repo_url: str, number: int) -> dict[str, Any] | None:
        """{state: open|closed, merged: bool, merged_at, merged_by} or None (404 / no access)."""
        owner, repo = parse_repo(repo_url)
        data = await self._req("GET", f"/repos/{owner}/{repo}/pulls/{number}")
        if not data:
            return None
        return {
            "state": data.get("state", "open"),
            "merged": bool(data.get("merged") or data.get("merged_at")),
            "merged_at": data.get("merged_at"),
            "merged_by": (data.get("merged_by") or {}).get("login"),
            "title": data.get("title"),
            "merge_commit_sha": data.get("merge_commit_sha") if data.get("merged") else None,
            "base_branch": (data.get("base") or {}).get("ref"),
        }

    async def repository(self, repo_url: str) -> dict[str, Any] | None:
        """Repository metadata, or None when GitHub says 404. A private repository the token
        cannot access also answers 404, never 403."""
        owner, repo = parse_repo(repo_url)
        return await self._req("GET", f"/repos/{owner}/{repo}")

    async def branch_exists(self, repo_url: str, branch: str) -> bool:
        owner, repo = parse_repo(repo_url)
        return await self._req("GET", f"/repos/{owner}/{repo}/branches/{branch}") is not None

    async def tree(self, repo_url: str, branch: str) -> list[str]:
        owner, repo = parse_repo(repo_url)
        data = await self._req(
            "GET", f"/repos/{owner}/{repo}/git/trees/{branch}", params={"recursive": "1"}
        )
        return [t["path"] for t in (data or {}).get("tree", []) if t.get("type") == "blob"]

    async def get_file(self, repo_url: str, path: str, ref: str) -> tuple[str, str] | None:
        """Return (content, blob sha) or None."""
        owner, repo = parse_repo(repo_url)
        data = await self._req("GET", f"/repos/{owner}/{repo}/contents/{path}", params={"ref": ref})
        if not data or "content" not in data:
            return None
        return base64.b64decode(data["content"]).decode("utf-8", errors="replace"), data["sha"]

    async def open_pull_request(
        self,
        repo_url: str,
        base: str,
        branch: str,
        title: str,
        body: str,
        files: list[dict[str, str]],
    ) -> PullRequest:
        owner, repo = parse_repo(repo_url)
        ref = await self._req("GET", f"/repos/{owner}/{repo}/git/ref/heads/{base}")
        if not ref:
            raise GitHubError(f"base branch '{base}' not found")
        existing = await self._req("GET", f"/repos/{owner}/{repo}/git/ref/heads/{branch}")
        if not existing:
            await self._req(
                "POST",
                f"/repos/{owner}/{repo}/git/refs",
                json={"ref": f"refs/heads/{branch}", "sha": ref["object"]["sha"]},
            )
        for f in files:
            current = await self.get_file(repo_url, f["path"], branch)
            payload: dict[str, Any] = {
                "message": f"autoops: update {f['path']}",
                "content": base64.b64encode(f["content"].encode()).decode(),
                "branch": branch,
            }
            if current is not None:
                payload["sha"] = current[1]
            await self._req("PUT", f"/repos/{owner}/{repo}/contents/{f['path']}", json=payload)
        pr = await self._req(
            "POST",
            f"/repos/{owner}/{repo}/pulls",
            json={"title": title, "body": body, "head": branch, "base": base},
        )
        return PullRequest(number=pr["number"], url=pr["html_url"], branch=branch)
