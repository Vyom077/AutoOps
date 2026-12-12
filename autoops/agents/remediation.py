"""Policy gate, human approval (LangGraph interrupt), executor, verifier and escalation."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

from langgraph.types import interrupt

from autoops.audit import audit
from autoops.config import Mode
from autoops.db import ActionStatus, IncidentStatus, StepStatus, now
from autoops.graph.context import GraphContext
from autoops.graph.state import IncidentState
from autoops.remediation import policy
from autoops.schemas import Evidence
from autoops.tools.prometheus import PrometheusError, recovery_check

log = logging.getLogger(__name__)

FINAL_STATUSES = (IncidentStatus.RESOLVED, IncidentStatus.ESCALATED)


def _current_action_id(state: IncidentState) -> str | None:
    plan = state.get("plan") or []
    idx = state.get("current", 0)
    return plan[idx] if idx < len(plan) else None


async def _stop_test_incident(
    ctx: GraphContext, state: IncidentState, current: Any
) -> dict[str, Any]:
    """Readiness test incident (labels.test = "true"): the agents investigate and plan, but
    nothing is executed. Every proposed action is rejected and no one is notified."""
    return await _plan_only(
        ctx,
        state,
        title="Test incident: plan only",
        intro="This is a test incident from the readiness checklist: nothing was executed.\n",
        result="test incident",
        outcome="test",
        audit_detail="plan only",
    )


async def _plan_only(
    ctx: GraphContext,
    state: IncidentState,
    *,
    title: str,
    intro: str,
    result: str,
    outcome: str,
    audit_detail: str,
    notify: bool = False,
) -> dict[str, Any]:
    """Show what would be proposed, execute nothing, leave the incident to a human."""
    inc = state["incident"]
    run = state.get("run", 1)
    plan = state.get("plan") or []
    lines: list[str] = []
    for action_id in plan:
        action = await ctx.get_action(action_id)
        if action is None:
            continue
        lines.append(f"- `{action.action}` on `{action.target}`: {action.reason}")
        if action.status in (ActionStatus.PROPOSED, ActionStatus.AWAITING_APPROVAL):
            await ctx.update_action(
                action.id,
                status=ActionStatus.REJECTED,
                result=result,
                decided_by="autoops",
                decided_at=now(),
            )
    async with ctx.step(inc["id"], run, "policy", title) as step:
        step.summary = (
            intro
            + ("Plan that would have been proposed:\n" + "\n".join(lines) if lines else "")
            + ("" if lines else "No remediation would have been proposed.")
        )
    await ctx.update_incident(inc["id"], status=IncidentStatus.ESCALATED)
    await audit(
        ctx.db,
        "autoops",
        "plan_only",
        inc.get("project") or "",
        audit_detail,
        inc["id"],
    )
    if notify and lines:
        await ctx.notifier.notify(
            f":eyes: *Observe mode* ({inc.get('project')}/{inc.get('service')}) — {inc['title']}\n"
            "AutoOps did not act. It would have proposed:\n" + "\n".join(lines),
            inc["id"],
        )
    return {"gate": "stopped", "outcome": outcome}


async def policy_node(ctx: GraphContext, state: IncidentState) -> dict[str, Any]:
    inc = state["incident"]
    run = state.get("run", 1)
    current = await ctx.get_incident(inc["id"])
    if current is None or current.status in FINAL_STATUSES:
        return {"gate": "stopped"}
    if (current.labels or {}).get("test") == "true":
        return await _stop_test_incident(ctx, state, current)
    if policy.effective_mode(ctx.profile(inc.get("project")), ctx.settings) == Mode.OBSERVE:
        return await _plan_only(
            ctx,
            state,
            title="Observe mode: plan only",
            intro=(
                "Observe mode is on for this project: AutoOps investigates and proposes, but "
                "never acts. Nothing was executed.\n"
            ),
            result="observe mode: not executed",
            outcome="observed",
            audit_detail="observe mode",
            notify=True,
        )
    action_id = _current_action_id(state)
    if action_id is None:
        return {"gate": "exhausted"}
    action = await ctx.get_action(action_id)
    profile = ctx.profile(inc.get("project"))
    if action is None or profile is None:
        return {"gate": "exhausted"}
    async with ctx.step(
        inc["id"], run, "policy", f"Policy check: {action.action} on {action.target}"
    ) as step:
        if profile.rule_for(action.action, action.target) is None:
            # the allowlist changed since planning
            await ctx.update_action(
                action.id,
                status=ActionStatus.REJECTED,
                result="no longer allowlisted",
                decided_by="autoops",
                decided_at=now(),
            )
            step.summary = f"`{action.action}` on `{action.target}` is no longer allowlisted."
            return {"gate": "skip"}
        # Same root cause, different alert: if a sibling incident already ran an equivalent
        # fix on this target moments ago, do not repeat it - just verify recovery.
        sibling = await ctx.recent_sibling_fix(
            inc["id"], inc.get("project"), action.action, action.target
        )
        if sibling is None and action.action in ("start_container", "restart_container"):
            other = "restart_container" if action.action == "start_container" else "start_container"
            sibling = await ctx.recent_sibling_fix(
                inc["id"], inc.get("project"), other, action.target
            )
        if sibling is not None:
            note = (
                f"not needed: `{sibling.action}` on `{sibling.target}` already ran for "
                f"incident {sibling.incident_id[:8]}"
            )
            await ctx.update_action(
                action.id,
                status=ActionStatus.REJECTED,
                result=note,
                decided_by="autoops",
                decided_at=now(),
            )
            await ctx.update_incident(
                inc["id"],
                labels={**(current.labels or {}), "linked_incident": sibling.incident_id},
            )
            step.summary = (
                f"Linked to incident `{sibling.incident_id[:8]}`: same root cause, "
                f"`{sibling.action}` on `{sibling.target}` already succeeded. Verifying only."
            )
            return {
                "gate": "linked",
                "executed": {"ok": True, "action_id": action.id, "linked": True},
            }
        decision = policy.decide(
            profile=profile,
            action=action.action,
            target=action.target,
            settings=ctx.settings,
            auto_actions_last_hour=await ctx.auto_actions_last_hour(),
        )
        mode = policy.effective_mode(profile, ctx.settings)
        step.evidence.append(
            Evidence(
                kind="event",
                title="Policy inputs",
                content=(
                    f"mode={mode.value}, approval={action.approval}, risk={action.risk}, "
                    f"kill-switch={'on' if ctx.settings.auto_remediation_enabled else 'off'}, "
                    f"limit={ctx.settings.max_auto_actions_per_hour}/h"
                ),
            )
        )
        if decision.auto:
            await ctx.update_action(
                action.id, status=ActionStatus.APPROVED, decided_by="autoops", decided_at=now()
            )
            step.summary = f"Auto-approved: {decision.reason}."
            return {"gate": "execute"}
        await ctx.update_action(action.id, status=ActionStatus.AWAITING_APPROVAL)
        await ctx.update_incident(inc["id"], status=IncidentStatus.AWAITING_APPROVAL)
        step.summary = f"Waiting for a human: {decision.reason}.\n`{action.dry_run}`"
    await ctx.notifier.notify(
        f":hand: *Approval needed* for `{action.action}` on `{action.target}` "
        f"({action.risk} risk) — {inc['title']}\n{action.reason}",
        inc["id"],
    )
    return {"gate": "await"}


async def approval_node(ctx: GraphContext, state: IncidentState) -> dict[str, Any]:
    """Pause until a human approves/rejects. Nothing runs before `interrupt()` on purpose:
    the node re-executes from the top when the graph is resumed."""
    decision = interrupt(
        {"incident_id": state["incident"]["id"], "action_id": _current_action_id(state)}
    )
    if not isinstance(decision, dict):
        decision = {"approved": bool(decision)}
    return {"decision": decision}


async def next_action_node(ctx: GraphContext, state: IncidentState) -> dict[str, Any]:
    return {"current": state.get("current", 0) + 1}


async def executor_node(ctx: GraphContext, state: IncidentState) -> dict[str, Any]:
    inc = state["incident"]
    run = state.get("run", 1)
    action_id = _current_action_id(state) or state.get("resume_action_id")
    action = await ctx.get_action(action_id) if action_id else None
    profile = ctx.profile(inc.get("project"))
    if action is None or profile is None:
        return {"executed": {"ok": False, "message": "action not found"}}
    await ctx.update_incident(inc["id"], status=IncidentStatus.REMEDIATING)
    await ctx.update_action(action.id, status=ActionStatus.EXECUTING)
    async with ctx.step(
        inc["id"], run, "executor", f"Executing {action.action} on {action.target}"
    ) as step:
        started = time.perf_counter()
        result = await ctx.executor.execute(action.action, action.target, action.params, profile)
        elapsed = time.perf_counter() - started
        await ctx.update_action(
            action.id,
            status=ActionStatus.SUCCEEDED if result.ok else ActionStatus.FAILED,
            result=result.message,
            executed_at=now(),
        )
        step.summary = (
            f"{'✅' if result.ok else '❌'} {result.message} ({elapsed:.1f} s)\n`{action.dry_run}`"
        )
        step.evidence.append(
            Evidence(kind="event", title=f"{action.action} result", content=result.message)
        )
        if not result.ok:
            step.status = StepStatus.FAILED
    await audit(
        ctx.db,
        "autoops",
        f"execute:{action.action}",
        f"{inc.get('project')}/{action.target}",
        f"{'ok' if result.ok else 'failed'}: {result.message} (approved by {action.decided_by})",
        inc["id"],
    )
    return {
        "executed": {
            "ok": result.ok,
            "message": result.message,
            "rollback": result.rollback,
            "action_id": action.id,
            # A pull request fixes nothing until a human merges it: hand over, don't verify.
            "handoff": bool(result.ok and action.action == "open_pull_request"),
        }
    }


async def handoff_node(ctx: GraphContext, state: IncidentState) -> dict[str, Any]:
    """A fix pull request is open. The incident stays open for a human to review and merge."""
    inc = state["incident"]
    run = state.get("run", 1)
    message = (state.get("executed") or {}).get("message", "")
    match = re.search(r"https?://\S+", message)
    pr_url = match.group(0) if match else ""
    async with ctx.step(inc["id"], run, "policy", "Handed to a human: review the fix PR") as step:
        step.summary = (
            "A fix pull request is open"
            + (f": {pr_url}" if pr_url else "")
            + ".\nThe bug stays live until a human reviews and merges it, so AutoOps does not "
            "mark this incident resolved. Resolve it after the merge and deploy."
        )
    current = await ctx.get_incident(inc["id"])
    labels = dict((current.labels if current else None) or {})
    if pr_url:
        labels["pull_request"] = pr_url
        acted = await ctx.get_action((state.get("executed") or {}).get("action_id") or "")
        sig = (acted.params or {}).get("signature") if acted else None
        if sig:
            labels["pr_signature"] = sig
    profile = ctx.profile(inc.get("project"))
    svc = profile.services.get(inc.get("service") or "") if profile else None
    if svc is not None and ctx.docker is not None:
        try:
            info = await ctx.docker.container_info(svc.container)
            if info is not None and info.image_id:
                labels["pr_image_id"] = info.image_id  # lets the PR watcher notice a redeploy
        except Exception:  # noqa: BLE001
            pass
    await ctx.update_incident(inc["id"], status=IncidentStatus.ESCALATED, labels=labels)
    await audit(
        ctx.db, "autoops", "handoff", inc.get("project") or "", f"fix PR: {pr_url or message}",
        inc["id"],
    )  # fmt: skip
    await ctx.notifier.notify(
        f":memo: *Fix PR opened*, needs your review: {inc['title']}\n{pr_url}", inc["id"]
    )
    return {"outcome": "handed_off"}


async def _checks(ctx: GraphContext, state: IncidentState, target: str) -> tuple[bool, list[str]]:
    """One verification pass. Returns (all_ok, details)."""
    inc = state["incident"]
    profile = ctx.profile(inc.get("project"))
    details: list[str] = []
    ok = True
    services = [target]
    if inc.get("service") and inc["service"] != target:
        services.append(inc["service"])
    for name in services:
        svc = profile.services.get(name) if profile else None
        if svc is None:
            continue
        probe = await ctx.prober.probe_service(ctx.docker, svc)
        details.append(f"{'✅' if probe.ok else '❌'} {name}: {probe.detail}")
        ok = ok and probe.ok
    incident = await ctx.get_incident(inc["id"])
    source_resolved = incident is not None and incident.source_resolved_at is not None
    if source_resolved:
        details.append(f"✅ alert source reported {inc['alert_name']} resolved")
    prom = ctx.prometheus
    if prom is not None and inc.get("project"):
        try:
            if inc["source"] in ("alertmanager", "grafana") and not source_resolved:
                firing = await prom.firing_alerts(
                    inc["alert_name"], inc.get("project"), inc.get("service")
                )
                details.append(
                    f"{'❌' if firing else '✅'} {inc['alert_name']} firing series: {firing}"
                )
                ok = ok and firing == 0
            check = recovery_check(inc["alert_name"], inc["project"], inc.get("service") or "")
            if check is not None:
                promql, limit = check
                value = await prom.query_value(promql)
                if value is not None:
                    good = value <= limit
                    details.append(f"{'✅' if good else '❌'} metric {value:.3g} (limit {limit})")
                    ok = ok and good
        except PrometheusError as exc:
            details.append(f"⚠️ Prometheus unavailable, skipped alert/metric recheck ({exc})")
    return ok, details


async def recovery_checks(ctx: GraphContext, incident: Any) -> tuple[bool, list[str]]:
    """Is the incident's service healthy and its alert quiet? Used after a human merges a fix."""
    state: IncidentState = {
        "incident": {
            "id": incident.id,
            "project": incident.project,
            "service": incident.service,
            "alert_name": incident.alert_name,
            "source": incident.source,
        }
    }
    return await _checks(ctx, state, incident.service or "")


async def verifier_node(ctx: GraphContext, state: IncidentState) -> dict[str, Any]:
    inc = state["incident"]
    run = state.get("run", 1)
    executed = state.get("executed") or {}
    action = await ctx.get_action(executed.get("action_id") or _current_action_id(state) or "")
    target = action.target if action else (inc.get("service") or "")
    await ctx.update_incident(inc["id"], status=IncidentStatus.VERIFYING)
    timeout = ctx.settings.verification_timeout_seconds
    async with ctx.step(inc["id"], run, "verifier", f"Verifying recovery of {target}") as step:
        await asyncio.sleep(ctx.env.verification_settle_seconds)
        deadline = time.monotonic() + timeout
        attempt = 0
        ok, details = False, []
        while True:
            attempt += 1
            ok, details = await _checks(ctx, state, target)
            if ok or time.monotonic() >= deadline:
                break
            await asyncio.sleep(min(ctx.env.verification_poll_seconds, timeout))
        step.evidence.append(
            Evidence(kind="health", title=f"Checks (attempt {attempt})", content="\n".join(details))
        )
        if ok:
            step.summary = f"Recovered after {attempt} check(s).\n" + "\n".join(details)
        else:
            step.status = StepStatus.FAILED
            step.summary = f"Still failing after {timeout} s.\n" + "\n".join(details)
    if executed.get("linked"):
        pass  # the action belongs to a sibling incident; nothing of ours to mark
    elif action is not None and not ok:
        status = ActionStatus.FAILED
        note = f"{action.result or ''}\nverification failed after {timeout} s"
        profile = ctx.profile(inc.get("project"))
        if executed.get("rollback") and profile is not None:
            rb = await ctx.executor.rollback(
                action.action, action.target, executed["rollback"], profile
            )
            note += f"\nrollback: {rb.message}"
            if rb.ok:
                status = ActionStatus.ROLLED_BACK
        await ctx.update_action(action.id, status=status, result=note.strip())
    elif action is not None:
        await ctx.update_action(action.id, result=f"{action.result or ''}\nverified".strip())
    return {"verified": {"ok": ok, "detail": "\n".join(details)}}


async def escalate_node(ctx: GraphContext, state: IncidentState) -> dict[str, Any]:
    inc = state["incident"]
    run = state.get("run", 1)
    current = await ctx.get_incident(inc["id"])
    if current is not None and current.status in FINAL_STATUSES:
        return {"outcome": current.status}
    plan = state.get("plan") or []
    category = (state.get("rca") or {}).get("category")
    if not plan and state.get("eval_rejected"):
        reason = "the diagnosis failed its quality check"
    elif not plan and category == "code_bug":
        note = state.get("codefix_note") or ""
        reason = "the root cause is in the code, which no runtime action can fix"
        reason += (
            f"; no fix pull request could be prepared: {note}"
            if note
            else "; a code change is needed"
        )
    elif not plan:
        reason = "no allowlisted remediation fits the root cause"
    elif (state.get("verified") or {}).get("ok") is False:
        reason = "remediation did not restore the service"
    else:
        reason = "all proposed actions were rejected or failed"
    async with ctx.step(inc["id"], run, "policy", "Escalating to a human") as step:
        step.summary = f"Escalated: {reason}. A human needs to take over."
    await ctx.update_incident(inc["id"], status=IncidentStatus.ESCALATED)
    await audit(ctx.db, "autoops", "escalate", inc.get("project") or "", reason, inc["id"])
    await ctx.notifier.notify(f":rotating_light: *Escalated* {inc['title']} — {reason}", inc["id"])
    return {"outcome": "escalated", "escalation_reason": reason}
