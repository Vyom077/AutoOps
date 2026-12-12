"""Runs one graph per incident as a background task; resumes paused graphs on approval."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import select

from autoops.db import (
    SQLITE_BUSY_TIMEOUT_MS,
    Incident,
    IncidentStatus,
    RemediationAction,
    sqlite_file,
)
from autoops.graph.builder import build_graph
from autoops.graph.context import GraphContext
from autoops.graph.state import IncidentState
from autoops.observability import get_tracer

log = logging.getLogger(__name__)


async def make_sqlite_checkpointer(path: Path, stack: AsyncExitStack) -> Any:
    """Durable LangGraph checkpoints in a SQLite file (pending approvals survive a restart).

    A separate file next to the main database, so checkpoint writes never contend with it.
    """
    import aiosqlite
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    path.parent.mkdir(parents=True, exist_ok=True)
    conn = await aiosqlite.connect(path, timeout=SQLITE_BUSY_TIMEOUT_MS / 1000)
    stack.push_async_callback(conn.close)
    await conn.execute("PRAGMA journal_mode=WAL")
    await conn.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
    await conn.execute("PRAGMA synchronous=NORMAL")
    saver = AsyncSqliteSaver(conn)
    await saver.setup()
    return saver


async def make_checkpointer(database_url: str, stack: AsyncExitStack) -> Any:
    """SQLite checkpointer in lite mode, Postgres in production (both durable approvals)."""
    if database_url.startswith("sqlite"):
        db_file = sqlite_file(database_url)
        if db_file is None:
            return InMemorySaver()
        return await make_sqlite_checkpointer(
            db_file.with_name(f"{db_file.stem}-checkpoints{db_file.suffix}"), stack
        )
    if not database_url.startswith("postgresql"):
        return InMemorySaver()
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    conninfo = "postgresql://" + database_url.split("://", 1)[1]
    pool: AsyncConnectionPool = AsyncConnectionPool(
        conninfo,
        max_size=10,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )
    await pool.open()
    stack.push_async_callback(pool.close)
    saver = AsyncPostgresSaver(pool)  # type: ignore[arg-type]
    await saver.setup()
    return saver


def incident_snapshot(row: Incident) -> dict[str, Any]:
    return {
        "id": row.id,
        "title": row.title,
        "alert_name": row.alert_name,
        "project": row.project,
        "service": row.service,
        "severity": row.severity,
        "source": row.source,
        "summary": row.summary or "",
        "description": row.description or "",
        "labels": row.labels or {},
        "alert_count": row.alert_count or 1,
        "started_at": row.started_at.isoformat() if row.started_at else None,
    }


class IncidentRunner:
    def __init__(self, ctx: GraphContext, checkpointer: Any):
        self.ctx = ctx
        self.checkpointer = checkpointer
        self.graph = build_graph(ctx, checkpointer)
        self._tasks: dict[str, asyncio.Task[Any]] = {}

    @staticmethod
    def config(thread_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": thread_id}, "recursion_limit": 60}

    def is_running(self, incident_id: str) -> bool:
        task = self._tasks.get(incident_id)
        return task is not None and not task.done()

    async def start(self, incident_id: str) -> None:
        """Start a fresh investigation run (cancels a running one for the same incident)."""
        await self.cancel(incident_id)
        async with self.ctx.db.session() as session:
            row = await session.get(Incident, incident_id)
            if row is None:
                raise KeyError(incident_id)
            row.run_count = (row.run_count or 0) + 1
            row.graph_thread_id = f"{incident_id}:{row.run_count}"
            # a new run replaces the previous run's analysis (older steps/actions stay in the
            # database tagged with their run number; IncidentDetail shows the latest run only)
            row.rca = None
            row.similar_postmortems = []
            row.postmortem_id = None
            await session.commit()
            state: IncidentState = {
                "incident": incident_snapshot(row),
                "run": row.run_count,
                "evidence_steps": [],
            }
            thread_id = row.graph_thread_id
        self._spawn(incident_id, state["incident"], state["run"], state, self.config(thread_id))

    async def resume(self, incident_id: str, action_id: str, decision: dict[str, Any]) -> None:
        """Continue a graph paused at the approval gate with the human decision."""
        await self._wait_task(incident_id)
        incident = await self.ctx.get_incident(incident_id)
        if incident is None or not incident.graph_thread_id:
            return
        cfg = self.config(incident.graph_thread_id)
        snapshot = await self.graph.aget_state(cfg)
        pending = [
            i
            for i in (snapshot.interrupts or ())
            if isinstance(i.value, dict) and i.value.get("action_id") == action_id
        ]
        if pending:
            self._spawn(
                incident_id,
                incident_snapshot(incident),
                incident.run_count or 1,
                Command(resume=decision),
                cfg,
            )
            return
        # No checkpoint (e.g. in-memory checkpointer after a restart): rebuild from the database.
        log.warning("no paused graph for incident %s; resuming from database state", incident_id)
        await self._resume_from_db(incident, action_id, decision)

    async def _resume_from_db(
        self, incident: Incident, action_id: str, decision: dict[str, Any]
    ) -> None:
        run = incident.run_count or 1
        async with self.ctx.db.session() as session:
            actions = list(
                (
                    await session.execute(
                        select(RemediationAction)
                        .where(
                            RemediationAction.incident_id == incident.id,
                            RemediationAction.run == run,
                        )
                        .order_by(RemediationAction.created_at)
                    )
                ).scalars()
            )
        plan = [a.id for a in actions]
        if action_id not in plan:
            return
        idx = plan.index(action_id)
        thread_id = f"{incident.id}:{run}:resume:{action_id[:8]}"
        await self.ctx.update_incident(incident.id, graph_thread_id=thread_id)
        state: IncidentState = {
            "incident": incident_snapshot(incident),
            "run": run,
            "rca": incident.rca or {},
            "plan": plan,
            "current": idx if decision.get("approved") else idx + 1,
            "evidence_steps": [],
        }
        if decision.get("approved"):
            state["entry"] = "executor"
            state["resume_action_id"] = action_id
        else:  # rejected: continue with the next proposed action via the policy gate
            state["entry"] = "policy"
        self._spawn(incident.id, state["incident"], run, state, self.config(thread_id))

    async def _invoke(
        self, incident: dict[str, Any], run: int, graph_input: Any, config: dict[str, Any]
    ) -> None:
        """Run the graph inside the trace of this incident run (one tree, also after approval)."""
        target = incident.get("service") or incident.get("project") or "unknown"
        with get_tracer(self.ctx.env).trace(
            f"incident: {incident.get('alert_name')} on {target}",
            session_id=incident["id"],
            seed=f"{incident['id']}:{run}",
            metadata={"incident_id": incident["id"], "run": run},
            input={k: incident.get(k) for k in ("alert_name", "service", "severity", "summary")},
        ) as span:
            state = await self.graph.ainvoke(graph_input, config) or {}
            rca = state.get("rca") or {}
            span.update(
                output={
                    "root_cause": rca.get("root_cause"),
                    "outcome": state.get("outcome") or "waiting for human approval",
                }
            )

    def _spawn(
        self,
        incident_id: str,
        incident: dict[str, Any],
        run: int,
        graph_input: Any,
        config: dict[str, Any],
    ) -> None:
        coro = self._invoke(incident, run, graph_input, config)
        task = asyncio.create_task(self._guard(incident_id, coro), name=f"incident-{incident_id}")
        self._tasks[incident_id] = task

    async def _guard(self, incident_id: str, coro: Any) -> None:
        try:
            await coro
        except asyncio.CancelledError:
            log.info("investigation of %s cancelled", incident_id)
            raise
        except Exception as exc:
            log.exception("investigation of %s crashed", incident_id)
            with contextlib.suppress(Exception):
                incident = await self.ctx.get_incident(incident_id)
                if incident is not None and incident.status not in (
                    IncidentStatus.RESOLVED,
                    IncidentStatus.ESCALATED,
                ):
                    await self.ctx.update_incident(incident_id, status=IncidentStatus.ESCALATED)
                    from autoops.audit import audit

                    await audit(
                        self.ctx.db, "system", "graph_error", "", f"{exc!r}"[:500], incident_id
                    )

    async def _wait_task(self, incident_id: str) -> None:
        task = self._tasks.get(incident_id)
        if task is not None and not task.done():
            with contextlib.suppress(Exception):
                await asyncio.wait_for(asyncio.shield(task), timeout=30)

    async def cancel(self, incident_id: str) -> None:
        task = self._tasks.pop(incident_id, None)
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(BaseException):
                await task

    async def wait_idle(self, timeout: float = 30) -> None:
        """Wait until no investigation is running (used by tests and shutdown)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            running = [t for t in self._tasks.values() if not t.done()]
            if not running:
                return
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError("investigations still running")
            await asyncio.wait(running, timeout=remaining)

    async def shutdown(self) -> None:
        for incident_id in list(self._tasks):
            await self.cancel(incident_id)
