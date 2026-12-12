"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AlertTriangle, CheckCircle2, ListChecks, Loader2, MinusCircle, Network, RefreshCw, Send, Settings as SettingsIcon, SquarePen, XCircle } from "lucide-react";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge, type BadgeVariant } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/empty-state";
import { useReadiness } from "@/lib/queries";
import { useJoinNetwork, useTestIncident } from "@/lib/mutations";
import { cn } from "@/lib/utils";
import type { CheckId, CheckStatus, Readiness, ReadinessCheck } from "@/lib/types";
import { incidentHref, projectHref } from "@/lib/routes";

const STATUS: Record<CheckStatus, { icon: typeof CheckCircle2; text: string; label: string }> = {
  ok: { icon: CheckCircle2, text: "text-success", label: "Passed" },
  warn: { icon: AlertTriangle, text: "text-warning", label: "Needs attention" },
  fail: { icon: XCircle, text: "text-critical", label: "Failed" },
  skipped: { icon: MinusCircle, text: "text-muted-foreground", label: "Not applicable" },
};

/** Which section of the project editor fixes a check. */
const EDITOR_SECTION: Partial<Record<CheckId, string>> = {
  containers_found: "services",
  health_urls: "services",
  repository: "repository",
  source_mapping: "repository",
  policy: "policy",
  metrics: "telemetry",
};

export function readinessTone(r: Pick<Readiness, "ready" | "passed" | "total">): { variant: BadgeVariant; label: string } {
  const label = `${r.passed}/${r.total} ready`;
  if (!r.ready) return { variant: "critical", label };
  return { variant: r.passed === r.total ? "success" : "warning", label };
}

/** Small "x/y ready" pill for project cards. Renders nothing until the first answer. */
export function ReadinessBadge({ project, className }: { project: string; className?: string }) {
  const { data } = useReadiness(project);
  if (!data) return null;
  const t = readinessTone(data);
  return (
    <Badge variant={t.variant} className={cn("tabular", className)} title={data.ready ? "All required checks pass" : "Some checks fail: open the project to fix them"}>
      {data.ready ? <CheckCircle2 /> : <XCircle />}
      {t.label}
    </Badge>
  );
}

function CheckRow({ project, check }: { project: string; check: ReadinessCheck }) {
  const join = useJoinNetwork();
  const st = STATUS[check.status];
  const Icon = st.icon;
  const section = EDITOR_SECTION[check.id] ?? "general";
  return (
    <li className="flex gap-3 px-4 py-3" data-check={check.id} data-status={check.status}>
      <Icon className={cn("mt-0.5 size-4 shrink-0", st.text)} aria-label={st.label} role="img" />
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
          <span className="text-sm font-medium">{check.title}</span>
          {check.status === "skipped" && <span className="text-[11px] text-muted-foreground">skipped</span>}
        </div>
        <p className="mt-0.5 text-[13px] text-muted-foreground">{check.detail}</p>
        {check.fix && check.status !== "ok" && (
          <p className={cn("mt-1.5 rounded-md border-l-2 bg-muted/40 px-2.5 py-1.5 text-[12.5px] text-foreground/85", check.status === "fail" ? "border-critical" : "border-warning")}>
            <span className="font-medium">How to fix: </span>
            {check.fix}
          </p>
        )}
      </div>
      {check.action && check.status !== "ok" && (
        <div className="shrink-0 self-center">
          {check.action === "join_network" && (
            <Button size="sm" onClick={() => join.mutate(project)} disabled={join.isPending}>
              {join.isPending ? <Loader2 className="animate-spin" /> : <Network />} Connect AutoOps
            </Button>
          )}
          {check.action === "open_settings" && (
            <Button size="sm" variant="outline" asChild>
              <Link href="/settings">
                <SettingsIcon /> Open settings
              </Link>
            </Button>
          )}
          {check.action === "open_project" && (
            <Button size="sm" variant="outline" asChild>
              <Link href={`${projectHref(project)}#${section}`}>
                <SquarePen /> Edit project
              </Link>
            </Button>
          )}
        </div>
      )}
    </li>
  );
}

export function ReadinessChecklist({
  project,
  showTestButton = false,
  poll = true,
  className,
}: {
  project: string;
  showTestButton?: boolean;
  poll?: boolean;
  className?: string;
}) {
  const router = useRouter();
  const { data, isLoading, error, isFetching, refetch } = useReadiness(project, { poll });
  const test = useTestIncident();
  const t = data ? readinessTone(data) : null;
  const failing = data?.checks.filter((c) => c.status === "fail").length ?? 0;
  const warning = data?.checks.filter((c) => c.status === "warn").length ?? 0;

  return (
    <Card className={cn("overflow-hidden", className)} data-testid="readiness-card">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b px-4 py-3">
        <ListChecks className="size-4 text-muted-foreground" />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-semibold">Readiness</h2>
            {t && (
              <Badge variant={t.variant} className="tabular">
                {t.label}
              </Badge>
            )}
          </div>
          <p className="mt-0.5 text-xs text-muted-foreground" aria-live="polite">
            {!data
              ? "Checking what AutoOps can see and do for this project…"
              : failing
                ? `${failing} thing${failing === 1 ? "" : "s"} must be fixed before AutoOps can protect this project.`
                : warning
                  ? "Ready. A few optional improvements are left."
                  : "Everything AutoOps needs is in place."}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="outline" onClick={() => refetch()} disabled={isFetching}>
            <RefreshCw className={cn(isFetching && "animate-spin")} /> Re-check
          </Button>
          {showTestButton && (
            <Button size="sm" onClick={() => test.mutate(project, { onSuccess: (inc) => router.push(incidentHref(inc.id)) })} disabled={test.isPending || isLoading}>
              {test.isPending ? <Loader2 className="animate-spin" /> : <Send />} Send a test incident
            </Button>
          )}
        </div>
      </div>
      {error ? (
        <ErrorState error={error} className="m-3" />
      ) : isLoading ? (
        <div className="space-y-px">
          {Array.from({ length: 6 }).map((_, i) => (
            <div key={i} className="px-4 py-3">
              <Skeleton className="h-10 w-full" />
            </div>
          ))}
        </div>
      ) : (
        <ul className="divide-y">{data?.checks.map((c) => <CheckRow key={c.id} project={project} check={c} />)}</ul>
      )}
    </Card>
  );
}
