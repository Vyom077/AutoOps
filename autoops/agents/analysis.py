"""Root cause (the triage agent, with a rule-based fallback) and remediation planner."""

from __future__ import annotations

import json
import logging
from typing import Any

from pydantic import BaseModel

from autoops.agents import heuristics as h
from autoops.agents.codefix import generate_code_fix
from autoops.db import EvalRunRecord, RemediationAction
from autoops.graph.context import GraphContext
from autoops.graph.state import IncidentState
from autoops.remediation.catalog import CATALOG, get_spec, with_defaults
from autoops.remediation.executor import describe
from autoops.remediation.policy import effective_approval
from autoops.schemas import RCA, Evidence
from autoops.triage_agent.agent import diagnose, evaluate

log = logging.getLogger(__name__)

PLAN_SYSTEM = """You are the remediation planner of AutoOps. Choose up to 3 actions, best first,
that fix the root cause. You may ONLY choose (action, target) pairs from the allowlist given.
Prefer the least risky action likely to work. params_json is a JSON object string with the
action's parameters (e.g. {"pattern": "*"} or {} when none). Return an empty list if no
allowlisted action would help (the incident is then escalated to a human)."""


class PlannedAction(BaseModel):
    action: str
    target: str
    params_json: str
    reason: str


class PlanOut(BaseModel):
    actions: list[PlannedAction]


def evidence_digest(state: IncidentState, max_chars: int = 14000) -> str:
    inc = state["incident"]
    parts = [
        f"Alert: {inc['alert_name']} (severity {inc['severity']}, source {inc['source']})",
        f"Project: {inc.get('project')} / service: {inc.get('service')}",
        f"Summary: {inc.get('summary')}\nDescription: {inc.get('description')}",
        f"Labels: {json.dumps(inc.get('labels') or {})}",
    ]
    for key in ("triage", "logs", "metrics", "changes", "knowledge"):
        data = state.get(key) or {}
        if data:
            parts.append(f"## {key}\n{json.dumps(data, default=str)[:3500]}")
    return "\n\n".join(parts)[:max_chars]


async def rca_agent(ctx: GraphContext, state: IncidentState) -> dict[str, Any]:
    inc = state["incident"]
    run = state.get("run", 1)
    profile = ctx.profile(inc.get("project"))
    async with ctx.step(inc["id"], run, "rca", "Determining the root cause") as step:
        heuristic = h.offline_rca(
            alert_name=inc["alert_name"],
            service=inc.get("service"),
            profile=profile,
            logs=state.get("logs") or {},
            metrics=state.get("metrics") or {},
            changes=state.get("changes") or {},
            knowledge=state.get("knowledge") or {},
        )
        rca = dict(heuristic)
        services = list(profile.services) if profile else []
        evidence = evidence_digest(state)
        diagnosis = await diagnose(ctx, state, heuristic=heuristic, evidence=evidence)
        graded = None
        if diagnosis is not None:
            rca = dict(diagnosis.rca)
            step.model, step.tokens = diagnosis.model, diagnosis.tokens
            graded = evaluate(ctx, diagnosis, evidence=evidence, services=services)
        rca["evidence_refs"] = list(state.get("evidence_steps") or [])
        validated = RCA.model_validate(rca)
        step.summary = (
            f"**{validated.root_cause}**\n"
            f"Category `{validated.category}` · confidence {validated.confidence:.0%} · "
            f"affected: {', '.join(validated.affected_services) or '-'}"
        )
        step.evidence.append(
            Evidence(kind="event", title="Root cause analysis", content=validated.explanation)
        )
        if diagnosis is not None and graded is not None:
            rejected = "" if graded.passed else "; ".join(graded.reasons) or "low score"
            checks = f"score {graded.score:.2f}, {'passed' if graded.passed else 'failed'}"
            step.summary += f"\nQuality check: {checks}"
            step.evidence.append(
                Evidence(
                    kind="event",
                    title="Quality check",
                    content="\n".join(
                        [checks, *graded.reasons, "Lookups: " + ", ".join(diagnosis.tool_calls)]
                    ),
                )
            )
            async with ctx.db.session() as session:
                session.add(
                    EvalRunRecord(
                        incident_id=inc["id"],
                        trace_id=diagnosis.trace_id,
                        model=diagnosis.model,
                        score=graded.score,
                        passed=graded.passed,
                        reasons=list(graded.reasons),
                    )
                )
                await session.commit()
        else:
            rejected = ""
            if ctx.llm.online:  # never let a rule-based answer pass for the model's
                reason = ctx.llm.last_error or "the model gave no answer"
                step.summary += f"\n**Rule-based result:** the AI diagnosis failed ({reason})."
    rca_json = validated.model_dump(mode="json")
    await ctx.update_incident(inc["id"], rca=rca_json)
    ctx.bus.publish("rca.ready", {"incident_id": inc["id"], "rca": rca_json})
    return {"rca": rca_json, "eval_rejected": rejected}


def _allowlist_text(ctx: GraphContext, project: str) -> tuple[list[dict[str, Any]], str]:
    profile = ctx.profile(project)
    assert profile is not None
    pairs = []
    for rule in profile.remediation:
        for target in rule.targets:
            spec = CATALOG[rule.action]
            pairs.append(
                {
                    "action": rule.action,
                    "target": target,
                    "risk": spec.risk,
                    "approval": effective_approval(profile, rule.action, target).value,
                    "description": spec.description,
                    "params_schema": spec.params_schema.get("properties", {}),
                }
            )
    return pairs, json.dumps(pairs, indent=1)


async def planner_agent(ctx: GraphContext, state: IncidentState) -> dict[str, Any]:
    inc = state["incident"]
    run = state.get("run", 1)
    profile = ctx.profile(inc.get("project"))
    rca = state.get("rca") or {}
    action_ids: list[str] = []
    codefix_note = ""
    async with ctx.step(inc["id"], run, "planner", "Planning remediation") as step:
        if profile is None:
            step.summary = "Project is not onboarded: no allowlisted actions. Escalating."
            return {"plan": [], "current": 0}
        if state.get("eval_rejected"):
            step.summary = (
                "The diagnosis failed its quality check, so no action is proposed: "
                f"{state['eval_rejected']}. Escalating."
            )
            return {"plan": [], "current": 0}
        changes = state.get("changes") or {}
        heuristic = h.allowlisted(
            h.candidate_actions(
                rca=rca,
                service=inc.get("service"),
                profile=profile,
                changes=changes,
                datastores=(state.get("metrics") or {}).get("datastores"),
                logs_signals=(state.get("logs") or {}).get("signals"),
            ),
            profile,
        )
        plan = heuristic
        if ctx.llm.online and profile.remediation:
            pairs, allow_text = _allowlist_text(ctx, profile.project)
            user = (
                f"## Root cause\n{json.dumps(rca)}\n\n## Allowlist\n{allow_text}\n\n"
                f"## Heuristic suggestion\n{json.dumps(heuristic)}\n\n"
                f"{evidence_digest(state, 6000)}"
            )
            result = await ctx.llm.structured("reasoning", PLAN_SYSTEM, user, PlanOut)
            if result is not None:
                step.model, step.tokens = result.model, result.tokens
                llm_plan = []
                for item in result.value.actions:
                    try:
                        params = json.loads(item.params_json or "{}")
                    except ValueError:
                        params = {}
                    if not isinstance(params, dict):
                        params = {}
                    llm_plan.append(
                        {
                            "action": item.action,
                            "target": item.target,
                            "params": params,
                            "reason": item.reason,
                        }
                    )
                valid = h.allowlisted(llm_plan, profile)
                dropped = len(llm_plan) - len(valid)
                if dropped:
                    log.warning("planner dropped %d non-allowlisted action(s)", dropped)
                if rca.get("category") == "code_bug":
                    # restarts only mask a code bug (and get falsely credited when the
                    # traffic that triggers it stops); keep code-level actions only
                    valid = [p for p in valid if p["action"] == "open_pull_request"]
                if valid:
                    plan = valid
        # code bug: optionally add a pull request with a generated fix
        if (
            rca.get("category") == "code_bug"
            and inc.get("service")
            and profile.rule_for("open_pull_request", inc["service"]) is not None
            and not any(p["action"] == "open_pull_request" for p in plan)
            and (inc.get("labels") or {}).get("test") != "true"  # test incident: plan only
        ):
            outcome = await generate_code_fix(ctx, state)
            if outcome.fix is not None:
                plan.append(
                    {
                        "action": "open_pull_request",
                        "target": inc["service"],
                        "params": outcome.fix,
                        "reason": "Fix the code bug at its source (human reviews and merges).",
                    }
                )
            else:
                codefix_note = outcome.note
        elif rca.get("category") == "code_bug" and inc.get("service"):
            codefix_note = (
                f"`open_pull_request` is not allowed for `{inc['service']}` in this project's "
                "policy (Projects → policy matrix)"
            )
        lines = []
        for i, item in enumerate(plan, 1):
            spec = get_spec(item["action"])
            params = with_defaults(item["action"], item.get("params"))
            row = RemediationAction(
                incident_id=inc["id"],
                run=run,
                action=item["action"],
                target=item["target"],
                params=params,
                reason=item.get("reason") or "",
                risk=spec.risk,
                approval=effective_approval(profile, item["action"], item["target"]).value,
                dry_run=describe(item["action"], item["target"], params, profile),
            )
            await ctx.add_action(row)
            action_ids.append(row.id)
            lines.append(
                f"{i}. `{row.action}` on `{row.target}` ({row.risk} risk, {row.approval}) — "
                f"{row.reason}"
            )
        step.summary = "\n".join(lines) or "No allowlisted action fits this root cause."
        if codefix_note and not any(p["action"] == "open_pull_request" for p in plan):
            step.summary += f"\n\n**No fix pull request:** {codefix_note}."
    return {"plan": action_ids, "current": 0, "codefix_note": codefix_note}
