"use client";
import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { SearchX } from "lucide-react";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/empty-state";
import { ProjectEditor } from "@/components/projects/project-editor";
import { ReadinessChecklist } from "@/components/readiness/readiness-checklist";
import { useProject } from "@/lib/queries";
import { ApiError } from "@/lib/api";

function Project({ name: project }: { name: string }) {
  const { data, isLoading, error } = useProject(project);
  if (isLoading)
    return (
      <div className="space-y-4">
        <Skeleton className="h-8 w-60" />
        <Skeleton className="h-48 w-full rounded-xl" />
        <Skeleton className="h-64 w-full rounded-xl" />
      </div>
    );
  if (error instanceof ApiError && error.status === 404) return <EmptyState icon={SearchX} title="Project not found" description={project} className="py-24" />;
  if (error || !data) return <ErrorState error={error} />;
  // remount with a fresh baseline whenever the saved profile changes
  return <ProjectEditor key={JSON.stringify(data)} initial={data} isNew={false} afterHeader={<ReadinessChecklist project={data.project} showTestButton />} />;
}

function ProjectPageByQuery() {
  const name = useSearchParams().get("name") ?? "";
  return <Project key={name} name={name} />;
}

export default function ProjectPage() {
  return (
    <Suspense fallback={null}>
      <ProjectPageByQuery />
    </Suspense>
  );
}
