"use client";
import Link from "next/link";
import { FolderKanban, Plus, GitBranch, Boxes, ShieldCheck, ChevronRight } from "lucide-react";
import { PageHeader } from "@/components/page-header";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/empty-state";
import { ServiceStateDot } from "@/components/status";
import { ReadinessBadge } from "@/components/readiness/readiness-checklist";
import { useProjects, useServices, useSettings } from "@/lib/queries";
import type { ProjectProfile } from "@/lib/types";
import { projectHref } from "@/lib/routes";

function ProjectCard({ p }: { p: ProjectProfile }) {
  const services = useServices(p.project);
  const settings = useSettings();
  const mode = p.mode_override ?? settings.data?.mode;
  const rules = p.remediation.reduce((n, r) => n + r.targets.length, 0);
  return (
    <Link href={projectHref(p.project)} className="group">
      <Card className="flex h-full flex-col p-4 transition-colors group-hover:border-primary/40 group-hover:bg-muted/20">
        <div className="flex items-start gap-3">
          <div className="flex size-9 shrink-0 items-center justify-center rounded-lg border bg-muted/50">
            <FolderKanban className="size-4 text-muted-foreground" />
          </div>
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <span className="truncate font-semibold">{p.project}</span>
              {!p.enabled && <Badge variant="muted">paused</Badge>}
              <ReadinessBadge project={p.project} className="ml-auto" />
            </div>
            <div className="font-mono text-[11px] text-muted-foreground">compose: {p.compose_project ?? "—"}</div>
          </div>
          <ChevronRight className="size-4 text-muted-foreground transition-transform group-hover:translate-x-0.5" />
        </div>
        <p className="mt-3 line-clamp-2 text-[13px] text-muted-foreground">{p.description || "No description."}</p>
        <div className="mt-3 flex flex-wrap gap-1.5">
          {(services.data ?? Object.keys(p.services).map((s) => ({ service: s, state: "unknown" as const, health: "none" as const }))).map((s) => (
            <span key={s.service} className="inline-flex items-center gap-1.5 rounded-md border px-1.5 py-0.5 text-[11px]">
              <ServiceStateDot s={s} className="size-1.5 [&>span]:size-1.5" />
              {s.service}
            </span>
          ))}
        </div>
        <div className="mt-auto flex flex-wrap items-center gap-x-4 gap-y-1 border-t pt-3 text-xs text-muted-foreground">
          <span className="flex items-center gap-1.5">
            <Boxes className="size-3.5" /> {Object.keys(p.services).length} services
          </span>
          <span className="flex items-center gap-1.5">
            <ShieldCheck className="size-3.5" /> {rules} allowed actions
          </span>
          <span className="flex items-center gap-1.5">
            <GitBranch className="size-3.5" /> {p.repository ? "repo linked" : "no repo"}
          </span>
          <Badge variant={mode === "autonomous" ? "default" : "muted"} className="ml-auto capitalize">
            {mode ?? "—"}
            {p.mode_override ? " (override)" : ""}
          </Badge>
        </div>
      </Card>
    </Link>
  );
}

export default function ProjectsPage() {
  const { data, isLoading, error } = useProjects();
  return (
    <div>
      <PageHeader
        title="Projects"
        description="Each Compose project AutoOps watches, with its services and remediation allowlist."
        actions={
          <Button asChild>
            <Link href="/projects/new">
              <Plus /> Add project
            </Link>
          </Button>
        }
      />
      {error ? (
        <ErrorState error={error} />
      ) : isLoading ? (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {Array.from({ length: 3 }).map((_, i) => (
            <Skeleton key={i} className="h-56 rounded-xl" />
          ))}
        </div>
      ) : !data?.length ? (
        <Card>
          <EmptyState
            icon={FolderKanban}
            title="No projects yet"
            description="Add a running Docker Compose project and AutoOps starts watching it."
            action={
              <Button asChild>
                <Link href="/projects/new">
                  <Plus /> Add your first project
                </Link>
              </Button>
            }
          />
        </Card>
      ) : (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {data.map((p) => (
            <ProjectCard key={p.project} p={p} />
          ))}
        </div>
      )}
    </div>
  );
}
