"""``GET /egress`` (what leaves the network) and ``POST /egress/redact-preview``."""

from __future__ import annotations

from typing import Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from autoops.api.deps import get_services
from autoops.egress import get_recorder
from autoops.llm import providers as prov
from autoops.redact import redact
from autoops.services import Services

router = APIRouter(tags=["egress"])


class EgressDestination(BaseModel):
    id: Literal["llm", "anthropic", "gemini", "github", "gitlab", "slack"]
    name: str
    host: str | None
    purpose: str
    enabled: bool
    data: list[str]


class EgressCallOut(BaseModel):
    at: str
    destination: Literal["llm", "anthropic", "gemini", "github", "gitlab", "slack"]
    bytes: int
    redactions: int


class Totals(BaseModel):
    calls: int
    bytes: int
    redactions: int


class EgressOut(BaseModel):
    llm_mode: Literal["off", "openai", "local"]
    redact: bool
    redact_ips: bool
    destinations: list[EgressDestination]
    last_calls: list[EgressCallOut]
    totals_24h: Totals


class PreviewIn(BaseModel):
    text: str


class Finding(BaseModel):
    kind: str
    count: int


class PreviewOut(BaseModel):
    redacted: str
    findings: list[Finding]


def _host(url: str | None) -> str | None:
    if not url:
        return None
    parsed = urlparse(url if "://" in url else f"//{url}")
    return parsed.netloc.rsplit("@", 1)[-1] or None


@router.get("/egress", response_model=EgressOut)
async def egress(services: Services = Depends(get_services)) -> EgressOut:
    rec = get_recorder()
    s = services.settings
    llm = services.llm
    mode = llm.mode
    sanitized = "after redaction" if s.llm_redact else "WITHOUT redaction (disabled)"

    llm_data: list[str] = []
    if mode == "off":
        llm_data = ["nothing: rule-based analysis only, no model is called"]
    else:
        llm_data = [
            f"incident context ({sanitized}): alert labels and annotations",
            f"container log excerpts ({sanitized})",
            f"metric values and service health ({sanitized})",
            f"source files named in a stack trace, for code-fix proposals ({sanitized})",
        ]
        embed_provider = prov.embed_target(s)[0]
        if mode == "openai" and embed_provider == "openai":
            llm_data.append(f"postmortem text for embeddings ({sanitized})")
        elif mode == "openai":
            pass  # embeddings go elsewhere (another provider, or local hashing: nothing leaves)
        else:
            llm_data.append("postmortem text for embeddings (local server, falls back to hashing)")
    if mode == "local":
        llm_host, llm_name = _host(llm.base_url), "Local LLM server"
        purpose = "Diagnosis and fix proposals by a model inside your network"
    elif mode == "openai":
        llm_host = _host(llm.base_url) or "api.openai.com"
        llm_name = "OpenAI" if not llm.base_url else "OpenAI-compatible endpoint"
        purpose = "Diagnosis, fix proposals and postmortem drafts"
    else:
        llm_host, llm_name = _host(llm.base_url) or "api.openai.com", "LLM provider"
        purpose = "Disabled (mode off): nothing is sent"
    destinations = [
        EgressDestination(
            id="llm",
            name=llm_name,
            host=llm_host,
            purpose=purpose,
            enabled=llm.provider_online("openai"),
            data=llm_data,
        )
    ]
    # every other hosted provider that has a key is its own destination
    context = [
        f"incident context ({sanitized}): alert labels and annotations",
        f"container log excerpts ({sanitized})",
        f"metric values and service health ({sanitized})",
        f"source files named in a stack trace, for code-fix proposals ({sanitized})",
    ]
    embed_provider = prov.embed_target(s)[0]
    for pid in ("anthropic", "gemini"):
        if not prov.has_key(s, pid):  # type: ignore[arg-type]
            continue
        info = prov.PROVIDERS[pid]  # type: ignore[index]
        roles = [r for r in prov.ROLES if (c := llm.routes(r)) and c[0][0] == pid]
        on = llm.provider_online(pid)  # type: ignore[arg-type]
        data = list(context)
        if embed_provider == pid and on:
            data.append(f"postmortem text for embeddings ({sanitized})")
        destinations.append(
            EgressDestination(
                id=pid,  # type: ignore[arg-type]
                name=info.label,
                host=_host(getattr(s, f"{pid}_base_url")) or info.host,
                purpose=(
                    "Answers: " + ", ".join(roles)
                    if on and roles
                    else "Standby: used only if a provider ahead of it fails or has no key"
                    if on
                    else f"Disabled (mode {mode}): nothing is sent"
                ),
                enabled=on,
                data=data if on else ["nothing: this provider is not called"],
            )
        )

    from autoops.tools.git import GitError, detect_provider, split_repo_url

    used: dict[str, str] = {}  # provider -> host of the API we would call
    for p in services.projects.registry.profiles.values():
        repo = p.repository
        if repo is None:
            continue
        try:
            provider = detect_provider(repo.url, repo.provider)
            host = split_repo_url(repo.url)[0]
            if provider == "github" and host == "github.com":
                host = _host(services.env.github_api_url)
        except GitError:
            continue
        has_token = bool(repo.token) or bool(
            s.github_token if provider == "github" else s.gitlab_token
        )
        if has_token:
            used.setdefault(provider, host)
    if s.github_token:
        used.setdefault("github", _host(services.env.github_api_url))
    if s.gitlab_token:
        used.setdefault("gitlab", "gitlab.com")
    for provider, host in sorted(used.items()):
        pr_word = "merge request" if provider == "gitlab" else "pull request"
        destinations.append(
            EgressDestination(
                id=provider,  # type: ignore[arg-type]
                name="GitLab" if provider == "gitlab" else "GitHub",
                host=host,
                purpose=f"Read repository files and open fix {pr_word}s",
                enabled=True,
                data=[
                    f"{pr_word} title and description",
                    "proposed file changes (full file contents of changed files)",
                    "repository metadata requests (no incident data)",
                ],
            )
        )
    if s.slack_webhook:
        destinations.append(
            EgressDestination(
                id="slack",
                name="Slack",
                host=_host(s.slack_webhook),
                purpose="Incident notifications",
                enabled=True,
                data=[f"incident summaries and links ({sanitized})"],
            )
        )

    totals = rec.totals_24h()
    return EgressOut(
        llm_mode=mode,
        redact=s.llm_redact,
        redact_ips=rec.redact_ips,
        destinations=destinations,
        last_calls=[
            EgressCallOut(
                at=c.at.isoformat(),
                destination=c.destination,
                bytes=c.bytes,
                redactions=c.redactions,
            )
            for c in rec.last_calls()
        ],
        totals_24h=Totals(calls=totals.calls, bytes=totals.bytes, redactions=totals.redactions),
    )


@router.post("/egress/redact-preview", response_model=PreviewOut)
async def redact_preview(body: PreviewIn) -> PreviewOut:
    result = redact(body.text, ips=get_recorder().redact_ips)
    return PreviewOut(
        redacted=result.text,
        findings=[Finding(kind=k, count=n) for k, n in sorted(result.findings.items())],
    )
