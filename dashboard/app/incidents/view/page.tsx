"use client";
import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { Network, Sparkles, SearchX } from "lucide-react";
import { Card } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { IncidentHeader } from "@/components/incident/incident-header";
import { AgentGraph } from "@/components/incident/agent-graph";
import { AgentTimeline } from "@/components/incident/agent-timeline";
import { RcaCard } from "@/components/incident/rca-card";
import { RemediationPlan, ActionCard } from "@/components/incident/remediation-plan";
import { SimilarPostmortems } from "@/components/incident/similar-postmortems";
import { PostmortemCard } from "@/components/incident/postmortem-card";
import { DetailsCard } from "@/components/incident/details-card";
import { PullRequestCard } from "@/components/incident/pull-request-card";
import { EmptyState, ErrorState } from "@/components/empty-state";
import { useIncident } from "@/lib/queries";
import { ApiError } from "@/lib/api";
import type { AgentName } from "@/lib/types";

function LoadingSkeleton() {
  return (
    <div className="space-y-4">
      <Skeleton className="h-4 w-24" />
      <Skeleton className="h-8 w-2/3" />
      <Skeleton className="h-4 w-1/3" />
      <Skeleton className="h-[200px] w-full rounded-xl" />
      <div className="grid gap-4 lg:grid-cols-[1fr_400px]">
        <Skeleton className="h-96" />
        <Skeleton className="h-96" />
      </div>
    </div>
  );
}

function Incident({ id }: { id: string }) {
  const { data: incident, isLoading, error } = useIncident(id);

  if (isLoading) return <LoadingSkeleton />;
  if (error instanceof ApiError && error.status === 404)
    return <EmptyState icon={SearchX} title="Incident not found" description={`No incident with id ${id}.`} className="py-24" />;
  if (error || !incident) return <ErrorState error={error} />;

  const awaiting = incident.actions.filter((a) => a.status === "awaiting_approval");
  const running = incident.steps.find((s) => s.status === "running");
  const scrollTo = (a: AgentName) => document.getElementById(`step-${a}`)?.scrollIntoView({ behavior: "smooth", block: "start" });

  return (
    <div className="space-y-4">
      <IncidentHeader incident={incident} />

      {awaiting.length > 0 && (
        <Card className="overflow-hidden border-warning/50 bg-gradient-to-r from-warning/[0.09] to-transparent">
          <div className="flex items-center gap-2 px-4 pt-3 text-sm font-semibold text-warning">
            <Sparkles className="size-4" /> AutoOps needs your approval to continue
          </div>
          <div className={`grid gap-3 p-4 pt-2.5 ${awaiting.length > 1 ? "xl:grid-cols-2" : ""}`}>
            {awaiting.map((a) => (
              <ActionCard key={a.id} action={a} big />
            ))}
          </div>
        </Card>
      )}

      <PullRequestCard incident={incident} />

      <Card className="p-4">
        <div className="mb-3 flex items-center gap-2">
          <Network className="size-4 text-muted-foreground" />
          <h3 className="text-sm font-semibold">Agent graph</h3>
          <span className="ml-auto truncate text-xs text-muted-foreground">
            {running ? (
              <>
                <span className="text-primary">●</span> {running.title}
              </>
            ) : incident.status === "awaiting_approval" ? (
              <span className="text-warning">Paused at policy gate — waiting for a human</span>
            ) : incident.status === "resolved" ? (
              "Completed"
            ) : (
              ""
            )}
          </span>
        </div>
        <AgentGraph incident={incident} onSelect={scrollTo} />
      </Card>

      <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,1fr)_380px] xl:grid-cols-[minmax(0,1fr)_420px]">
        <Card className="min-w-0 p-4">
          <div className="mb-4 flex items-center justify-between">
            <h3 className="text-sm font-semibold">Live agent timeline</h3>
            <span className="text-xs text-muted-foreground tabular">
              {incident.steps.filter((s) => s.status === "completed").length} steps ·{" "}
              {incident.steps.reduce((n, s) => n + (s.tokens ?? 0), 0).toLocaleString()} tokens
            </span>
          </div>
          <AgentTimeline incident={incident} />
        </Card>
        <div className="min-w-0 space-y-4">
          <RcaCard incident={incident} />
          {awaiting.length === 0 && <RemediationPlan incident={incident} />}
          <SimilarPostmortems matches={incident.similar_postmortems} />
          <DetailsCard incident={incident} />
        </div>
      </div>

      {incident.postmortem_id && <PostmortemCard id={incident.postmortem_id} />}
    </div>
  );
}

function IncidentPageByQuery() {
  const id = useSearchParams().get("id") ?? "";
  return <Incident key={id} id={id} />;
}

export default function IncidentPage() {
  return (
    <Suspense fallback={null}>
      <IncidentPageByQuery />
    </Suspense>
  );
}
