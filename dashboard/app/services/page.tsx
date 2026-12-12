"use client";
import { Suspense, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import Link from "next/link";
import { Boxes, Cpu, MemoryStick, RotateCcw, ScrollText, Clock, Siren, RefreshCw, Search, Pause, Play } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { PageHeader } from "@/components/page-header";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { Meter } from "@/components/ui/progress";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { EmptyState, ErrorState } from "@/components/empty-state";
import { HealthBadge, ServiceStateDot, serviceTone } from "@/components/status";
import { LogBlock } from "@/components/incident/evidence";
import { useProjects, useServices, qk } from "@/lib/queries";
import { api } from "@/lib/api";
import { formatBytes, formatDuration } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { ServiceStatus } from "@/lib/types";

function ServiceCard({ s, type, critical, onLogs }: { s: ServiceStatus; type?: string; critical?: boolean; onLogs: () => void }) {
  const tone = serviceTone(s);
  const memRatio = s.memory_bytes && s.memory_limit_bytes ? s.memory_bytes / s.memory_limit_bytes : 0;
  const cpu = s.cpu_percent ?? 0;
  return (
    <Card className={cn("flex flex-col p-4 transition-colors", tone === "critical" && "border-critical/40", tone === "warning" && "border-warning/40")}>
      <div className="flex items-start gap-2.5">
        <ServiceStateDot s={s} className="mt-1.5" />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <span className="truncate font-semibold">{s.service}</span>
            {critical && <span className="rounded bg-muted px-1 text-[10px] font-medium text-muted-foreground">critical</span>}
          </div>
          <div className="truncate font-mono text-[11px] text-muted-foreground">{s.container}</div>
        </div>
        <HealthBadge s={s} />
      </div>
      <div className="mt-4 space-y-3">
        <div>
          <div className="mb-1 flex items-center justify-between text-xs">
            <span className="flex items-center gap-1.5 text-muted-foreground">
              <Cpu className="size-3.5" /> CPU
            </span>
            <span className="font-mono tabular">{s.cpu_percent === null ? "—" : `${cpu.toFixed(1)}%`}</span>
          </div>
          <Meter value={cpu / 100} tone={cpu > 85 ? "critical" : cpu > 60 ? "warning" : "primary"} />
        </div>
        <div>
          <div className="mb-1 flex items-center justify-between text-xs">
            <span className="flex items-center gap-1.5 text-muted-foreground">
              <MemoryStick className="size-3.5" /> Memory
            </span>
            <span className="font-mono tabular">
              {formatBytes(s.memory_bytes)}
              {s.memory_limit_bytes ? <span className="text-muted-foreground"> / {formatBytes(s.memory_limit_bytes)}</span> : null}
            </span>
          </div>
          <Meter value={memRatio} tone={memRatio > 0.9 ? "critical" : memRatio > 0.75 ? "warning" : "primary"} />
        </div>
      </div>
      <dl className="mt-4 grid grid-cols-3 gap-2 border-t pt-3 text-xs">
        <div>
          <dt className="flex items-center gap-1 text-muted-foreground">
            <RotateCcw className="size-3" /> Restarts
          </dt>
          <dd className={cn("mt-0.5 font-mono tabular", s.restart_count > 3 && "text-warning")}>{s.restart_count}</dd>
        </div>
        <div>
          <dt className="flex items-center gap-1 text-muted-foreground">
            <Clock className="size-3" /> Uptime
          </dt>
          <dd className="mt-0.5 font-mono tabular">{formatDuration(s.uptime_seconds, { compact: true })}</dd>
        </div>
        <div>
          <dt className="flex items-center gap-1 text-muted-foreground">
            <Siren className="size-3" /> Incidents
          </dt>
          <dd className={cn("mt-0.5 font-mono tabular", s.open_incidents > 0 && "text-critical")}>
            {s.open_incidents > 0 ? <Link href={`/incidents?project=${s.project}&status=active`}>{s.open_incidents} open</Link> : "0"}
          </dd>
        </div>
      </dl>
      <div className="mt-3 flex items-center gap-2">
        <span className="min-w-0 flex-1 truncate font-mono text-[11px] text-muted-foreground" title={s.image ?? ""}>
          {type && <span className="mr-1.5 rounded bg-muted px-1 py-0.5 font-sans text-[10px]">{type}</span>}
          {s.image ?? "—"}
        </span>
        <Button variant="outline" size="xs" onClick={onLogs}>
          <ScrollText /> Logs
        </Button>
      </div>
    </Card>
  );
}

function LogsDrawer({ project, service, onClose }: { project: string; service: string | null; onClose: () => void }) {
  const [tail, setTail] = useState(200);
  const [follow, setFollow] = useState(true);
  const [filter, setFilter] = useState("");
  const logs = useQuery({
    queryKey: qk.logs(project, service ?? "", tail),
    queryFn: () => api.serviceLogs(project, service!, tail),
    enabled: !!service,
    refetchInterval: follow ? 4000 : false,
  });
  const lines = (logs.data?.lines ?? []).filter((l) => !filter || l.toLowerCase().includes(filter.toLowerCase()));
  return (
    <Sheet open={!!service} onOpenChange={(o) => !o && onClose()}>
      <SheetContent className="sm:max-w-3xl">
        <SheetHeader>
          <SheetTitle className="font-mono">
            {project}/{service}
          </SheetTitle>
          <SheetDescription>Container logs (docker logs --tail {tail})</SheetDescription>
        </SheetHeader>
        <div className="flex flex-wrap items-center gap-2 border-b p-3">
          <div className="relative min-w-40 flex-1">
            <Search className="absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
            <Input value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="Filter lines (e.g. ERROR)" className="h-8 pl-8 text-[13px]" />
          </div>
          <Select value={String(tail)} onValueChange={(v) => setTail(Number(v))}>
            <SelectTrigger size="sm">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {[100, 200, 500, 1000].map((n) => (
                <SelectItem key={n} value={String(n)}>
                  Last {n}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button variant={follow ? "secondary" : "outline"} size="sm" onClick={() => setFollow(!follow)}>
            {follow ? <Pause /> : <Play />} {follow ? "Following" : "Paused"}
          </Button>
          <Button variant="ghost" size="icon-sm" onClick={() => logs.refetch()} aria-label="Refresh">
            <RefreshCw className={cn(logs.isFetching && "animate-spin")} />
          </Button>
        </div>
        <div className="min-h-0 flex-1 p-3">
          {logs.isLoading ? (
            <Skeleton className="h-full w-full" />
          ) : logs.error ? (
            <ErrorState error={logs.error} />
          ) : lines.length ? (
            <LogBlock content={lines.join("\n")} className="h-full max-h-none" />
          ) : (
            <EmptyState icon={ScrollText} title="No log lines" description={filter ? "Nothing matches the filter." : "The container has not logged anything."} />
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}

function ServicesInner() {
  const params = useSearchParams();
  const router = useRouter();
  const projects = useProjects();
  const selected = params.get("project") ?? projects.data?.[0]?.project ?? "";
  const profile = projects.data?.find((p) => p.project === selected);
  const services = useServices(selected);
  const [logsFor, setLogsFor] = useState<string | null>(null);
  const bad = (services.data ?? []).filter((s) => serviceTone(s) !== "success").length;

  return (
    <div>
      <PageHeader
        title="Services"
        description="Live container state from Docker for every onboarded project."
        actions={
          projects.data && projects.data.length > 0 ? (
            <Tabs value={selected} onValueChange={(v) => router.replace(`/services?project=${v}`)}>
              <TabsList>
                {projects.data.map((p) => (
                  <TabsTrigger key={p.project} value={p.project}>
                    {p.project}
                  </TabsTrigger>
                ))}
              </TabsList>
            </Tabs>
          ) : null
        }
      />
      {projects.isLoading ? (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {Array.from({ length: 6 }).map((_, i) => (
            <Skeleton key={i} className="h-64 rounded-xl" />
          ))}
        </div>
      ) : !projects.data?.length ? (
        <Card>
          <EmptyState icon={Boxes} title="No projects onboarded" description="Add a project to start monitoring its containers." action={<Button asChild><Link href="/projects/new">Onboard a project</Link></Button>} />
        </Card>
      ) : (
        <>
          <div className="mb-3 flex items-center gap-3 text-sm">
            <span className="text-muted-foreground">{profile?.description}</span>
            <span className={cn("ml-auto shrink-0 text-xs", bad ? "text-critical" : "text-success")}>
              {services.data ? (bad ? `${bad} of ${services.data.length} degraded` : `All ${services.data.length} services healthy`) : ""}
            </span>
          </div>
          {services.error ? (
            <ErrorState error={services.error} />
          ) : (
            <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
              {services.isLoading && Array.from({ length: 5 }).map((_, i) => <Skeleton key={i} className="h-64 rounded-xl" />)}
              {services.data?.map((s) => (
                <ServiceCard key={s.service} s={s} type={profile?.services[s.service]?.type} critical={profile?.services[s.service]?.critical} onLogs={() => setLogsFor(s.service)} />
              ))}
            </div>
          )}
          <LogsDrawer project={selected} service={logsFor} onClose={() => setLogsFor(null)} />
        </>
      )}
    </div>
  );
}

export default function ServicesPage() {
  return (
    <Suspense fallback={<Skeleton className="h-96 w-full" />}>
      <ServicesInner />
    </Suspense>
  );
}
