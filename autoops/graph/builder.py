"""The LangGraph investigation + remediation graph.

triage ─┬─ logs ─────┐
        ├─ metrics ──┤
        ├─ changes ──┼─ rca ─ planner ─ policy ─┬─ execute ─ executor ─ verifier ─┬─ resolve
        └─ knowledge ┘          ▲               ├─ await ── approval (interrupt)  │
                                │               ├─ exhausted ─ escalate           │
                                └── next_action ◄──────── rejected / failed ──────┘
"""

from __future__ import annotations

from functools import partial
from typing import Any

from langgraph.errors import GraphInterrupt
from langgraph.graph import END, START, StateGraph

from autoops.agents import analysis, investigators, postmortem, remediation
from autoops.graph.context import GraphContext
from autoops.graph.state import IncidentState
from autoops.observability import get_tracer

INVESTIGATORS = ("logs", "metrics", "changes", "knowledge")


def _entry(state: IncidentState) -> str:
    return state.get("entry") or "triage"


def _after_policy(state: IncidentState) -> str:
    return {
        "execute": "executor",
        "linked": "verifier",
        "await": "approval",
        "skip": "next_action",
        "stopped": END,
    }.get(state.get("gate", ""), "escalate")


def _after_approval(state: IncidentState) -> str:
    return "executor" if (state.get("decision") or {}).get("approved") else "next_action"


def _after_executor(state: IncidentState) -> str:
    executed = state.get("executed") or {}
    if executed.get("handoff"):
        return "handoff"
    return "verifier" if executed.get("ok") else "next_action"


def _after_verifier(state: IncidentState) -> str:
    return "resolve" if (state.get("verified") or {}).get("ok") else "next_action"


def build_graph(ctx: GraphContext, checkpointer: Any = None) -> Any:
    g: StateGraph = StateGraph(IncidentState)

    tracer = get_tracer(ctx.env)

    def node(fn: Any) -> Any:
        """The node bound to ``ctx``, recorded as one step of the incident's trace."""
        bound = partial(fn, ctx)
        name = fn.__name__.removesuffix("_node").removesuffix("_agent")

        async def run(state: IncidentState) -> Any:
            paused = None
            with tracer.span(name) as span:
                try:
                    result = await bound(state)
                except GraphInterrupt as exc:  # waiting for a human: not an error
                    paused = exc
                    span.update(output="waiting for human approval")
                else:
                    span.update(output=result)
            if paused is not None:
                raise paused
            return result

        return run

    g.add_node("triage", node(investigators.triage))
    g.add_node("logs", node(investigators.logs_agent))
    g.add_node("metrics", node(investigators.metrics_agent))
    g.add_node("changes", node(investigators.changes_agent))
    g.add_node("knowledge", node(investigators.knowledge_agent))
    g.add_node("rca", node(analysis.rca_agent))
    g.add_node("planner", node(analysis.planner_agent))
    g.add_node("policy", node(remediation.policy_node))
    g.add_node("approval", node(remediation.approval_node))
    g.add_node("next_action", node(remediation.next_action_node))
    g.add_node("executor", node(remediation.executor_node))
    g.add_node("verifier", node(remediation.verifier_node))
    g.add_node("escalate", node(remediation.escalate_node))
    g.add_node("handoff", node(remediation.handoff_node))
    g.add_node("resolve", node(postmortem.resolve_node))

    g.add_conditional_edges(START, _entry, ["triage", "executor", "policy"])
    for name in INVESTIGATORS:
        g.add_edge("triage", name)
    g.add_edge(list(INVESTIGATORS), "rca")
    g.add_edge("rca", "planner")
    g.add_edge("planner", "policy")
    g.add_conditional_edges(
        "policy",
        _after_policy,
        ["executor", "verifier", "approval", "next_action", "escalate", END],
    )
    g.add_conditional_edges("approval", _after_approval, ["executor", "next_action"])
    g.add_edge("next_action", "policy")
    g.add_conditional_edges("executor", _after_executor, ["verifier", "handoff", "next_action"])
    g.add_conditional_edges("verifier", _after_verifier, ["resolve", "next_action"])
    g.add_edge("escalate", END)
    g.add_edge("handoff", END)
    g.add_edge("resolve", END)
    return g.compile(checkpointer=checkpointer)
