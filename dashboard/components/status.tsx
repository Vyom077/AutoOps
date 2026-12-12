"use client";
import {
  AlertOctagon,
  AlertTriangle,
  Info,
  CheckCircle2,
  CircleDashed,
  Loader2,
  XCircle,
  MinusCircle,
  Search,
  ScrollText,
  Activity,
  GitCommitHorizontal,
  BookOpen,
  Brain,
  ListChecks,
  ShieldCheck,
  Play,
  BadgeCheck,
  FileText,
  HeartPulse,
  Container,
  Bell,
  Webhook,
  FlaskConical,
  UserRound,
  FlaskRound,
  type LucideIcon,
} from "lucide-react";
import { Badge, type BadgeVariant } from "@/components/ui/badge";
import { cn } from "@/lib/utils";
import { humanize } from "@/lib/format";
import type { ActionStatus, AgentName, Incident, IncidentSource, IncidentStatus, RcaCategory, ServiceStatus, Severity, StepStatus } from "@/lib/types";

export const SEVERITY: Record<Severity, { label: string; variant: BadgeVariant; icon: LucideIcon; text: string; bg: string }> = {
  critical: { label: "Critical", variant: "critical", icon: AlertOctagon, text: "text-critical", bg: "bg-critical" },
  warning: { label: "Warning", variant: "warning", icon: AlertTriangle, text: "text-warning", bg: "bg-warning" },
  info: { label: "Info", variant: "info", icon: Info, text: "text-info", bg: "bg-info" },
};

export function SeverityBadge({ severity, className }: { severity: Severity; className?: string }) {
  const s = SEVERITY[severity];
  const Icon = s.icon;
  return (
    <Badge variant={s.variant} className={className}>
      <Icon />
      {s.label}
    </Badge>
  );
}

export function SeverityIcon({ severity, className }: { severity: Severity; className?: string }) {
  const s = SEVERITY[severity];
  const Icon = s.icon;
  return <Icon aria-label={s.label} className={cn("size-4", s.text, className)} />;
}

export const INCIDENT_STATUS: Record<IncidentStatus, { label: string; variant: BadgeVariant; live: boolean }> = {
  open: { label: "Open", variant: "critical", live: true },
  investigating: { label: "Investigating", variant: "default", live: true },
  awaiting_approval: { label: "Awaiting approval", variant: "warning", live: true },
  remediating: { label: "Remediating", variant: "default", live: true },
  verifying: { label: "Verifying", variant: "info", live: true },
  resolved: { label: "Resolved", variant: "success", live: false },
  escalated: { label: "Escalated", variant: "critical", live: false },
};

export function IncidentStatusBadge({ status, className }: { status: IncidentStatus; className?: string }) {
  const s = INCIDENT_STATUS[status];
  return (
    <Badge variant={s.variant} className={className}>
      {s.live ? (
        <span className="relative flex size-1.5">
          <span className="absolute inline-flex size-full animate-ping rounded-full bg-current opacity-60" />
          <span className="relative inline-flex size-1.5 rounded-full bg-current" />
        </span>
      ) : status === "resolved" ? (
        <CheckCircle2 />
      ) : (
        <AlertOctagon />
      )}
      {s.label}
    </Badge>
  );
}

export function StepStatusIcon({ status, className }: { status: StepStatus; className?: string }) {
  switch (status) {
    case "running":
      return <Loader2 aria-label="running" className={cn("size-4 animate-spin text-primary", className)} />;
    case "completed":
      return <CheckCircle2 aria-label="completed" className={cn("size-4 text-success", className)} />;
    case "failed":
      return <XCircle aria-label="failed" className={cn("size-4 text-critical", className)} />;
    case "skipped":
      return <MinusCircle aria-label="skipped" className={cn("size-4 text-muted-foreground", className)} />;
    default:
      return <CircleDashed aria-label="pending" className={cn("size-4 text-muted-foreground", className)} />;
  }
}

export const AGENTS: { name: AgentName; label: string; icon: LucideIcon; blurb: string }[] = [
  { name: "triage", label: "Triage", icon: Search, blurb: "Normalize, dedupe, severity" },
  { name: "logs", label: "Logs", icon: ScrollText, blurb: "Container logs & error clusters" },
  { name: "metrics", label: "Metrics", icon: Activity, blurb: "PromQL: CPU, memory, errors" },
  { name: "changes", label: "Changes", icon: GitCommitHorizontal, blurb: "Deploys, images, commits" },
  { name: "knowledge", label: "Knowledge", icon: BookOpen, blurb: "Similar past postmortems" },
  { name: "rca", label: "RCA", icon: Brain, blurb: "Root cause + confidence" },
  { name: "planner", label: "Planner", icon: ListChecks, blurb: "Allowlisted remediation" },
  { name: "policy", label: "Policy", icon: ShieldCheck, blurb: "Auto-run or ask a human" },
  { name: "executor", label: "Executor", icon: Play, blurb: "Docker API actions" },
  { name: "verifier", label: "Verifier", icon: BadgeCheck, blurb: "Health & metrics recheck" },
  { name: "postmortem", label: "Postmortem", icon: FileText, blurb: "Write-up → knowledge base" },
];
export const AGENT_META = Object.fromEntries(AGENTS.map((a) => [a.name, a])) as Record<AgentName, (typeof AGENTS)[number]>;

export const ACTION_STATUS: Record<ActionStatus, { label: string; variant: BadgeVariant }> = {
  proposed: { label: "Proposed", variant: "muted" },
  awaiting_approval: { label: "Awaiting approval", variant: "warning" },
  approved: { label: "Approved", variant: "info" },
  rejected: { label: "Rejected", variant: "muted" },
  executing: { label: "Executing", variant: "default" },
  succeeded: { label: "Succeeded", variant: "success" },
  failed: { label: "Failed", variant: "critical" },
  rolled_back: { label: "Rolled back", variant: "warning" },
};

export function ActionStatusBadge({ status }: { status: ActionStatus }) {
  const s = ACTION_STATUS[status];
  return (
    <Badge variant={s.variant}>
      {status === "executing" && <Loader2 className="animate-spin" />}
      {s.label}
    </Badge>
  );
}

export function RiskBadge({ risk }: { risk: "low" | "medium" | "high" }) {
  const v: BadgeVariant = risk === "high" ? "critical" : risk === "medium" ? "warning" : "success";
  return (
    <Badge variant={v} className="capitalize">
      {risk} risk
    </Badge>
  );
}

export function CategoryBadge({ category }: { category: RcaCategory }) {
  return (
    <Badge variant="secondary" className="font-mono text-[10.5px]">
      {category}
    </Badge>
  );
}

export function ServiceStateDot({ s, className }: { s: Pick<ServiceStatus, "state" | "health">; className?: string }) {
  const bad = s.state === "exited" || s.state === "missing" || s.health === "unhealthy";
  const warn = s.state === "restarting" || s.state === "paused" || s.health === "starting" || s.state === "unknown";
  const color = bad ? "bg-critical" : warn ? "bg-warning" : "bg-success";
  return (
    <span className={cn("relative inline-flex size-2 shrink-0", className)}>
      {(bad || warn) && <span className={cn("absolute inline-flex size-full animate-ping rounded-full opacity-60", color)} />}
      <span className={cn("relative inline-flex size-2 rounded-full", color)} />
    </span>
  );
}

export function serviceTone(s: Pick<ServiceStatus, "state" | "health">): "critical" | "warning" | "success" {
  if (s.state === "exited" || s.state === "missing" || s.health === "unhealthy") return "critical";
  if (s.state === "restarting" || s.state === "paused" || s.health === "starting" || s.state === "unknown") return "warning";
  return "success";
}

export function HealthBadge({ s }: { s: Pick<ServiceStatus, "state" | "health"> }) {
  const tone = serviceTone(s);
  const label = s.state !== "running" ? s.state : s.health === "none" ? "running" : s.health;
  return (
    <Badge variant={tone} className="capitalize">
      {humanize(label)}
    </Badge>
  );
}

export const SOURCE_META: Record<IncidentSource, { label: string; icon: LucideIcon; variant: BadgeVariant; blurb: string }> = {
  alertmanager: { label: "Alertmanager", icon: Bell, variant: "muted", blurb: "Alert received from Alertmanager" },
  grafana: { label: "Grafana", icon: Bell, variant: "muted", blurb: "Alert received from Grafana" },
  generic: { label: "Webhook", icon: Webhook, variant: "muted", blurb: "Alert received on the generic webhook" },
  docker_events: { label: "Docker events", icon: Container, variant: "muted", blurb: "Detected from a Docker container event" },
  chaos: { label: "Chaos Lab", icon: FlaskConical, variant: "muted", blurb: "Injected by a Chaos Lab scenario" },
  manual: { label: "Manual", icon: UserRound, variant: "muted", blurb: "Declared by a person" },
  log_watch: { label: "Log watch", icon: ScrollText, variant: "info", blurb: "Built-in detector: a burst of error lines in a container's logs" },
  health_probe: { label: "Health probe", icon: HeartPulse, variant: "warning", blurb: "Built-in detector: a service's health URL kept failing" },
};

export function SourceBadge({ source, className, iconOnly }: { source: IncidentSource; className?: string; iconOnly?: boolean }) {
  const m = SOURCE_META[source] ?? { label: humanize(String(source)), icon: Webhook, variant: "muted" as BadgeVariant, blurb: "" };
  const Icon = m.icon;
  return (
    <Badge variant={m.variant} className={className} title={m.blurb}>
      <Icon />
      {!iconOnly && m.label}
      {iconOnly && <span className="sr-only">{m.label}</span>}
    </Badge>
  );
}

export const isTestIncident = (i: Pick<Incident, "labels">) => i.labels?.test === "true";

/** Shown on incidents sent from the readiness checklist. */
export function TestBadge({ className }: { className?: string }) {
  return (
    <Badge variant="default" className={className} title="Sent from a readiness check. No action is executed.">
      <FlaskRound />
      Test incident
    </Badge>
  );
}
