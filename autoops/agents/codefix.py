"""Code-fix generation for `open_pull_request` (requires the LLM code model + GitHub)."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel

from autoops.graph.context import GraphContext
from autoops.graph.state import IncidentState
from autoops.tools.git import GitError, client_for

log = logging.getLogger(__name__)

_TRACE_FILE = re.compile(r'File "([^"]+\.py)", line (\d+)')

CODE_SYSTEM = """You are a senior engineer fixing a production bug. You get a stack trace and
the full content of the implicated source files. Produce a minimal, safe fix. Return the
COMPLETE new content of each file you change (only files you change). Write a PR title and a
markdown body explaining root cause, fix and how it was detected."""


class FileChange(BaseModel):
    path: str
    content: str


class CodeFixOut(BaseModel):
    title: str
    body: str
    files: list[FileChange]


def traceback_files(lines: list[str]) -> list[str]:
    seen: list[str] = []
    for line in lines:
        for path, _ in _TRACE_FILE.findall(line):
            if "site-packages" in path or path.startswith("/usr/lib"):
                continue
            if path not in seen:
                seen.append(path)
    return seen


_EXC_LINE = re.compile(r"^\s*([A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt))\b")


def bug_signature(service: str, lines: list[str], tree: list[str], paths: list[str]) -> str:
    """Identifies "the same bug": service + exception type + first repository file in the trace.
    Two incidents with the same signature get one fix pull request."""
    exc = ""
    for line in reversed(lines):
        m = _EXC_LINE.match(line)
        if m:
            exc = m.group(1)
            break
    repo_path = next((p for p in (map_to_repo(x, tree) for x in paths) if p), "")
    return f"{service}|{exc}|{repo_path}"


def map_to_repo(container_path: str, tree: list[str]) -> str | None:
    """Match /app/app.py to the repository file with the longest common path suffix."""
    parts = container_path.strip("/").split("/")
    best: tuple[int, str] | None = None
    for candidate in tree:
        cparts = candidate.split("/")
        n = 0
        while n < min(len(parts), len(cparts)) and parts[-1 - n] == cparts[-1 - n]:
            n += 1
        if n and (best is None or n > best[0] or (n == best[0] and len(candidate) < len(best[1]))):
            best = (n, candidate)
    return best[1] if best else None


@dataclass
class CodeFixResult:
    """A generated fix, or the plain-language reason why none could be produced."""

    fix: dict[str, Any] | None = None
    note: str = ""


async def repo_access_problem(client: Any, url: str, branch: str) -> str | None:
    """Why the Git host cannot serve `branch` of `url` to this token (None = it can).

    GitHub and GitLab answer 404 for a missing branch, an empty one, AND a private repository
    the token cannot see. Tell them apart so the user fixes the right thing."""
    info = await client.repository(url)
    if info is None:
        return (
            f"{client.label} cannot see {url} with this token (a private repository answers "
            f"'not found' when the token has no access). {client.access_hint}"
        )
    default = info.get("default_branch")
    if not await client.branch_exists(url, branch):
        hint = f" The repository's default branch is `{default}`." if default else ""
        return (
            f"branch `{branch}` does not exist in {url}.{hint} Change the branch in "
            "Projects → Repository, or merge your code into it"
        )
    return None


async def _why_no_tree(client: Any, url: str, branch: str) -> str:
    problem = await repo_access_problem(client, url, branch)
    if problem:
        return problem
    return (
        f"branch `{branch}` of {url} has no files. Merge your code into it, or change the "
        "branch in Projects → Repository"
    )


async def generate_code_fix(ctx: GraphContext, state: IncidentState) -> CodeFixResult:
    inc = state["incident"]
    profile = ctx.profile(inc.get("project"))
    service = inc.get("service")
    if profile is None or service not in profile.services:
        return CodeFixResult(note="the incident has no known project / service")
    if profile.repository is None:
        return CodeFixResult(
            note="this project has no repository configured (set one in Projects → Repository)"
        )
    if not ctx.llm.online:
        return CodeFixResult(
            note="no LLM key is configured (OpenAI, Anthropic or Gemini), so no fix can be written"
        )
    client, reason = client_for(ctx.git, profile)
    if client is None:
        return CodeFixResult(note=reason)
    if ctx.docker is None:
        return CodeFixResult(note="Docker is not available to read the stack trace")
    repo = profile.repository
    where = f"{repo.url} (branch `{repo.default_branch}`)"
    try:
        container = profile.services[service].container
        lines = await ctx.docker.logs(container, tail=400)
        paths = traceback_files(lines)
        if not paths:
            return CodeFixResult(
                note=f"no Python stack trace in the last 400 log lines of `{container}`"
            )
        tree = await client.tree(repo.url, repo.default_branch)
        if not tree:
            return CodeFixResult(note=await _why_no_tree(client, repo.url, repo.default_branch))
        signature = bug_signature(service, lines, tree, paths)
        existing = await ctx.open_fix_pr(inc["id"], inc.get("project"), service, signature)
        if existing:
            return CodeFixResult(
                note=f"a fix is already open for this bug: {existing}. Review and merge that one "
                "(no second pull request was opened)"
            )
        files: dict[str, str] = {}
        for path in paths[:3]:
            repo_path = map_to_repo(path, tree)
            if repo_path and repo_path not in files:
                got = await client.get_file(repo.url, repo_path, repo.default_branch)
                if got:
                    files[repo_path] = got[0]
        if not files:
            return CodeFixResult(
                note=f"none of the files in the stack trace ({', '.join(paths[:3])}) exist in "
                f"{where}. Is the code on that branch?"
            )
        trace = "\n".join(ln for ln in lines if ln.strip())[-6000:]
        user = f"## Logs / stack trace\n{trace}\n\n" + "\n\n".join(
            f"## File: {p}\n```\n{c[:20000]}\n```" for p, c in files.items()
        )
        result = await ctx.llm.structured("code", CODE_SYSTEM, user, CodeFixOut)
        if result is None:
            reason = ctx.llm.last_error or "no response"
            return CodeFixResult(
                note=f"the code model (`{ctx.llm.model_for('code')}`) returned no usable fix: "
                f"{reason}. Check the model name in Settings → LLM"
            )
        if not result.value.files:
            return CodeFixResult(note="the code model proposed no file changes")
        allowed = set(files)
        changes = [f.model_dump() for f in result.value.files if f.path in allowed]
        if not changes:
            return CodeFixResult(
                note="the code model tried to change files outside the stack trace; rejected"
            )
        stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        return CodeFixResult(
            fix={
                "signature": signature,
                "title": result.value.title,
                "body": result.value.body + f"\n\n_Opened by AutoOps for incident {inc['id']}._",
                "branch": f"autoops/fix-{service}-{stamp}",
                "files": changes,
            }
        )
    except GitError as exc:
        log.warning("code fix generation failed: %s", exc)
        label = getattr(client, "label", "the Git host")
        return CodeFixResult(
            note=f"{label} refused the request: {exc}. Check the token's permissions "
            "(GitHub: Contents + Pull requests read/write; GitLab: `api` scope, Developer role)"
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("code fix generation failed: %s", exc)
        return CodeFixResult(note=f"unexpected error while preparing the fix: {exc}")
