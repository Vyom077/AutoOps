"""Readiness ("what is missing for this project?") and the harmless test incident.

Each check answers one question in plain language; a check that is not ok says how to fix it and,
where a dashboard button can do it, which action. Nothing here makes a paid call or changes
anything (the network join is a separate, explicit endpoint).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from autoops.agents.codefix import map_to_repo, repo_access_problem, traceback_files
from autoops.agents.investigators import DATASTORE_TYPES
from autoops.alerts import Alert, Severity
from autoops.db import Incident
from autoops.network import network_info
from autoops.profiles import Approval, ProjectProfile
from autoops.schemas_ops import CheckAction, CheckId, CheckStatus, Readiness, ReadinessCheck
from autoops.tools.docker import ContainerInfo
from autoops.tools.git import GitError, client_for
from autoops.tools.health import HealthResult
from autoops.tools.prometheus import PrometheusError

if TYPE_CHECKING:
    from autoops.schemas_ops import NetworkInfo
    from autoops.services import Services

log = logging.getLogger(__name__)

# Actions that are fine to run automatically on a datastore; everything else deserves a human.
DATASTORE_AUTO_OK = {
    "start_container",
    "kill_idle_pg_connections",
    "kill_idle_mysql_connections",
    "noop_escalate",
}
SOURCE_SUFFIXES = (".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".java", ".rb", ".rs", ".php", ".cs")
TITLES: dict[str, str] = {
    "containers_found": "Containers found",
    "docker_logs": "Docker logs readable",
    "network_reachable": "Network reachable",
    "health_urls": "Health URLs answer",
    "metrics": "Metrics (optional)",
    "log_watch": "Log watching",
    "repository": "Repository for fix PRs",
    "source_mapping": "Stack traces map to the repository",
    "policy": "Remediation policy",
    "llm": "LLM",
}


def _check(
    check_id: CheckId,
    status: CheckStatus,
    detail: str,
    fix: str | None = None,
    action: CheckAction | None = None,
) -> ReadinessCheck:
    return ReadinessCheck(
        id=check_id, title=TITLES[check_id], status=status, detail=detail, fix=fix, action=action
    )


@dataclass
class Facts:
    """Things looked up once and shared by several checks."""

    profile: ProjectProfile
    containers: dict[str, ContainerInfo | None] = field(default_factory=dict)  # by service
    log_lines: dict[str, list[str]] = field(default_factory=dict)  # by service
    log_errors: dict[str, str] = field(default_factory=dict)  # by service
    probes: dict[str, HealthResult] = field(default_factory=dict)  # by service
    stopped: list[str] = field(default_factory=list)  # services whose container is not running
    network: NetworkInfo | None = None


async def gather_facts(services: Services, profile: ProjectProfile) -> Facts:
    facts = Facts(profile)
    docker = services.docker
    if docker is not None:
        for name, svc in profile.services.items():
            try:
                facts.containers[name] = await docker.container_info(svc.container)
            except Exception as exc:  # noqa: BLE001
                log.debug("inspect %s failed: %s", svc.container, exc)
                facts.containers[name] = None

        async def read_logs(name: str, container: str) -> None:
            try:
                facts.log_lines[name] = await docker.logs(container, tail=400)  # type: ignore[union-attr]
            except Exception as exc:  # noqa: BLE001
                facts.log_errors[name] = str(exc)[:200]

        await asyncio.gather(
            *(
                read_logs(n, profile.services[n].container)
                for n, info in facts.containers.items()
                if info is not None
            )
        )
        try:
            facts.network = await network_info(docker, profile)
        except Exception as exc:  # noqa: BLE001
            log.debug("network info failed: %s", exc)

    async def probe(name: str, url: str) -> None:
        info = facts.containers.get(name)
        if docker is not None and (info is None or info.state != "running"):
            facts.stopped.append(name)
            return
        facts.probes[name] = await services.prober.probe_http(
            url, timeout=services.env.health_probe_timeout_seconds
        )

    await asyncio.gather(*(probe(n, s.health) for n, s in profile.services.items() if s.health))
    return facts


# ---- individual checks ----


def check_containers(services: Services, facts: Facts) -> ReadinessCheck:
    if services.docker is None:
        return _check(
            "containers_found",
            "fail",
            "AutoOps cannot talk to Docker.",
            "Mount the Docker socket into the AutoOps container "
            "(-v /var/run/docker.sock:/var/run/docker.sock) and make sure "
            "AUTOOPS_DOCKER_ENABLED is not false.",
        )
    wanted = facts.profile.services
    found = [n for n, i in facts.containers.items() if i is not None]
    missing = [wanted[n].container for n in wanted if n not in found]
    running = [n for n in found if facts.containers[n].state == "running"]  # type: ignore[union-attr]
    if not found:
        return _check(
            "containers_found",
            "fail",
            f"None of the {len(wanted)} containers of this project exist: {', '.join(missing)}.",
            "Start the project (docker compose up -d), or correct the container names in the "
            "project settings.",
            "open_project",
        )
    if missing:
        return _check(
            "containers_found",
            "warn",
            f"{len(found)} of {len(wanted)} containers found; missing: {', '.join(missing)}.",
            "Start the missing containers, or remove them from the project settings.",
            "open_project",
        )
    return _check(
        "containers_found", "ok", f"All {len(wanted)} containers found, {len(running)} running."
    )


def check_docker_logs(services: Services, facts: Facts) -> ReadinessCheck:
    if services.docker is None or not any(facts.containers.values()):
        return _check(
            "docker_logs",
            "skipped",
            "No containers to read logs from yet.",
            "Fix the 'Containers found' check first.",
        )
    if facts.log_errors:
        bad = ", ".join(f"{n} ({e})" for n, e in facts.log_errors.items())
        return _check(
            "docker_logs",
            "fail",
            f"Cannot read the logs of: {bad}.",
            "AutoOps reads logs through the Docker API. The container must log to stdout/stderr "
            "with the json-file or local log driver (not 'none' or a remote-only driver).",
        )
    lines = sum(len(v) for v in facts.log_lines.values())
    return _check(
        "docker_logs",
        "ok",
        f"Read {lines} recent log lines from {len(facts.log_lines)} containers.",
    )


def check_network(services: Services, facts: Facts) -> ReadinessCheck:
    probes = facts.probes
    if not probes:
        return _check(
            "network_reachable",
            "skipped",
            "No health URL is configured, so there is nothing to reach.",
            "Optional: add a health URL to a service to get HTTP probes in addition to "
            "Docker events and log watching.",
        )
    unreachable = {
        n: p
        for n, p in probes.items()
        if p.error_kind in ("dns", "timeout") and p.status_code is None
    }
    if not unreachable:
        return _check(
            "network_reachable",
            "ok",
            f"AutoOps can reach the health URLs of {len(probes)} service(s).",
        )
    names = ", ".join(unreachable)
    detail = f"AutoOps cannot reach the health URL of: {names}."
    net = facts.network
    todo = [n.name for n in net.networks if not n.joined] if net else []
    if net is not None and net.self_container and todo:
        return _check(
            "network_reachable",
            "fail",
            detail + f" AutoOps is not on the project's network(s): {', '.join(todo)}.",
            "Let AutoOps join the project's Docker network (the target containers are not "
            "touched).",
            "join_network",
        )
    if net is None or not net.self_container:
        return _check(
            "network_reachable",
            "fail",
            detail + " AutoOps is not running in a container, so it cannot join a Docker network.",
            "Use health URLs that are reachable from where AutoOps runs (for example "
            "http://localhost:PORT/health), or run AutoOps as a container.",
            "open_project",
        )
    return _check(
        "network_reachable",
        "fail",
        detail + " AutoOps is already on the project's network(s).",
        "The host name in the health URL does not resolve there. Use the compose service name "
        "(for example http://api:8000/health) and the container's internal port.",
        "open_project",
    )


def check_health_urls(facts: Facts) -> ReadinessCheck:
    if not any(s.health for s in facts.profile.services.values()):
        return _check(
            "health_urls",
            "skipped",
            "No service has a health URL.",
            "Optional: add a health URL (for example http://api:8000/health) to a service so "
            "AutoOps can detect a service that is running but not answering.",
            "open_project",
        )
    answered = {n: p for n, p in facts.probes.items() if p.error_kind not in ("dns", "timeout")}
    if not answered:
        why = (
            f" ({', '.join(facts.stopped)} not running)"
            if facts.stopped and not facts.probes
            else ""
        )
        return _check(
            "health_urls",
            "skipped",
            "No health URL could be probed" + why + ".",
            "Fix the 'Network reachable' / 'Containers found' checks first.",
        )
    bad = {n: p for n, p in answered.items() if not p.ok}
    if bad:
        detail = "; ".join(f"{n}: {p.detail}" for n, p in bad.items())
        return _check(
            "health_urls",
            "fail",
            detail,
            "Open the URL from a terminal on the same network: it should return 200. Fix the URL "
            "(path and port) in the project settings, or fix the service.",
            "open_project",
        )
    return _check("health_urls", "ok", f"{len(answered)} health URL(s) answered with success.")


async def check_metrics(services: Services, facts: Facts) -> ReadinessCheck:
    prom = services.prometheus
    if prom is None:
        return _check(
            "metrics",
            "skipped",
            "No Prometheus is configured; AutoOps uses Docker events, logs and health probes.",
            "Optional: set AUTOOPS_PROMETHEUS_URL to query an existing Prometheus for "
            "metric-based diagnosis.",
        )
    project = facts.profile.project
    try:
        if not await prom.ready():
            return _check(
                "metrics",
                "fail",
                "Prometheus does not answer.",
                "Check AUTOOPS_PROMETHEUS_URL and that Prometheus is reachable from AutoOps.",
                "open_settings",
            )
        series = await prom.query(f'up{{project="{project}"}}')
    except PrometheusError as exc:
        return _check(
            "metrics",
            "fail",
            f"Prometheus query failed: {exc}",
            "Check AUTOOPS_PROMETHEUS_URL and that Prometheus is reachable from AutoOps.",
            "open_settings",
        )
    if not series:
        return _check(
            "metrics",
            "skipped",
            f'Prometheus has no scrape targets labelled project="{project}".',
            "Optional: add the project's exporters to Prometheus with the labels project and "
            "service (see the monitoring docs). Without them AutoOps skips metrics.",
        )
    down = [s for s in series if (s.last or 0) < 1]
    if down:
        return _check(
            "metrics",
            "warn",
            f"{len(down)} of {len(series)} scrape targets are down.",
            "Open Prometheus -> Status -> Targets and fix the failing targets.",
        )
    return _check("metrics", "ok", f"{len(series)} scrape target(s) up.")


def check_log_watch(services: Services, facts: Facts) -> ReadinessCheck:
    env = services.env
    if not env.log_watch_enabled:
        return _check(
            "log_watch",
            "warn",
            "Log watching is switched off.",
            "Set AUTOOPS_LOG_WATCH_ENABLED=true and restart AutoOps to be alerted on error bursts.",
        )
    watcher = services.log_watcher
    task = next((t for t in services.tasks if t.get_name() == "log-watcher"), None)
    if watcher is None or task is None or task.done():
        return _check(
            "log_watch",
            "fail",
            "The log watcher is not running."
            + (" Docker is not available." if services.docker is None else ""),
            "Check the AutoOps log for errors and restart the container.",
        )
    if not facts.profile.enabled:
        return _check(
            "log_watch",
            "warn",
            "The log watcher runs, but this project is disabled, so its logs are skipped.",
            "Enable the project.",
            "open_project",
        )
    lines = sum(len(v) for v in facts.log_lines.values())
    if lines == 0:
        return _check(
            "log_watch",
            "warn",
            "The log watcher runs, but no recent log line could be read.",
            "Make sure the application logs to stdout/stderr (not only to a file); Docker only "
            "captures those.",
        )
    return _check(
        "log_watch",
        "ok",
        f"Running every {env.log_watch_interval_seconds:g} s; read {lines} recent log lines. "
        f"An alert needs {env.log_error_burst_threshold} error lines within "
        f"{env.log_error_burst_window_seconds:g} s.",
    )


@dataclass
class RepoView:
    check: ReadinessCheck
    client: object | None = None
    tree: list[str] | None = None


async def check_repository(services: Services, facts: Facts) -> RepoView:
    profile = facts.profile
    repo = profile.repository
    if repo is None:
        return RepoView(
            _check(
                "repository",
                "warn",
                "No repository is linked. AutoOps can diagnose and restart, but cannot open "
                "pull requests for code bugs.",
                "Optional: add the GitHub or GitLab repository (and a token) in the project "
                "settings.",
                "open_project",
            )
        )
    assert services.ctx is not None
    client, reason = client_for(services.ctx.git, profile)
    if client is None:
        return RepoView(
            _check(
                "repository",
                "warn",
                f"Repository {repo.url} is set, but AutoOps cannot use it: {reason}.",
                "Add a GitHub or GitLab token in Settings -> Integrations (or in the project's "
                "repository settings). GitHub: Contents and Pull requests read/write. "
                "GitLab: the `api` scope with Developer role.",
                "open_settings",
            )
        )
    try:
        problem = await repo_access_problem(client, repo.url, repo.default_branch)
        if problem is None:
            tree = await client.tree(repo.url, repo.default_branch)
    except GitError as exc:
        return RepoView(
            _check(
                "repository",
                "fail",
                f"{client.label} could not be queried: {exc}",
                f"Check the token's permissions, and that AutoOps can reach {client.label}.",
                "open_settings",
            )
        )
    if problem is not None:
        return RepoView(
            _check(
                "repository",
                "fail",
                f"{repo.url} (branch {repo.default_branch}): not usable.",
                problem,
                "open_settings" if " cannot see " in problem[:40] else "open_project",
            )
        )
    return RepoView(
        _check(
            "repository",
            "ok",
            f"{client.label} sees {repo.url} and branch {repo.default_branch} ({len(tree)} files).",
        ),
        client,
        tree,
    )


def check_source_mapping(facts: Facts, repo: RepoView) -> ReadinessCheck:
    if repo.tree is None:
        return _check(
            "source_mapping",
            "skipped",
            "Needs a repository AutoOps can read.",
            "Fix the 'Repository' check first. Mapping is only needed for fix pull requests.",
        )
    tree = repo.tree
    traced: list[str] = []
    for lines in facts.log_lines.values():
        traced += [p for p in traceback_files(lines) if p not in traced]
    if traced:
        mapped = {p: map_to_repo(p, tree) for p in traced}
        hits = {p: r for p, r in mapped.items() if r}
        if hits:
            p, r = next(iter(hits.items()))
            return _check(
                "source_mapping",
                "ok",
                f"{len(hits)} of {len(traced)} file(s) in recent stack traces map to the "
                f"repository (for example {p} -> {r}).",
            )
        return _check(
            "source_mapping",
            "warn",
            f"Recent stack traces name {', '.join(traced[:3])}, none of which exists in the "
            "repository branch.",
            "Check that the repository and branch hold the code that runs in the container "
            "(a monorepo may need the right repository URL).",
            "open_project",
        )
    workdirs = sorted({i.workdir for i in facts.containers.values() if i and i.workdir})
    if not workdirs:
        return _check(
            "source_mapping",
            "skipped",
            "No stack trace in the recent logs and the containers declare no WORKDIR.",
            "Nothing to do now; this is verified again when a stack trace appears.",
        )
    sources = [f for f in tree if f.endswith(SOURCE_SUFFIXES)]
    if not sources:
        return _check(
            "source_mapping",
            "warn",
            f"The repository branch has no source files to match WORKDIR {workdirs[0]}.",
            "Check the repository URL and branch in the project settings.",
            "open_project",
        )
    return _check(
        "source_mapping",
        "ok",
        f"No stack trace yet. WORKDIR {workdirs[0]} is matched to the repository by file path "
        f"suffix ({len(sources)} source files, for example {sources[0]}).",
    )


def check_policy(facts: Facts) -> ReadinessCheck:
    profile = facts.profile
    if not profile.remediation:
        return _check(
            "policy",
            "fail",
            "No remediation rule: AutoOps would diagnose incidents but could never fix anything.",
            "Add at least one allowed action (for example restart_container on your app services).",
            "open_project",
        )
    risky = sorted(
        {
            f"{r.action} on {t}"
            for r in profile.remediation
            if r.approval == Approval.AUTO and r.action not in DATASTORE_AUTO_OK
            for t in r.targets
            if profile.services[t].type in DATASTORE_TYPES
            and profile.services[t].type != "qdrant"  # rebuilt from postgres, like a cache
        }
    )
    if risky:
        return _check(
            "policy",
            "warn",
            f"Datastores can be changed without a human: {', '.join(risky)}.",
            "Set approval to 'human' for these rules unless you really want them automatic.",
            "open_project",
        )
    return _check(
        "policy", "ok", f"{len(profile.remediation)} remediation rule(s); datastores need approval."
    )


def check_llm(services: Services) -> ReadinessCheck:
    from autoops.llm import providers as prov

    settings = services.settings
    resolver = getattr(settings, "resolved_llm_mode", None)
    mode = resolver() if callable(resolver) else ("openai" if services.llm.online else "off")
    if mode == "off":
        return _check(
            "llm",
            "ok",
            "LLM mode is off: diagnosis is rule-based and nothing leaves your network.",
        )
    if mode == "local":
        base_url = getattr(settings, "llm_base_url", None) or services.env.openai_base_url
        if not base_url:
            return _check(
                "llm",
                "fail",
                "LLM mode is 'local' but no server URL is set.",
                "Set the local / compatible server URL in Settings -> LLM.",
                "open_settings",
            )
        return _check(
            "llm", "ok", f"Local LLM server at {base_url} (not called here; use Settings -> Test)."
        )
    if not services.llm.online:
        return _check(
            "llm",
            "fail",
            "LLM mode is 'hosted' but no LLM key is set (OpenAI, Anthropic or Gemini).",
            "Add a key in Settings -> LLM, or switch the mode to off.",
            "open_settings",
        )
    used = services.llm.providers_in_use
    names = ", ".join(prov.PROVIDERS[p].label for p in used)
    detail = "; ".join(f"{r}: {m}" for r in prov.ROLES if (m := services.llm.model_for(r)))
    return _check(
        "llm",
        "ok",
        f"{names} ({detail}); key configured (not called here; use Settings -> Test).",
    )


async def check_readiness(services: Services, profile: ProjectProfile) -> Readiness:
    facts = await gather_facts(services, profile)
    repo = await check_repository(services, facts)
    checks = [
        check_containers(services, facts),
        check_docker_logs(services, facts),
        check_network(services, facts),
        check_health_urls(facts),
        await check_metrics(services, facts),
        check_log_watch(services, facts),
        repo.check,
        check_source_mapping(facts, repo),
        check_policy(facts),
        check_llm(services),
    ]
    return Readiness(
        project=profile.project,
        ready=all(c.status != "fail" for c in checks),
        passed=sum(1 for c in checks if c.status in ("ok", "skipped")),
        total=len(checks),
        checks=checks,
    )


# ---- test incident ----


async def create_test_incident(services: Services, profile: ProjectProfile) -> Incident:
    """Open a harmless manual incident. The agents investigate it; nothing is executed."""
    assert services.incidents is not None
    service = next(
        (n for n, s in profile.services.items() if s.critical), next(iter(profile.services))
    )
    alert = Alert(
        source="manual",
        name="AutoOpsTest",
        severity=Severity.INFO,
        project=profile.project,
        service=service,
        summary="Test incident from the readiness checklist (nothing will be changed)",
        description="Created from the readiness page to prove that detection, diagnosis and "
        "planning work. AutoOps plans but executes no action for it.",
        labels={"project": profile.project, "service": service, "test": "true"},
    )
    [result] = await services.incidents.ingest_alerts([alert])
    if result.incident is None:
        raise ValueError("the project is disabled")
    return result.incident
