"use client";
import { Suspense, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Plus, Search, Siren, X } from "lucide-react";
import { useQueryClient, useMutation } from "@tanstack/react-query";
import { toast } from "sonner";
import { PageHeader } from "@/components/page-header";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Select, SelectContent, SelectItem, SelectSeparator, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Skeleton } from "@/components/ui/skeleton";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { EmptyState, ErrorState } from "@/components/empty-state";
import { INCIDENT_STATUS, IncidentStatusBadge, SeverityIcon, SEVERITY, SOURCE_META, SourceBadge, TestBadge, isTestIncident } from "@/components/status";
import { MttrTimer, RelativeTime } from "@/components/time";
import { useIncidents, useProjects } from "@/lib/queries";
import { api, errorMessage } from "@/lib/api";
import type { Incident, IncidentSource, IncidentStatus, ManualIncident, Severity } from "@/lib/types";
import { cn } from "@/lib/utils";
import { incidentHref } from "@/lib/routes";

const ALL = "__all";

function NewIncidentDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const projects = useProjects();
  const router = useRouter();
  const qc = useQueryClient();
  const [form, setForm] = useState<ManualIncident>({ title: "", project: "", service: "", severity: "warning", description: "" });
  const project = projects.data?.find((p) => p.project === form.project);
  const create = useMutation({
    mutationFn: () => api.createIncident(form),
    onSuccess: (inc) => {
      qc.invalidateQueries({ queryKey: ["incidents"] });
      toast.success("Incident declared");
      onOpenChange(false);
      router.push(incidentHref(inc.id));
    },
    onError: (e) => toast.error("Couldn't create incident", { description: errorMessage(e) }),
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Declare an incident</DialogTitle>
          <DialogDescription>Manually open an incident. Use Re-investigate on it to run the agents.</DialogDescription>
        </DialogHeader>
        <div className="grid gap-3">
          <div className="grid gap-1.5">
            <Label htmlFor="t">Title</Label>
            <Input id="t" value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} placeholder="Checkout is slow for EU users" />
          </div>
          <div className="grid grid-cols-3 gap-3">
            <div className="grid gap-1.5">
              <Label>Project</Label>
              <Select value={form.project} onValueChange={(v) => setForm({ ...form, project: v, service: "" })}>
                <SelectTrigger className="w-full">
                  <SelectValue placeholder="Project" />
                </SelectTrigger>
                <SelectContent>
                  {projects.data?.map((p) => (
                    <SelectItem key={p.project} value={p.project}>
                      {p.project}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="grid gap-1.5">
              <Label>Service</Label>
              <Select value={form.service} onValueChange={(v) => setForm({ ...form, service: v })} disabled={!project}>
                <SelectTrigger className="w-full">
                  <SelectValue placeholder="Service" />
                </SelectTrigger>
                <SelectContent>
                  {Object.keys(project?.services ?? {}).map((s) => (
                    <SelectItem key={s} value={s}>
                      {s}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="grid gap-1.5">
              <Label>Severity</Label>
              <Select value={form.severity} onValueChange={(v) => setForm({ ...form, severity: v as Severity })}>
                <SelectTrigger className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {(Object.keys(SEVERITY) as Severity[]).map((s) => (
                    <SelectItem key={s} value={s}>
                      {SEVERITY[s].label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="d">Description</Label>
            <Textarea id="d" value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} placeholder="What are users seeing?" />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button onClick={() => create.mutate()} disabled={!form.title || !form.project || create.isPending}>
            Declare incident
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function IncidentsInner() {
  const params = useSearchParams();
  const router = useRouter();
  const [q, setQ] = useState(params.get("q") ?? "");
  const [status, setStatus] = useState<string>(params.get("status") ?? ALL);
  const [severity, setSeverity] = useState<string>(ALL);
  const [project, setProject] = useState<string>(params.get("project") ?? ALL);
  const [source, setSource] = useState<string>(params.get("source") ?? ALL);
  const [newOpen, setNewOpen] = useState(params.get("new") === "1");
  const projects = useProjects();

  // "active" is a dashboard-side filter over several statuses
  const serverStatus = status === ALL || status === "active" ? "" : (status as IncidentStatus);
  const { data, isLoading, error } = useIncidents({
    status: serverStatus,
    severity: severity === ALL ? "" : (severity as Severity),
    project: project === ALL ? "" : project,
    q: q.trim() || undefined,
  });
  const rows = useMemo(
    () =>
      (data ?? [])
        .filter((i: Incident) => status !== "active" || (i.status !== "resolved" && i.status !== "escalated"))
        // the API has no source filter: narrow client-side
        .filter((i: Incident) => source === ALL || (source === "test" ? isTestIncident(i) : i.source === source)),
    [data, status, source],
  );
  const filtered = status !== ALL || severity !== ALL || project !== ALL || source !== ALL || q;

  return (
    <div>
      <PageHeader
        title="Incidents"
        description="Every alert AutoOps grouped, investigated and (hopefully) fixed."
        actions={
          <Button onClick={() => setNewOpen(true)}>
            <Plus /> Declare incident
          </Button>
        }
      />
      <Card className="overflow-hidden">
        <div className="flex flex-wrap items-center gap-2 border-b p-3">
          <div className="relative min-w-52 flex-1">
            <Search className="absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
            <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search title, alert, service…" className="h-8 pl-8 text-[13px]" />
          </div>
          <Select value={status} onValueChange={setStatus}>
            <SelectTrigger size="sm" className="min-w-36">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ALL}>All statuses</SelectItem>
              <SelectItem value="active">Active</SelectItem>
              <SelectSeparator />
              {(Object.keys(INCIDENT_STATUS) as IncidentStatus[]).map((s) => (
                <SelectItem key={s} value={s}>
                  {INCIDENT_STATUS[s].label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select value={severity} onValueChange={setSeverity}>
            <SelectTrigger size="sm" className="min-w-32">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ALL}>All severities</SelectItem>
              {(Object.keys(SEVERITY) as Severity[]).map((s) => (
                <SelectItem key={s} value={s}>
                  {SEVERITY[s].label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select value={project} onValueChange={setProject}>
            <SelectTrigger size="sm" className="min-w-36">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ALL}>All projects</SelectItem>
              {projects.data?.map((p) => (
                <SelectItem key={p.project} value={p.project}>
                  {p.project}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select value={source} onValueChange={setSource}>
            <SelectTrigger size="sm" className="min-w-36" aria-label="Filter by source">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ALL}>All sources</SelectItem>
              {(Object.keys(SOURCE_META) as IncidentSource[]).map((s) => (
                <SelectItem key={s} value={s}>
                  {SOURCE_META[s].label}
                </SelectItem>
              ))}
              <SelectSeparator />
              <SelectItem value="test">Test incidents</SelectItem>
            </SelectContent>
          </Select>
          {filtered && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                setQ("");
                setStatus(ALL);
                setSeverity(ALL);
                setProject(ALL);
                setSource(ALL);
              }}
            >
              <X /> Clear
            </Button>
          )}
          <span className="ml-auto text-xs text-muted-foreground tabular">{rows.length} incidents</span>
        </div>
        {error ? (
          <ErrorState error={error} className="m-3" />
        ) : (
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead className="w-8"></TableHead>
                <TableHead>Incident</TableHead>
                <TableHead>Service</TableHead>
                <TableHead>Status</TableHead>
                <TableHead className="hidden xl:table-cell">Source</TableHead>
                <TableHead>Started</TableHead>
                <TableHead className="text-right">MTTR</TableHead>
                <TableHead className="hidden lg:table-cell">Fixed by</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {isLoading &&
                Array.from({ length: 8 }).map((_, i) => (
                  <TableRow key={i}>
                    <TableCell colSpan={8}>
                      <Skeleton className="h-5 w-full" />
                    </TableCell>
                  </TableRow>
                ))}
              {!isLoading && !rows.length && (
                <TableRow className="hover:bg-transparent">
                  <TableCell colSpan={8}>
                    <EmptyState icon={Siren} title={filtered ? "No incidents match these filters" : "No incidents yet"} description={filtered ? "Try clearing a filter." : "When an alert fires, it shows up here within seconds."} />
                  </TableCell>
                </TableRow>
              )}
              {rows.map((i) => (
                <TableRow key={i.id} className="cursor-pointer" onClick={() => router.push(incidentHref(i.id))}>
                  <TableCell className="pr-0">
                    <SeverityIcon severity={i.severity} />
                  </TableCell>
                  <TableCell className="max-w-[420px]">
                    <Link href={incidentHref(i.id)} className="block truncate font-medium hover:underline" onClick={(e) => e.stopPropagation()}>
                      {i.title}
                    </Link>
                    <div className="mt-0.5 flex items-center gap-1.5 font-mono text-[11px] text-muted-foreground">
                      <span className="truncate">{i.alert_name}</span>
                      {/* the Source column is hidden below xl: keep detector sources and tests visible */}
                      {(i.source === "log_watch" || i.source === "health_probe") && <SourceBadge source={i.source} className="xl:hidden" />}
                      {isTestIncident(i) && <TestBadge />}
                    </div>
                  </TableCell>
                  <TableCell className="font-mono text-xs whitespace-nowrap text-muted-foreground">
                    {i.project}/<span className="text-foreground">{i.service}</span>
                  </TableCell>
                  <TableCell>
                    <IncidentStatusBadge status={i.status} />
                  </TableCell>
                  <TableCell className="hidden xl:table-cell">
                    <SourceBadge source={i.source} />
                  </TableCell>
                  <TableCell className="text-xs text-muted-foreground">
                    <RelativeTime iso={i.started_at} />
                  </TableCell>
                  <TableCell className={cn("text-right text-xs", i.resolved_at ? "" : "text-primary")}>
                    {i.status === "escalated" ? <span className="text-muted-foreground">—</span> : <MttrTimer startedAt={i.started_at} resolvedAt={i.resolved_at} mttrSeconds={i.mttr_seconds} />}
                  </TableCell>
                  <TableCell className="hidden text-xs lg:table-cell">
                    {i.resolved_by ? <span className={i.resolved_by === "autoops" ? "text-primary" : "text-muted-foreground"}>{i.resolved_by}</span> : <span className="text-muted-foreground">—</span>}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </Card>
      <NewIncidentDialog open={newOpen} onOpenChange={setNewOpen} />
    </div>
  );
}

export default function IncidentsPage() {
  return (
    <Suspense fallback={<Skeleton className="h-96 w-full" />}>
      <IncidentsInner />
    </Suspense>
  );
}
