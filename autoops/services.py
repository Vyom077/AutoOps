"""Builds and owns every long-lived component of the app (the composition root)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

import httpx
from qdrant_client import AsyncQdrantClient
from sqlalchemy import func, select

from autoops.chaos.runner import ChaosRunner
from autoops.config import Settings
from autoops.db import ACTIVE_STATUSES, Database, Incident, IncidentStatus, sqlite_file
from autoops.deploy import DeploymentRunner
from autoops.events import EventBus
from autoops.graph.context import GraphContext
from autoops.graph.runner import IncidentRunner, make_checkpointer
from autoops.incidents import IncidentService
from autoops.knowledge.store import KnowledgeBase
from autoops.llm.client import LLM
from autoops.network import auto_join
from autoops.observability import get_tracer
from autoops.profiles import ProjectProfile
from autoops.projects_store import ProjectStore
from autoops.remediation.executor import Executor
from autoops.settings_store import RuntimeSettings, SettingsStore
from autoops.tools.docker import DockerAPI, DockerTool, ExpectedDisruptions
from autoops.tools.git import GitClient, make_client
from autoops.tools.health import HealthProber
from autoops.tools.prometheus import PrometheusTool
from autoops.tools.slack import SlackNotifier
from autoops.watchers.docker_events import DockerEventsWatcher
from autoops.watchers.health_prober import HealthProbeWatcher
from autoops.watchers.log_watcher import LogWatcher
from autoops.watchers.pr_watcher import PullRequestWatcher
from autoops.watchers.service_monitor import ServiceMonitor

log = logging.getLogger(__name__)
_DEFAULT: Any = object()


@dataclass
class Overrides:
    """Test seams: substitute external systems."""

    docker: Any = _DEFAULT  # DockerAPI | None
    prometheus: Any = _DEFAULT  # PrometheusTool | None
    qdrant: AsyncQdrantClient | None = None
    llm_client_factory: Any = None  # OpenAI client factory (api_key, base_url, timeout)
    anthropic_client_factory: Any = None
    gemini_client_factory: Any = None
    http: httpx.AsyncClient | None = None  # health probes, slack, git hosts, chaos load


@dataclass
class Services:
    env: Settings
    db: Database
    bus: EventBus
    settings_store: SettingsStore
    projects: ProjectStore
    docker: DockerAPI | None
    disruptions: ExpectedDisruptions
    prometheus: PrometheusTool | None
    prober: HealthProber
    llm: LLM
    knowledge: KnowledgeBase
    executor: Executor
    notifier: SlackNotifier
    qdrant: AsyncQdrantClient
    http: httpx.AsyncClient
    chaos: ChaosRunner
    ctx: GraphContext | None = None
    runner: IncidentRunner | None = None
    incidents: IncidentService | None = None
    pr_watcher: PullRequestWatcher | None = None
    deployments: DeploymentRunner | None = None
    log_watcher: LogWatcher | None = None
    health_watcher: HealthProbeWatcher | None = None
    tasks: list[asyncio.Task[Any]] = field(default_factory=list)
    stack: AsyncExitStack = field(default_factory=AsyncExitStack)

    @property
    def settings(self) -> RuntimeSettings:
        return self.settings_store.current

    @classmethod
    def build(cls, env: Settings, overrides: Overrides | None = None) -> Services:
        o = overrides or Overrides()
        if env.is_sqlite and (db_file := sqlite_file(env.database_url)) is not None:
            db_file.parent.mkdir(parents=True, exist_ok=True)
        db = Database(env.database_url)
        bus = EventBus()
        settings_store = SettingsStore(db, env)
        projects = ProjectStore(db, env.projects_dir)
        http = o.http or httpx.AsyncClient(timeout=5)
        docker: DockerAPI | None = (
            (DockerTool(self_container=env.self_container or None) if env.docker_enabled else None)
            if o.docker is _DEFAULT
            else o.docker
        )
        prometheus = (
            (PrometheusTool(env.prometheus_url, http) if env.prometheus_url.strip() else None)
            if o.prometheus is _DEFAULT
            else o.prometheus
        )
        llm = LLM(
            lambda: settings_store.current,
            base_url=env.openai_base_url,
            timeout=env.llm_timeout_seconds,
            client_factory=o.llm_client_factory,
            anthropic_factory=o.anthropic_client_factory,
            gemini_factory=o.gemini_client_factory,
            tracer=get_tracer(env),
        )
        qdrant = o.qdrant or cls._make_qdrant(env)
        knowledge = KnowledgeBase(
            db,
            qdrant,
            llm,
            bus,
            collection_base=env.qdrant_collection,
            embed_model=lambda: settings_store.current.embed_model,
        )
        disruptions = ExpectedDisruptions()

        def git(profile: ProjectProfile) -> GitClient | None:
            """The Git host client (GitHub or GitLab) for the project's repository, or None
            when there is no repository or no token for its provider."""
            repo = profile.repository
            if repo is None:
                return None
            cur = settings_store.current
            return make_client(
                repo.url,
                explicit_provider=repo.provider,
                token=repo.token or "",
                github_token=cur.github_token,
                gitlab_token=cur.gitlab_token,
                github_api_url=env.github_api_url,
                gitlab_api_url=env.gitlab_api_url,
                http=http,
            )

        executor = Executor(docker, disruptions, git)
        notifier = SlackNotifier(lambda: settings_store.current, env.dashboard_url, http)
        svc = cls(
            env=env,
            db=db,
            bus=bus,
            settings_store=settings_store,
            projects=projects,
            docker=docker,
            disruptions=disruptions,
            prometheus=prometheus,
            prober=HealthProber(http),
            llm=llm,
            knowledge=knowledge,
            executor=executor,
            notifier=notifier,
            qdrant=qdrant,
            http=http,
            chaos=ChaosRunner(env.chaos_dir, docker, projects, db, http),
        )
        svc.ctx = GraphContext(
            env=env,
            db=db,
            bus=bus,
            settings_store=settings_store,
            projects=projects,
            docker=docker,
            prometheus=prometheus,
            prober=svc.prober,
            llm=llm,
            knowledge=knowledge,
            executor=executor,
            notifier=notifier,
            git=git,
        )
        return svc

    @staticmethod
    def _make_qdrant(env: Settings) -> AsyncQdrantClient:
        if env.embedded_qdrant:  # lite mode: Qdrant runs inside this process
            env.qdrant_path.mkdir(parents=True, exist_ok=True)
            return AsyncQdrantClient(path=str(env.qdrant_path))
        return AsyncQdrantClient(url=env.qdrant_url, timeout=5, check_compatibility=False)

    def describe_mode(self) -> str:
        env = self.env
        db_file = sqlite_file(env.database_url)
        database = f"SQLite ({db_file})" if env.is_sqlite else "PostgreSQL"
        vectors = f"embedded Qdrant ({env.qdrant_path})" if env.embedded_qdrant else "Qdrant server"
        metrics = "Prometheus" if self.prometheus is not None else "no Prometheus (metrics skipped)"
        return (
            f"{'LITE' if env.lite else 'FULL'} mode: database {database}, vectors {vectors}, "
            f"{metrics}; detectors: docker events, "
            f"log watch {'on' if env.log_watch_enabled else 'off'}, "
            f"health probes {'on' if env.health_probe_enabled else 'off'}"
        )

    # ---- lifecycle ----

    async def start(self) -> None:
        log.info("AutoOps starting in %s", self.describe_mode())
        await self.db.create_all()
        await self.settings_store.load()
        await self.projects.load()
        log.info(
            "loaded %d project(s): %s; LLM %s",
            len(self.projects.registry.profiles),
            ", ".join(self.projects.registry.profiles) or "-",
            self.llm.provider,
        )
        try:
            await self.knowledge.ingest_dir(self.env.knowledge_dir)
            await self.knowledge.sync_index()
        except Exception as exc:  # noqa: BLE001
            log.warning("knowledge base not ready (qdrant down?): %s", exc)
        self.settings_store.on_change(
            lambda _s, changed: self.knowledge.on_settings_change(changed)
        )
        assert self.ctx is not None
        checkpointer = await make_checkpointer(self.env.database_url, self.stack)
        self.runner = IncidentRunner(self.ctx, checkpointer)
        self.incidents = IncidentService(
            self.db, self.bus, lambda: self.projects.registry, self.runner.start
        )
        if self.docker is not None and self.env.docker_events_enabled:
            watcher = DockerEventsWatcher(
                self.docker,
                lambda: self.projects.registry,
                self.incidents.ingest_alerts,
                self.disruptions,
                lambda: self.settings.dedupe_window_minutes,
            )
            self.tasks.append(asyncio.create_task(watcher.run(), name="docker-events"))
        if self.docker is not None and self.env.service_monitor_interval_seconds > 0:
            monitor = ServiceMonitor(
                self.docker,
                lambda: self.projects.registry,
                self.bus,
                self.open_incident_counts,
                self.env.service_monitor_interval_seconds,
            )
            self.tasks.append(asyncio.create_task(monitor.run(), name="service-monitor"))
        if self.docker is not None and self.env.log_watch_enabled:
            self.log_watcher = LogWatcher(
                self.docker,
                lambda: self.projects.registry,
                self.incidents.ingest_alerts,
                self.disruptions,
                interval=self.env.log_watch_interval_seconds,
                threshold=self.env.log_error_burst_threshold,
                window=self.env.log_error_burst_window_seconds,
            )
            self.tasks.append(asyncio.create_task(self.log_watcher.run(), name="log-watcher"))
        if self.env.health_probe_enabled:
            self.health_watcher = HealthProbeWatcher(
                self.docker,
                lambda: self.projects.registry,
                self.incidents.ingest_alerts,
                self.prober,
                self.disruptions,
                interval=self.env.health_probe_interval_seconds,
                failures=self.env.health_probe_failures,
                timeout=self.env.health_probe_timeout_seconds,
            )
            self.tasks.append(asyncio.create_task(self.health_watcher.run(), name="health-prober"))
        self.pr_watcher = PullRequestWatcher(self.ctx, self.env.pr_watch_interval_seconds)
        self.deployments = DeploymentRunner(self)
        await self.deployments.recover()
        if self.env.pr_watch_interval_seconds > 0:
            self.tasks.append(asyncio.create_task(self.pr_watcher.run(), name="pr-watcher"))
        await self.join_all_networks()
        await self._start_pending()

    async def join_project_networks(self, profile: ProjectProfile) -> list[str]:
        """Connect AutoOps to the project's Docker networks (when AUTO_JOIN_NETWORKS is on).
        Failures are logged, never raised."""
        if not self.env.auto_join_networks:
            return []
        return await auto_join(self.docker, profile)

    async def join_all_networks(self) -> None:
        if not self.env.auto_join_networks or self.docker is None:
            return
        for profile in self.projects.registry.enabled():
            await self.join_project_networks(profile)

    async def _start_pending(self) -> None:
        """Incidents created but never investigated (e.g. crash right after ingestion)."""
        assert self.runner is not None
        async with self.db.session() as session:
            stmt = select(Incident.id).where(
                Incident.status == IncidentStatus.OPEN,
                (Incident.run_count == 0) | Incident.run_count.is_(None),
            )
            pending = list((await session.execute(stmt)).scalars())
        for incident_id in pending:
            await self.runner.start(incident_id)

    async def stop(self) -> None:
        if self.deployments is not None:
            await self.deployments.stop()
        for task in self.tasks:
            task.cancel()
        for task in self.tasks:
            with contextlib.suppress(BaseException):
                await task
        if self.runner is not None:
            await self.runner.shutdown()
        await self.chaos.aclose()
        await asyncio.to_thread(self.llm.tracer.flush)
        with contextlib.suppress(Exception):
            await self.qdrant.close()
        await self.stack.aclose()
        await self.http.aclose()
        await self.db.dispose()

    async def open_incident_counts(self, project: str) -> dict[str, int]:
        async with self.db.session() as session:
            stmt = (
                select(Incident.service, func.count(Incident.id))
                .where(Incident.project == project, Incident.status.in_(ACTIVE_STATUSES))
                .group_by(Incident.service)
            )
            return {str(s): int(n) for s, n in (await session.execute(stmt)).all() if s}
