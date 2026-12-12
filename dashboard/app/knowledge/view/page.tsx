"use client";
import { Suspense } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { ChevronLeft, SearchX, Trash2, ArrowUpRight } from "lucide-react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle, AlertDialogTrigger } from "@/components/ui/alert-dialog";
import { Markdown } from "@/components/markdown";
import { CategoryBadge } from "@/components/status";
import { EmptyState, ErrorState } from "@/components/empty-state";
import { usePostmortem } from "@/lib/queries";
import { api, ApiError, errorMessage } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import { incidentHref } from "@/lib/routes";

function PostmortemView({ id }: { id: string }) {
  const router = useRouter();
  const qc = useQueryClient();
  const { data: p, isLoading, error } = usePostmortem(id);
  const del = useMutation({
    mutationFn: () => api.deletePostmortem(id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["postmortems"] });
      toast.success("Postmortem deleted");
      router.push("/knowledge");
    },
    onError: (e) => toast.error("Delete failed", { description: errorMessage(e) }),
  });

  if (isLoading)
    return (
      <div className="space-y-3">
        <Skeleton className="h-6 w-1/2" />
        <Skeleton className="h-96 w-full" />
      </div>
    );
  if (error instanceof ApiError && error.status === 404) return <EmptyState icon={SearchX} title="Postmortem not found" className="py-24" />;
  if (error || !p) return <ErrorState error={error} />;

  const facts: [string, React.ReactNode][] = [
    ["Project", p.project ?? "any"],
    ["Service", p.service ?? "—"],
    ["Category", <CategoryBadge key="c" category={p.category} />],
    ["Source", <Badge key="s" variant={p.source === "generated" ? "default" : "muted"}>{p.source}</Badge>],
    ["Created", formatDateTime(p.created_at)],
  ];

  return (
    <div className="space-y-4">
      <Link href="/knowledge" className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground">
        <ChevronLeft className="size-3.5" /> Knowledge base
      </Link>
      <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,1fr)_300px]">
        <Card className="p-6">
          <Markdown className="max-w-3xl">{p.markdown || `# ${p.title}\n\n${p.symptoms}\n\n## Root cause\n${p.root_cause}\n\n## Resolution\n${p.resolution}`}</Markdown>
        </Card>
        <div className="space-y-4">
          <Card className="p-4">
            <dl className="grid grid-cols-[80px_1fr] items-center gap-x-3 gap-y-2 text-[13px]">
              {facts.map(([k, v]) => (
                <div key={k} className="contents">
                  <dt className="text-muted-foreground">{k}</dt>
                  <dd>{v}</dd>
                </div>
              ))}
            </dl>
            {p.tags.length > 0 && (
              <div className="mt-3 flex flex-wrap gap-1.5">
                {p.tags.map((t) => (
                  <span key={t} className="rounded bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground">
                    #{t}
                  </span>
                ))}
              </div>
            )}
            {p.incident_id && (
              <Button variant="outline" size="sm" className="mt-4 w-full" asChild>
                <Link href={incidentHref(p.incident_id)}>
                  Source incident <ArrowUpRight />
                </Link>
              </Button>
            )}
          </Card>
          <AlertDialog>
            <AlertDialogTrigger asChild>
              <Button variant="ghost" size="sm" className="w-full text-destructive hover:text-destructive">
                <Trash2 /> Delete postmortem
              </Button>
            </AlertDialogTrigger>
            <AlertDialogContent>
              <AlertDialogHeader>
                <AlertDialogTitle>Delete this postmortem?</AlertDialogTitle>
                <AlertDialogDescription>It is removed from Qdrant and will no longer be matched against new incidents.</AlertDialogDescription>
              </AlertDialogHeader>
              <AlertDialogFooter>
                <AlertDialogCancel>Cancel</AlertDialogCancel>
                <AlertDialogAction variant="destructive" onClick={() => del.mutate()}>
                  Delete
                </AlertDialogAction>
              </AlertDialogFooter>
            </AlertDialogContent>
          </AlertDialog>
        </div>
      </div>
    </div>
  );
}

function PostmortemPageByQuery() {
  const id = useSearchParams().get("id") ?? "";
  return <PostmortemView key={id} id={id} />;
}

export default function PostmortemPage() {
  return (
    <Suspense fallback={null}>
      <PostmortemPageByQuery />
    </Suspense>
  );
}
