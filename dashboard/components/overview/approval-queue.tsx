"use client";
import Link from "next/link";
import { Check, ShieldAlert, ShieldCheck, X, ArrowUpRight } from "lucide-react";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { RiskBadge, SeverityBadge } from "@/components/status";
import { RelativeTime } from "@/components/time";
import { useApprovalQueue, useSettings } from "@/lib/queries";
import { useDecideAction } from "@/lib/mutations";
import { incidentHref } from "@/lib/routes";

export function ApprovalQueue() {
  const { items, isLoading } = useApprovalQueue();
  const decide = useDecideAction();
  const observe = useSettings().data?.mode === "observe";

  if (isLoading)
    return (
      <Card className="p-4">
        <Skeleton className="h-4 w-48" />
        <Skeleton className="mt-3 h-14 w-full" />
      </Card>
    );

  if (!items.length)
    return (
      <Card className="flex items-center gap-3 px-4 py-3">
        <div className="flex size-8 items-center justify-center rounded-full bg-success/12">
          <ShieldCheck className="size-4 text-success" />
        </div>
        <div>
          <div className="text-sm font-medium">Nothing awaiting your approval</div>
          <div className="text-xs text-muted-foreground">AutoOps will ask here before running any action that policy marks as human-approved.</div>
        </div>
      </Card>
    );

  return (
    <Card className="overflow-hidden border-warning/40 bg-gradient-to-b from-warning/[0.07] to-transparent">
      <div className="flex items-center gap-2 border-b border-warning/20 px-4 py-2.5">
        <ShieldAlert className="size-4 text-warning" />
        <h2 className="text-sm font-semibold">Awaiting your approval</h2>
        <span className="rounded bg-warning/15 px-1.5 text-[11px] font-semibold text-warning tabular">{items.length}</span>
        <span className="ml-auto hidden text-xs text-muted-foreground sm:block">Policy paused these actions for a human decision</span>
      </div>
      <ul className="divide-y divide-border">
        {items.map(({ incident, action }) => (
          <li key={action.id} className="flex flex-col gap-3 px-4 py-3 lg:flex-row lg:items-center">
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <SeverityBadge severity={incident.severity} />
                <Link href={incidentHref(incident.id)} className="truncate text-sm font-medium hover:underline">
                  {incident.title}
                </Link>
                <ArrowUpRight className="size-3.5 text-muted-foreground" />
              </div>
              <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
                <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-[11.5px] text-foreground">
                  {action.action} → {action.target}
                </code>
                <RiskBadge risk={action.risk} />
                <span className="truncate">{action.reason}</span>
                <span>·</span>
                <RelativeTime iso={action.created_at} />
              </div>
              {incident.rca && (
                <p className="mt-1.5 line-clamp-1 text-xs text-muted-foreground">
                  <span className="text-foreground/80">Root cause ({Math.round(incident.rca.confidence * 100)}%):</span> {incident.rca.root_cause}
                </p>
              )}
            </div>
            <div className="flex shrink-0 items-center gap-2">
              <Button variant="outline" size="sm" onClick={() => decide.mutate({ action, decision: "reject" })} disabled={decide.isPending}>
                <X /> Reject
              </Button>
              <Button variant="success" size="sm" onClick={() => decide.mutate({ action, decision: "approve" })} disabled={decide.isPending || observe} title={observe ? "Observe mode: AutoOps never acts. Switch to Approval mode to run this." : undefined}>
                <Check /> Approve
              </Button>
            </div>
          </li>
        ))}
      </ul>
    </Card>
  );
}
