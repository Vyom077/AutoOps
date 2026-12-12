"use client";
import { Cpu, Hand } from "lucide-react";
import { AGENT_META, AGENTS, StepStatusIcon } from "@/components/status";
import { Markdown } from "@/components/markdown";
import { Duration } from "@/components/time";
import { EvidenceItem } from "./evidence";
import { formatTime } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { AgentName, AgentStep, IncidentDetail } from "@/lib/types";

const INVESTIGATORS = new Set<AgentName>(["logs", "metrics", "changes", "knowledge"]);

function StepCard({ step, nested }: { step: AgentStep; nested?: boolean }) {
  const meta = AGENT_META[step.agent];
  const Icon = meta.icon;
  const running = step.status === "running";
  return (
    <div id={`step-${step.agent}`} className={cn("relative min-w-0 scroll-mt-24", !nested && "pl-10")}>
      {!nested && (
        <div
          className={cn(
            "absolute top-0 left-0 flex size-7 items-center justify-center rounded-full border bg-card",
            running && "border-primary/70 animate-pulse-ring",
            step.status === "completed" && "border-success/40",
            step.status === "failed" && "border-critical/60",
          )}
        >
          <Icon className={cn("size-3.5", running ? "text-primary" : "text-muted-foreground")} />
        </div>
      )}
      <div className={cn("min-w-0 rounded-lg border bg-card p-3 transition-colors", running && "border-primary/40 bg-primary/[0.03]", step.status === "failed" && "border-critical/40")}>
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          {nested && <Icon className={cn("size-3.5", running ? "text-primary" : "text-muted-foreground")} />}
          <span className="text-[11px] font-semibold tracking-wide text-muted-foreground uppercase">{meta.label}</span>
          <span className={cn("min-w-0 flex-1 truncate text-[13px] font-medium", running && "text-shimmer")}>{step.title}</span>
          <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
            {step.model && (
              <span className="hidden items-center gap-1 sm:flex">
                <Cpu className="size-3" />
                {step.model}
                {step.tokens ? ` · ${step.tokens.toLocaleString()} tok` : ""}
              </span>
            )}
            <Duration from={step.started_at} to={step.finished_at} />
            <StepStatusIcon status={step.status} className="size-3.5" />
          </div>
        </div>
        {running && !step.summary && (
          <div className="mt-2 space-y-1.5">
            <div className="h-2.5 w-4/5 animate-pulse rounded bg-muted" />
            <div className="h-2.5 w-3/5 animate-pulse rounded bg-muted" />
          </div>
        )}
        {step.summary && <Markdown className="mt-1.5 text-[13px] text-foreground/85">{step.summary}</Markdown>}
        {step.evidence.length > 0 && (
          <div className="mt-2.5 space-y-1.5">
            {step.evidence.map((e, i) => (
              <EvidenceItem key={i} e={e} defaultOpen={(e.kind === "metric" && i === 0) || (e.kind === "log" && i === 0 && step.agent === "logs")} />
            ))}
          </div>
        )}
        {step.started_at && <div className="mt-2 text-[10.5px] text-muted-foreground/70 tabular">{formatTime(step.started_at)}</div>}
      </div>
    </div>
  );
}

function Ghost({ agent, label }: { agent: AgentName; label?: string }) {
  const meta = AGENT_META[agent];
  const Icon = meta.icon;
  const waiting = !!label;
  return (
    <div className="relative pl-10">
      <div className={cn("absolute top-0.5 left-0 flex size-7 items-center justify-center rounded-full border border-dashed bg-background", waiting && "border-warning/60")}>
        {waiting ? <Hand className="size-3.5 text-warning" /> : <Icon className="size-3.5 text-muted-foreground/60" />}
      </div>
      <div className={cn("flex h-8 items-center gap-2 text-xs text-muted-foreground/70", waiting && "text-warning")}>
        <span className="font-semibold tracking-wide uppercase">{meta.label}</span>
        <span>{label ?? meta.blurb}</span>
      </div>
    </div>
  );
}

export function AgentTimeline({ incident }: { incident: IncidentDetail }) {
  const steps = [...incident.steps].sort((a, b) => (a.started_at ?? "9").localeCompare(b.started_at ?? "9"));
  const active = incident.status !== "resolved" && incident.status !== "escalated";
  const seen = new Set(steps.map((s) => s.agent));
  const upcoming = active ? AGENTS.filter((a) => !seen.has(a.name)).map((a) => a.name) : [];

  // group consecutive investigator steps into one "parallel" block
  const blocks: (AgentStep | AgentStep[])[] = [];
  for (const s of steps) {
    const last = blocks[blocks.length - 1];
    if (INVESTIGATORS.has(s.agent) && Array.isArray(last)) last.push(s);
    else if (INVESTIGATORS.has(s.agent)) blocks.push([s]);
    else blocks.push(s);
  }

  return (
    <div className="relative space-y-3">
      <div className="absolute top-3 bottom-3 left-[13.5px] w-px bg-border" aria-hidden />
      {blocks.map((b, i) =>
        Array.isArray(b) ? (
          <div key={`par-${i}`} className="relative min-w-0 pl-10">
            <div className="absolute top-0 left-0 flex size-7 items-center justify-center rounded-full border bg-card text-[10px] font-semibold text-muted-foreground">
              ∥
            </div>
            <div className="min-w-0 rounded-xl border border-dashed p-2">
              <div className="mb-2 flex items-center gap-2 px-1 text-[11px] font-medium text-muted-foreground">
                Parallel investigators
                <span className="rounded bg-muted px-1.5 tabular">
                  {b.filter((s) => s.status === "completed").length}/{b.length}
                </span>
              </div>
              <div className="grid grid-cols-1 gap-2">
                {b.map((s) => (
                  <StepCard key={s.id} step={s} nested />
                ))}
              </div>
            </div>
          </div>
        ) : (
          <StepCard key={b.id} step={b} />
        ),
      )}
      {upcoming.map((a) => (
        <Ghost key={a} agent={a} label={incident.status === "awaiting_approval" && a === "executor" ? "Waiting for your approval" : undefined} />
      ))}
      {!steps.length && !active && <p className="pl-10 text-sm text-muted-foreground">No agent steps recorded for this incident.</p>}
    </div>
  );
}
