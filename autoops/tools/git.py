"""Git hosting providers (GitHub, GitLab): one small interface, picked per repository.

AutoOps only needs a handful of operations from a Git host: read a repository, list its files,
read a file, list recent commits, open a pull/merge request and look one up. Every provider
implements the :class:`GitClient` protocol; :func:`make_client` picks the right one from the
repository URL (or the project's explicit ``provider``), and the right token.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from urllib.parse import urlparse

import httpx

Provider = Literal["github", "gitlab"]


class GitError(RuntimeError):
    """A Git host could not be reached or refused a request (GitHub and GitLab alike)."""


@dataclass
class PullRequest:
    """A pull request (GitHub) or merge request (GitLab)."""

    number: int
    url: str
    branch: str


class GitClient(Protocol):
    provider: Provider
    label: str  # "GitHub" / "GitLab": used in plain-language messages
    pr_word: str  # "pull request" / "merge request"
    access_hint: str  # what the token needs, shown when the host cannot see the repository

    async def recent_commits(self, repo_url: str, branch: str, limit: int = 5) -> list[dict]: ...
    async def pull_request(self, repo_url: str, number: int) -> dict[str, Any] | None: ...
    async def repository(self, repo_url: str) -> dict[str, Any] | None: ...
    async def branch_exists(self, repo_url: str, branch: str) -> bool: ...
    async def tree(self, repo_url: str, branch: str) -> list[str]: ...
    async def get_file(self, repo_url: str, path: str, ref: str) -> tuple[str, str] | None: ...
    async def archive(self, repo_url: str, ref: str) -> bytes: ...
    async def open_pull_request(
        self,
        repo_url: str,
        base: str,
        branch: str,
        title: str,
        body: str,
        files: list[dict[str, str]],
    ) -> PullRequest: ...


_SCP = re.compile(r"^(?:[\w.-]+@)?([\w.-]+):(?!//)(.+)$")  # git@host:group/repo.git


def split_repo_url(url: str) -> tuple[str, str]:
    """`(host, path)` of a repository URL; path has no leading slash and no `.git` suffix.

    Accepts https://host/group/sub/repo(.git), ssh://git@host/..., git@host:group/repo."""
    raw = url.strip()
    if "://" in raw:
        parsed = urlparse(raw)
        host, path = parsed.hostname or "", parsed.path
    else:
        m = _SCP.match(raw)
        if not m:
            raise GitError(f"not a repository URL: {url}")
        host, path = m.group(1), m.group(2)
    path = path.strip("/").removesuffix(".git").strip("/")
    if not host or "/" not in path:
        raise GitError(f"not a repository URL: {url}")
    return host.lower(), path


def detect_provider(url: str, explicit: str | None = None) -> Provider:
    """GitHub or GitLab for a repository URL. `explicit` (from the project) wins; otherwise
    github.com is GitHub and any host with "gitlab" in its name is GitLab. A self-hosted host
    with another name must say which it is (Projects -> Repository -> Provider)."""
    if explicit in ("github", "gitlab"):
        return explicit  # type: ignore[return-value]
    host, _ = split_repo_url(url)
    if "gitlab" in host:
        return "gitlab"
    if host == "github.com" or host.endswith(".github.com") or "github" in host:
        return "github"
    raise GitError(
        f"cannot tell whether {host} is GitHub or GitLab: set the provider for this project "
        "(Projects → Repository → Provider)"
    )


_PR_URLS = (
    re.compile(r"^(?P<repo>https?://[^/\s]+/.+?)/pull/(?P<n>\d+)"),  # GitHub
    re.compile(r"^(?P<repo>https?://[^/\s]+/.+?)/-/merge_requests/(?P<n>\d+)"),  # GitLab
    re.compile(r"^(?P<repo>https?://[^/\s]+/.+?)/merge_requests/(?P<n>\d+)"),  # old GitLab
)


def parse_pr_url(url: str) -> tuple[str, int] | None:
    """`(repository URL, number)` from a pull request or merge request URL."""
    for pattern in _PR_URLS:
        m = pattern.search((url or "").strip())
        if m:
            return m.group("repo"), int(m.group("n"))
    return None


def make_client(
    repo_url: str,
    *,
    explicit_provider: str | None,
    token: str,
    github_token: str,
    gitlab_token: str,
    github_api_url: str,
    gitlab_api_url: str,
    http: httpx.AsyncClient | None,
) -> GitClient | None:
    """The client for this repository, or None when no token is available for its provider.

    `token` is the project's own token (it wins); otherwise the integration token for the
    detected provider is used. An unrecognisable host raises GitError."""
    from autoops.tools.github import GitHubClient  # local: those modules import this one
    from autoops.tools.gitlab import GitLabClient

    provider = detect_provider(repo_url, explicit_provider)
    host, _ = split_repo_url(repo_url)
    if provider == "gitlab":
        tok = token or gitlab_token
        if not tok:
            return None
        api = gitlab_api_url or f"https://{host}/api/v4"
        return GitLabClient(tok, api, http)
    tok = token or github_token
    if not tok:
        return None
    api = github_api_url
    if host not in ("github.com", "www.github.com") and github_api_url == "https://api.github.com":
        api = f"https://{host}/api/v3"  # GitHub Enterprise Server
    return GitHubClient(tok, api, http)


def client_for(factory: Any, profile: Any) -> tuple[GitClient | None, str]:
    """`(client, reason)`: the Git client for a project, or None plus a plain-language reason
    (no repository, no token for its provider, unrecognised host)."""
    repo = getattr(profile, "repository", None)
    if repo is None:
        return None, "this project has no repository configured (set one in Projects → Repository)"
    try:
        client = factory(profile)
        if client is not None:
            return client, ""
        provider = detect_provider(repo.url, repo.provider)
    except GitError as exc:
        return None, str(exc)
    label = "GitHub" if provider == "github" else "GitLab"
    return None, (
        f"no {label} token is configured (Settings → Integrations, or the project's "
        "repository token); if you just added it to .env, recreate the autoops container"
    )
