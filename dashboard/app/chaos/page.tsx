"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { FlaskConical, Play, RotateCcw, Loader2, ArrowRight, Target, Bell, Wrench, CheckCircle2 } from "lucide-react";
import { useMutation } from "@tanstack/react-query";
import { toast } from "sonner";
import { PageHeader } from "@/components/page-header";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/empty-state";
import { IncidentStatusBadge } from "@/components/status";
import { MttrTimer } from "@/components/time";
import { useChaosScenarios, useIncident } from "@/lib/queries";
import { api, errorMessage } from "@/lib/api";
import { navigateTo, onLiveEvent } from "@/lib/live";
import { useNow } from "@/lib/use-now";
import type { ChaosScenario } from "@/lib/types";
import { cn } from "@/lib/utils";
import { incidentHref } from "@/lib/routes";

interface Run {
  scenario: string;
  project: string;
  run_id: string;
  started_at: number;
  incident_id?: string;
  joined?: boolean; // the fault landed in an incident that was already open
}

function RunIncident({ id }: { id: string }) {
  const { data } = useIncident(id);
  if (!data) return null;
  return (
    <div className="flex items-center gap-2">
      <IncidentStatusBadge status={data.status} />
      <MttrTimer startedAt={data.started_at} resolvedAt={data.resolved_at} mttrSeconds={data.mttr_seconds} className="text-xs" />
    </div>
  );
}

function ScenarioCard({ s, run, onRun }: { s: ChaosScenario; run?: Run; onRun: (r: Run) => void }) {
  const now = useNow();
  const start = useMutation({
    mutationFn: () => api.runChaos(s.name),
    onSuccess: (r) => {
      onRun({ scenario: s.name, project: s.project, run_id: r.run_id, started_at: Date.now() });
      toast(`Injecting “${s.title}”`, { description: "Waiting for monitoring to detect it…" });
    },
    onError: (e) => toast.error("Run failed", { description: errorMessage(e) }),
  });
  const recover = useMutation({
    mutationFn: () => api.recoverChaos(s.name),
    onSuccess: () => toast.success(`Recovered ${s.name}`, { description: "Recovery steps executed." }),
    onError: (e) => toast.error("Recover failed", { description: errorMessage(e) }),
  });
  const waiting = run && !run.incident_id;
  return (
    <Card className={cn("flex flex-col p-4", run && "border-primary/40")}>
      <div className="flex items-start gap-3">
        <div className="flex size-9 shrink-0 items-center justify-center rounded-lg border bg-muted/50">
          <FlaskConical className="size-4 text-primary" />
        </div>
        <div className="min-w-0 flex-1">
          <div className="font-semibold">{s.title}</div>
          <div className="font-mono text-[11px] text-muted-foreground">{s.name}</div>
        </div>
        <Badge variant="outline" className="font-mono">
          {s.project}
        </Badge>
      </div>
      <p className="mt-3 text-[13px] text-muted-foreground">{s.description}</p>
      <dl className="mt-4 space-y-2 text-xs">
        <div className="flex items-start gap-2">
          <dt className="flex w-28 shrink-0 items-center gap-1.5 text-muted-foreground">
            <Bell className="size-3.5" /> Expected alerts
          </dt>
          <dd className="flex flex-wrap gap-1">
            {s.expected_alerts.map((a) => (
              <code key={a} className="rounded bg-muted px-1.5 py-0.5 font-mono text-[11px]">
                {a}
              </code>
            ))}
          </dd>
        </div>
        <div className="flex items-center gap-2">
          <dt className="flex w-28 shrink-0 items-center gap-1.5 text-muted-foreground">
            <Wrench className="size-3.5" /> Expected fix
          </dt>
          <dd>
            <code className="rounded bg-success/10 px-1.5 py-0.5 font-mono text-[11px] text-success">{s.expected_fix}</code>
          </dd>
        </div>
      </dl>
      {run && (
        <div className="mt-4 rounded-lg border bg-muted/30 p-3 text-xs">
          {waiting ? (
            <>
            <div className="flex items-center gap-2 text-muted-foreground">
              <Loader2 className="size-3.5 animate-spin text-primary" />
              Fault injected {now ? Math.max(0, Math.round((now - run.started_at) / 1000)) : 0}s ago — waiting for the alert to fire…
            </div>
            {now && now - run.started_at > 90_000 && (
              <p className="mt-2 text-muted-foreground">
                Still nothing? An incident for this same alert may already be open (a repeat is added to it, not
                opened again), or the alert is still resolving. Check{" "}
                <Link href="/incidents" className="text-primary hover:underline">
                  Incidents
                </Link>
                , then press Recover and run it again.
              </p>
            )}
            </>
          ) : (
            <div className="flex flex-wrap items-center gap-2">
              <CheckCircle2 className="size-3.5 text-success" />
              <span>{run.joined ? "Added to an incident that was already open" : "Incident detected"}</span>
              <RunIncident id={run.incident_id!} />
              <Button size="xs" className="ml-auto" asChild>
                <Link href={incidentHref(run.incident_id!)}>
                  Watch agents <ArrowRight />
                </Link>
              </Button>
            </div>
          )}
        </div>
      )}
      <div className="mt-auto flex items-center gap-2 pt-4">
        <Button onClick={() => start.mutate()} disabled={start.isPending || !!waiting}>
          {start.isPending ? <Loader2 className="animate-spin" /> : <Play />} Run
        </Button>
        <Button variant="outline" onClick={() => recover.mutate()} disabled={recover.isPending}>
          <RotateCcw className={cn(recover.isPending && "animate-spin")} /> Recover
        </Button>
      </div>
    </Card>
  );
}

export default function ChaosPage() {
  const { data, isLoading, error } = useChaosScenarios();
  const [runs, setRuns] = useState<Record<string, Run>>({});

  // deep-link each run to the incident it produces (watch SSE incident.created)
  useEffect(
    () =>
      onLiveEvent((ev) => {
        if (ev.type !== "incident.created" && ev.type !== "incident.updated") return;
        const inc = ev.data;
        // an alert for an incident that is already open joins it (incident.updated) instead of
        // creating a new one; the backend tags that incident with the run id
        const joined = ev.type === "incident.updated";
        setRuns((prev) => {
          const pending = Object.values(prev)
            .filter((r) => !r.incident_id && r.project === inc.project)
            .filter((r) => (joined ? inc.labels?.chaos_run_id === r.run_id : Date.parse(inc.created_at) >= r.started_at - 5000))
            .sort((a, b) => (inc.labels?.scenario === a.scenario ? -1 : inc.labels?.scenario === b.scenario ? 1 : a.started_at - b.started_at));
          const match = pending[0];
          if (!match) return prev;
          toast.success(joined ? "The fault joined an open incident" : "Chaos produced an incident", {
            description: inc.title,
            action: { label: "Open", onClick: () => navigateTo(incidentHref(inc.id)) },
          });
          return { ...prev, [match.scenario]: { ...match, incident_id: inc.id, joined } };
        });
      }),
    [],
  );

  return (
    <div>
      <PageHeader
        title="Chaos Lab"
        description="Break things on purpose and watch AutoOps detect, diagnose and fix them."
        actions={
          <Badge variant="warning" className="h-7 gap-1.5 px-2.5 text-xs">
            <Target /> Injects real faults into the target project
          </Badge>
        }
      />
      {error ? (
        <ErrorState error={error} />
      ) : isLoading ? (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {Array.from({ length: 5 }).map((_, i) => (
            <Skeleton key={i} className="h-72 rounded-xl" />
          ))}
        </div>
      ) : !data?.length ? (
        <Card>
          <EmptyState icon={FlaskConical} title="No chaos scenarios" description="Add YAML files to chaos/scenarios/ to see them here." />
        </Card>
      ) : (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {data.map((s) => (
            <ScenarioCard key={s.name} s={s} run={runs[s.name]} onRun={(r) => setRuns((p) => ({ ...p, [s.name]: r }))} />
          ))}
        </div>
      )}
    </div>
  );
}
