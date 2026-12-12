"use client";
import Link from "next/link";
import { Card } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { ServiceStateDot, serviceTone } from "@/components/status";
import { Tip } from "@/components/ui/tooltip";
import { useProjects, useServices } from "@/lib/queries";
import { formatBytes } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { ProjectProfile } from "@/lib/types";

function ProjectHealth({ project }: { project: ProjectProfile }) {
  const { data, isLoading } = useServices(project.project);
  const bad = (data ?? []).filter((s) => serviceTone(s) !== "success").length;
  return (
    <div>
      <div className="mb-2 flex items-center gap-2">
        <Link href={`/services?project=${project.project}`} className="text-[13px] font-medium hover:underline">
          {project.project}
        </Link>
        {!project.enabled && <span className="text-[11px] text-muted-foreground">(monitoring off)</span>}
        <span className={cn("ml-auto text-xs", bad ? "text-critical" : "text-muted-foreground")}>
          {isLoading ? "" : bad ? `${bad} degraded` : `${data?.length ?? 0} healthy`}
        </span>
      </div>
      <div className="grid grid-cols-[repeat(auto-fill,minmax(132px,1fr))] gap-2">
        {isLoading && Array.from({ length: 5 }).map((_, i) => <Skeleton key={i} className="h-[52px]" />)}
        {data?.map((s) => {
          const tone = serviceTone(s);
          return (
            <Tip
              key={s.service}
              content={
                <div className="space-y-0.5">
                  <div className="font-medium">{s.container}</div>
                  <div>
                    {s.state} · {s.health} · CPU {s.cpu_percent?.toFixed(1) ?? "—"}% · {formatBytes(s.memory_bytes)}
                  </div>
                  <div>restarts {s.restart_count}</div>
                </div>
              }
            >
              <Link
                href={`/services?project=${s.project}`}
                className={cn(
                  "flex flex-col gap-1 rounded-lg border px-2.5 py-2 transition-colors hover:bg-muted/50",
                  tone === "critical" && "border-critical/40 bg-critical/[0.06]",
                  tone === "warning" && "border-warning/40 bg-warning/[0.06]",
                )}
              >
                <div className="flex items-center gap-1.5">
                  <ServiceStateDot s={s} />
                  <span className="truncate text-[13px] font-medium">{s.service}</span>
                  {s.open_incidents > 0 && <span className="ml-auto rounded bg-critical/15 px-1 text-[10px] font-semibold text-critical">{s.open_incidents}</span>}
                </div>
                <div className="flex items-center justify-between font-mono text-[10.5px] text-muted-foreground tabular">
                  <span>{s.cpu_percent?.toFixed(1) ?? "—"}%</span>
                  <span>{formatBytes(s.memory_bytes)}</span>
                </div>
              </Link>
            </Tip>
          );
        })}
      </div>
    </div>
  );
}

export function ServiceHealthGrid() {
  const { data, isLoading } = useProjects();
  return (
    <Card className="p-4">
      <div className="mb-3 flex items-center justify-between">
        <h3 className="text-sm font-semibold">Service health</h3>
        <Link href="/services" className="text-xs text-muted-foreground hover:text-foreground">
          All services →
        </Link>
      </div>
      <div className="space-y-4">
        {isLoading && <Skeleton className="h-24 w-full" />}
        {data?.map((p) => <ProjectHealth key={p.project} project={p} />)}
      </div>
    </Card>
  );
}
