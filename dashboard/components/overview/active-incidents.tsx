"use client";
import Link from "next/link";
import { CheckCircle2 } from "lucide-react";
import { useIncidents } from "@/lib/queries";
import { IncidentStatusBadge, SeverityIcon } from "@/components/status";
import { MttrTimer } from "@/components/time";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState } from "@/components/empty-state";
import { incidentHref } from "@/lib/routes";

export function ActiveIncidents() {
  const { data, isLoading } = useIncidents({});
  const active = (data ?? []).filter((i) => i.status !== "resolved" && i.status !== "escalated");
  if (isLoading) return <Skeleton className="h-28 w-full" />;
  if (!active.length) return <EmptyState icon={CheckCircle2} title="All clear" description="No active incidents right now." className="py-6" />;
  return (
    <ul className="space-y-1">
      {active.map((i) => (
        <li key={i.id}>
          <Link href={incidentHref(i.id)} className="flex items-start gap-2.5 rounded-md px-2 py-2 transition-colors hover:bg-muted/50">
            <SeverityIcon severity={i.severity} className="mt-0.5" />
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2">
                <div className="min-w-0 flex-1 truncate text-[13px] font-medium">{i.title}</div>
                <MttrTimer startedAt={i.started_at} resolvedAt={i.resolved_at} mttrSeconds={i.mttr_seconds} className="shrink-0 text-xs text-muted-foreground" />
              </div>
              <div className="mt-1 flex items-center gap-2">
                <IncidentStatusBadge status={i.status} />
                <span className="truncate text-[11px] text-muted-foreground">
                  {i.project}/{i.service} · {i.alert_name}
                </span>
              </div>
            </div>
          </Link>
        </li>
      ))}
    </ul>
  );
}
