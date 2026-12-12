"""Follows the fix pull requests AutoOps opened.

A merged PR is not a deployed fix, so merging alone never resolves an incident. When a merge is
detected AutoOps records it, then keeps checking that the service is healthy and the alert quiet;
only then does the incident resolve (and its postmortem is written). A PR closed without merging
is recorded and the incident stays with the human.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select

from autoops.agents.postmortem import resolve_node
from autoops.agents.remediation import recovery_checks
from autoops.audit import audit
from autoops.db import Incident, IncidentStatus, now
from autoops.graph.context import GraphContext
from autoops.tools.git import GitError, client_for, parse_pr_url

log = logging.getLogger(__name__)


@dataclass
class PRCheck:
    state: str  # open | merged | closed | unknown
    resolved: bool = False
    detail: str = ""


class PullRequestWatcher:
    def __init__(self, ctx: GraphContext, interval: float):
        self.ctx = ctx
        self.interval = interval

    async def _set_labels(self, incident_id: str, **labels: str) -> None:
        current = await self.ctx.get_incident(incident_id)
        merged = {**((current.labels if current else None) or {}), **labels}
        await self.ctx.update_incident(incident_id, labels=merged)

    async def _note_once(self, inc: Incident, flag: str, agent: str, title: str, text: str) -> None:
        """Add a timeline step the first time only (the watcher polls repeatedly)."""
        if (inc.labels or {}).get(flag):
            return
        await self._set_labels(inc.id, **{flag: "1"})
        async with self.ctx.step(inc.id, inc.run_count or 1, agent, title) as step:
            step.summary = text

    async def _deployed_since(self, inc: Incident, merged_at: datetime | None) -> bool:
        """Is the merged fix actually running? A merge changes the repository, not the running
        service: only a container created after the merge (or running a different image than
        when the PR was opened) carries the new code. Without Docker access we cannot tell."""
        profile = self.ctx.profile(inc.project)
        svc = profile.services.get(inc.service or "") if profile else None
        if svc is None or self.ctx.docker is None:
            return False
        try:
            info = await self.ctx.docker.container_info(svc.container)
        except Exception:  # noqa: BLE001
            return False
        if info is None:
            return False
        recorded = (inc.labels or {}).get("pr_image_id")
        if recorded and info.image_id and info.image_id != recorded:
            return True
        return bool(merged_at and info.created_at and info.created_at > merged_at)

    async def check(self, incident_id: str, deployed: bool = False) -> PRCheck:
        """`deployed=True`: the human says the fix is deployed (skips the container proof)."""
        inc = await self.ctx.get_incident(incident_id)
        if inc is None:
            raise LookupError(incident_id)
        labels = inc.labels or {}
        url = labels.get("pull_request", "")
        if not url:
            return PRCheck("unknown", detail="this incident has no fix pull request")
        if inc.status == IncidentStatus.RESOLVED:
            return PRCheck(
                labels.get("pr_state", "unknown"),
                resolved=True,
                detail="incident is already resolved",
            )
        parsed = parse_pr_url(url)
        profile = self.ctx.profile(inc.project)
        client, reason = client_for(self.ctx.git, profile) if profile is not None else (None, "")
        if parsed is None or client is None:
            return PRCheck(
                "unknown",
                detail=f"cannot look up the pull / merge request: {reason or 'unrecognised URL'}",
            )
        repo_url, number = parsed
        try:
            pr = await client.pull_request(repo_url, number)
        except GitError as exc:
            return PRCheck("unknown", detail=f"{client.label} refused the request: {exc}")
        if pr is None:
            return PRCheck(
                "unknown", detail=f"{client.label} cannot see #{number} (check the token's access)"
            )

        state = "merged" if pr["merged"] else pr["state"]
        await self._set_labels(inc.id, pr_state=state, pr_checked_at=now().isoformat())
        inc = await self.ctx.get_incident(incident_id) or inc
        if state == "open":
            return PRCheck("open", detail=f"PR #{number} is open: waiting for review and merge")
        if state == "closed":
            await self._note_once(
                inc, "pr_closed_noted", "policy", "Fix PR closed without merging",
                f"PR #{number} was closed without being merged, so the bug is still live. "
                "The incident stays open for a human.",
            )  # fmt: skip
            return PRCheck("closed", detail=f"PR #{number} was closed without merging")

        by = f" by {pr['merged_by']}" if pr.get("merged_by") else ""
        if not (inc.labels or {}).get("pr_merged_at"):
            # first time we see the merge: remember what was merged (the deploy builds from it)
            # and tell people, once
            await self._set_labels(
                inc.id,
                pr_merged_at=str(pr.get("merged_at") or now().isoformat()),
                pr_merge_sha=str(pr.get("merge_commit_sha") or ""),
                pr_base_branch=str(pr.get("base_branch") or ""),
            )
            inc = await self.ctx.get_incident(incident_id) or inc
            await self.ctx.notifier.notify(
                f":white_check_mark: *Fix merged*{by}: {inc.title}\nThe fix is not live until it "
                "is deployed. Open the incident and press *Deploy this fix* (or deploy it "
                "yourself).",
                inc.id,
            )
        await self._note_once(
            inc, "pr_merge_noted", "verifier", f"Fix PR #{number} merged",
            f"The fix was merged{by}. Merging does not deploy it: AutoOps now waits for the "
            "service to recover (deploy the change) and resolves this incident when it has.",
        )  # fmt: skip
        await audit(
            self.ctx.db,
            "system",
            "pr_merged",
            inc.project or "",
            f"PR #{number} merged{by}",
            inc.id,
        )
        merged_at = None
        if pr.get("merged_at"):
            merged_at = datetime.fromisoformat(str(pr["merged_at"]).replace("Z", "+00:00"))
        if not deployed and not await self._deployed_since(inc, merged_at):
            return PRCheck(
                "merged",
                detail="merged, but the fix is not deployed yet: no new container has been "
                "created since the merge. Rebuild / redeploy the service (or press the button "
                "to confirm you did)",
            )
        ok, details = await recovery_checks(self.ctx, inc)
        if not ok:
            return PRCheck(
                "merged",
                detail="merged, waiting for the fix to be deployed: " + "; ".join(details[-2:]),
            )
        inc = await self.ctx.get_incident(incident_id) or inc
        await resolve_node(
            self.ctx,
            {
                "incident": {"id": inc.id, "project": inc.project, "title": inc.title},
                "run": inc.run_count or 1,
            },
        )
        return PRCheck("merged", resolved=True, detail="merged, deployed and verified: resolved")

    async def on_merge_event(self, pr_url: str) -> list[str]:
        """A Git host told us this pull / merge request was merged: check its incident now
        instead of waiting for the next poll."""
        wanted = pr_url.strip().rstrip("/")
        async with self.ctx.db.session() as session:
            rows = list(
                (
                    await session.execute(
                        select(Incident).where(Incident.status == IncidentStatus.ESCALATED)
                    )
                ).scalars()
            )
        ids = [
            r.id
            for r in rows
            if str((r.labels or {}).get("pull_request", "")).rstrip("/") == wanted
        ]
        for incident_id in ids:
            try:
                await self.check(incident_id)
            except Exception as exc:  # noqa: BLE001
                log.warning("PR check (webhook) for %s failed: %s", incident_id, exc)
        return ids

    async def tick(self) -> int:
        async with self.ctx.db.session() as session:
            rows = list(
                (
                    await session.execute(
                        select(Incident).where(Incident.status == IncidentStatus.ESCALATED)
                    )
                ).scalars()
            )
        watched = [
            r.id for r in rows
            if (r.labels or {}).get("pull_request") and (r.labels or {}).get("pr_state") != "closed"
        ]  # fmt: skip
        for incident_id in watched:
            try:
                await self.check(incident_id)
            except Exception as exc:  # noqa: BLE001
                log.warning("PR check for %s failed: %s", incident_id, exc)
        return len(watched)

    async def run(self) -> None:
        while True:
            await asyncio.sleep(self.interval)
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("PR watcher tick failed: %s", exc)
