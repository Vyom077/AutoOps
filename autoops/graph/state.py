"""LangGraph state. Plain JSON-serializable values only (it is checkpointed)."""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


class IncidentState(TypedDict, total=False):
    incident: dict[str, Any]  # id, alert_name, project, service, severity, title, ... (snapshot)
    run: int
    triage: dict[str, Any]
    logs: dict[str, Any]
    metrics: dict[str, Any]
    changes: dict[str, Any]
    knowledge: dict[str, Any]
    evidence_steps: Annotated[list[str], operator.add]  # investigator AgentStep ids
    rca: dict[str, Any]
    eval_rejected: str  # why the diagnosis failed its quality check ("" = it passed)
    plan: list[str]  # RemediationAction ids, in order of preference
    current: int  # index into plan
    gate: str  # policy outcome: execute | await | exhausted
    decision: dict[str, Any]  # human decision {approved, by, note}
    executed: dict[str, Any]  # last execution {ok, message, rollback}
    verified: dict[str, Any]  # last verification {ok, detail}
    outcome: str  # resolved | escalated
    escalation_reason: str
    codefix_note: str  # why no fix pull request could be prepared (code bugs)
    # fallback resume without a checkpoint: start at "executor" or "policy" instead of triage
    entry: str
    resume_action_id: str
