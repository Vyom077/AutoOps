"use client";
import { CheckCircle2, CircleDashed, Loader2, MinusCircle, RotateCcw, TriangleAlert, XCircle, Ban, type LucideIcon } from "lucide-react";
import { Badge, type BadgeVariant } from "@/components/ui/badge";
import { cn } from "@/lib/utils";
import type { Deployment, DeploymentStatus, DeployStepStatus } from "@/lib/types";

export const DEPLOY_STATUS: Record<DeploymentStatus, { label: string; variant: BadgeVariant; icon: LucideIcon; spin?: boolean }> = {
  queued: { label: "Queued", variant: "muted", icon: CircleDashed },
  running: { label: "Deploying", variant: "info", icon: Loader2, spin: true },
  succeeded: { label: "Succeeded", variant: "success", icon: CheckCircle2 },
  failed: { label: "Failed", variant: "critical", icon: XCircle },
  rolled_back: { label: "Rolled back", variant: "warning", icon: RotateCcw },
  cancelled: { label: "Cancelled", variant: "muted", icon: Ban },
};

export function DeployStatusBadge({ status, className }: { status: DeploymentStatus; className?: string }) {
  const s = DEPLOY_STATUS[status] ?? DEPLOY_STATUS.queued;
  const Icon = s.icon;
  return (
    <Badge variant={s.variant} className={className} data-testid="deploy-status">
      <Icon className={cn(s.spin && "animate-spin")} /> {s.label}
    </Badge>
  );
}

export const STEP_ICON: Record<DeployStepStatus, { icon: LucideIcon; cls: string; spin?: boolean }> = {
  pending: { icon: CircleDashed, cls: "text-muted-foreground/50" },
  running: { icon: Loader2, cls: "text-info", spin: true },
  done: { icon: CheckCircle2, cls: "text-success" },
  warning: { icon: TriangleAlert, cls: "text-warning" },
  failed: { icon: XCircle, cls: "text-critical" },
  skipped: { icon: MinusCircle, cls: "text-muted-foreground/50" },
};

export function methodLabel(m: Deployment["method"]): string {
  return m === "build" ? "Build from source" : m === "pull" ? "Pull image" : m === "webhook" ? "Deploy webhook" : "Rollback";
}

export const isRunning = (d: Pick<Deployment, "status">) => d.status === "running" || d.status === "queued";
export const shortSha = (s: string | null | undefined) => (s ? s.slice(0, 8) : "—");
