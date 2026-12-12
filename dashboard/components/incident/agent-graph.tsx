"use client";
import { Fragment } from "react";
import { Hand } from "lucide-react";
import { AGENT_META, StepStatusIcon } from "@/components/status";
import { Duration } from "@/components/time";
import { cn } from "@/lib/utils";
import type { AgentName, AgentStep, IncidentDetail, StepStatus } from "@/lib/types";

const INVESTIGATORS: AgentName[] = ["logs", "metrics", "changes", "knowledge"];
const COLUMNS: (AgentName | AgentName[])[] = ["triage", INVESTIGATORS, "rca", "planner", "policy", "executor", "verifier", "postmortem"];

const NODE_H = 40;
const GAP = 8;
const STACK_H = INVESTIGATORS.length * NODE_H + (INVESTIGATORS.length - 1) * GAP;
const EDGE_W = 22;

type NodeState = StepStatus | "paused";

/** Latest step per agent (re-investigations append new ones). */
export function latestSteps(steps: AgentStep[]) {
  const m = new Map<AgentName, AgentStep>();
  for (const s of steps) {
    const prev = m.get(s.agent);
    if (!prev || (s.started_at ?? "") >= (prev.started_at ?? "")) m.set(s.agent, s);
  }
  return m;
}

function nodeState(agent: AgentName, steps: Map<AgentName, AgentStep>, inc: IncidentDetail): NodeState {
  const s = steps.get(agent);
  if (agent === "policy" && inc.status === "awaiting_approval") return "paused";
  return s?.status ?? "pending";
}

function edgeTone(from: NodeState, to: NodeState) {
  if (to === "running") return "active";
  if ((from === "completed" || from === "paused") && (to === "completed" || to === "paused")) return "done";
  if (from === "paused") return "paused";
  return "idle";
}

const edgeStroke = {
  active: "var(--primary)",
  done: "color-mix(in oklch, var(--success) 70%, transparent)",
  paused: "var(--warning)",
  idle: "var(--border)",
};

function Node({ agent, state, step, onSelect }: { agent: AgentName; state: NodeState; step?: AgentStep; onSelect?: (a: AgentName) => void }) {
  const meta = AGENT_META[agent];
  const Icon = meta.icon;
  return (
    <button
      type="button"
      onClick={() => onSelect?.(agent)}
      title={meta.blurb}
      style={{ height: NODE_H }}
      className={cn(
        "group relative flex w-full min-w-[104px] items-center gap-2 rounded-lg border bg-card px-2.5 text-left transition-all hover:bg-muted/60",
        state === "pending" && "border-dashed text-muted-foreground",
        state === "running" && "border-primary/70 bg-primary/[0.08] animate-pulse-ring",
        state === "completed" && "border-success/35",
        state === "failed" && "border-critical/60 bg-critical/[0.07]",
        state === "skipped" && "opacity-50",
        state === "paused" && "border-warning/70 bg-warning/[0.09]",
      )}
    >
      <Icon className={cn("size-3.5 shrink-0", state === "running" ? "text-primary" : state === "paused" ? "text-warning" : "text-muted-foreground")} />
      <div className="min-w-0 flex-1 leading-none">
        <div className={cn("truncate text-xs font-medium", state === "pending" && "text-muted-foreground")}>{meta.label}</div>
        <div className="mt-1 truncate text-[10px] text-muted-foreground">
          {state === "paused" ? (
            <span className="text-warning">Needs you</span>
          ) : step?.started_at ? (
            <Duration from={step.started_at} to={step.finished_at} />
          ) : (
            "waiting"
          )}
        </div>
      </div>
      {state === "paused" ? <Hand className="size-3.5 shrink-0 text-warning" /> : <StepStatusIcon status={state} className="size-3.5 shrink-0" />}
    </button>
  );
}

function Edge({ tone }: { tone: keyof typeof edgeStroke }) {
  return (
    <svg width={EDGE_W} height={STACK_H} className="shrink-0" aria-hidden>
      <line
        x1={0}
        y1={STACK_H / 2}
        x2={EDGE_W}
        y2={STACK_H / 2}
        stroke={edgeStroke[tone]}
        strokeWidth={1.5}
        strokeDasharray={tone === "active" ? "4 2" : undefined}
        className={tone === "active" ? "animate-dash" : undefined}
      />
    </svg>
  );
}

function Fan({ tones, direction }: { tones: (keyof typeof edgeStroke)[]; direction: "out" | "in" }) {
  const mid = STACK_H / 2;
  return (
    <svg width={EDGE_W} height={STACK_H} className="shrink-0" aria-hidden>
      {tones.map((tone, i) => {
        const y = NODE_H / 2 + i * (NODE_H + GAP);
        const d = direction === "out" ? `M0,${mid} C${EDGE_W / 2},${mid} ${EDGE_W / 2},${y} ${EDGE_W},${y}` : `M0,${y} C${EDGE_W / 2},${y} ${EDGE_W / 2},${mid} ${EDGE_W},${mid}`;
        return (
          <path
            key={i}
            d={d}
            fill="none"
            stroke={edgeStroke[tone]}
            strokeWidth={1.5}
            strokeDasharray={tone === "active" ? "4 2" : undefined}
            className={tone === "active" ? "animate-dash" : undefined}
          />
        );
      })}
    </svg>
  );
}

export function AgentGraph({ incident, onSelect }: { incident: IncidentDetail; onSelect?: (a: AgentName) => void }) {
  const steps = latestSteps(incident.steps);
  const st = (a: AgentName) => nodeState(a, steps, incident);

  return (
    <div className="overflow-x-auto scrollbar-thin">
      <div className="flex min-w-max items-center py-1" style={{ height: STACK_H + 8 }}>
        {COLUMNS.map((col, ci) => {
          const prev = COLUMNS[ci - 1];
          let edge: React.ReactNode = null;
          if (ci > 0) {
            if (Array.isArray(col)) edge = <Fan direction="out" tones={col.map((a) => edgeTone(st(prev as AgentName), st(a)))} />;
            else if (Array.isArray(prev)) edge = <Fan direction="in" tones={prev.map((a) => edgeTone(st(a), st(col)))} />;
            else edge = <Edge tone={edgeTone(st(prev), st(col))} />;
          }
          return (
            <Fragment key={ci}>
              {edge}
              <div className="flex flex-1 flex-col justify-center" style={{ gap: GAP }}>
                {(Array.isArray(col) ? col : [col]).map((a) => (
                  <Node key={a} agent={a} state={st(a)} step={steps.get(a)} onSelect={onSelect} />
                ))}
              </div>
            </Fragment>
          );
        })}
      </div>
    </div>
  );
}
