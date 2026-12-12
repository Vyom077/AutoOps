"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowDownToLine, ChevronLeft, Copy, GitCommitHorizontal, Octagon, Play, RotateCcw, WrapText, CheckCircle2, XCircle, TriangleAlert } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/empty-state";
import { Duration } from "@/components/time";
import { DeployStatusBadge, STEP_ICON, isRunning, methodLabel, shortSha } from "./deploy-status";
import { api } from "@/lib/api";
import { onLiveEvent } from "@/lib/live";
import { useDeployment } from "@/lib/queries";
import { useDeploy, useDeploymentCommand } from "@/lib/mutations";
import { qk } from "@/lib/queries";
import { cn } from "@/lib/utils";
import type { Deployment } from "@/lib/types";
import { deploymentHref, incidentHref } from "@/lib/routes";

function lineClass(line: string): string {
  if (line.startsWith("==>")) return "mt-2 font-semibold text-sky-300";
  if (/^(FAILED|Cancel)|NOT ok|failed|error|Error|refused|denied/.test(line)) return "text-red-400";
  if (/rolling back|Rolled back|WARN|warning|not resolved yet/i.test(line)) return "text-amber-300";
  if (/Successfully|resolved|: ok|\bok\b|Built |Pulled |healthy/.test(line)) return "text-emerald-300";
  if (/^\s*(--->|Step \d+\/\d+|#\d+)/.test(line)) return "text-zinc-400";
  return "text-zinc-300";
}

function Banner({ dep }: { dep: Deployment }) {
  if (isRunning(dep)) return null;
  const cfg =
    dep.status === "succeeded"
      ? { icon: CheckCircle2, cls: "border-emerald-500/30 bg-emerald-500/10 text-emerald-200", title: dep.method === "rollback" ? "Previous version restored" : "The fix is deployed and the service is healthy", body: dep.incident_resolved ? "The incident is resolved." : dep.method === "rollback" ? "The incident stays open: the fix is not running." : "The incident resolves as soon as its alert is quiet; AutoOps keeps checking." }
      : dep.status === "rolled_back"
        ? { icon: TriangleAlert, cls: "border-amber-500/30 bg-amber-500/10 text-amber-100", title: "The new version failed and was rolled back", body: dep.error ?? "" }
        : dep.status === "cancelled"
          ? { icon: Octagon, cls: "border-zinc-500/30 bg-zinc-500/10 text-zinc-200", title: "Cancelled", body: dep.error ?? "Nothing was changed." }
          : { icon: XCircle, cls: "border-red-500/30 bg-red-500/10 text-red-200", title: "The deployment failed", body: dep.error ?? "" };
  const Icon = cfg.icon;
  return (
    <div className={cn("flex gap-3 rounded-lg border px-4 py-3 text-[13px]", cfg.cls)} role="status" data-testid="deploy-banner">
      <Icon className="mt-0.5 size-4 shrink-0" />
      <div className="min-w-0">
        <div className="font-semibold">{cfg.title}</div>
        {cfg.body && <div className="mt-0.5 break-words opacity-90">{cfg.body}</div>}
      </div>
    </div>
  );
}

/** Full-screen deployment console: step rail on the left, a live terminal on the right. */
export function DeployConsole({ id }: { id: string }) {
  const router = useRouter();
  const qc = useQueryClient();
  const { data: dep, error, isLoading } = useDeployment(id);
  const command = useDeploymentCommand();
  const redeploy = useDeploy();
  const [lines, setLines] = useState<string[] | null>(null);
  const [follow, setFollow] = useState(true);
  const [wrap, setWrap] = useState(true);
  const seeded = useRef(false);
  const synced = useRef(false);
  const box = useRef<HTMLDivElement>(null);

  // the stored log first (works after a page reload) ...
  useEffect(() => {
    if (!seeded.current && dep && dep.log !== undefined && dep.log !== null) {
      seeded.current = true;
      setLines(dep.log ? dep.log.split("\n") : []);
    }
  }, [dep]);
  // ... then every line as it is streamed
  useEffect(
    () =>
      onLiveEvent((ev) => {
        if (ev.type === "deployment.log" && ev.data.id === id) setLines((prev) => (prev ? [...prev, ev.data.line] : prev));
      }),
    [id],
  );
  // when it finishes, replace the streamed text by the stored log (nothing lost in between)
  const finished = !!dep && !isRunning(dep);
  useEffect(() => {
    if (!finished || synced.current) return;
    synced.current = true;
    api
      .deployment(id)
      .then((d) => {
        if (d.log) setLines(d.log.split("\n"));
        qc.setQueryData(qk.deployment(id), d);
      })
      .catch(() => {});
  }, [finished, id, qc]);

  useEffect(() => {
    if (follow && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [lines, follow]);
  const onScroll = useCallback(() => {
    const el = box.current;
    if (!el) return;
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
    setFollow((f) => (f !== atBottom ? atBottom : f));
  }, []);

  const text = useMemo(() => (lines ?? []).join("\n"), [lines]);

  if (isLoading) return <div className="p-6"><Skeleton className="h-[70vh] w-full" /></div>;
  if (error || !dep) return <div className="p-6"><ErrorState error={error ?? new Error("Deployment not found. It may have been removed.")} /></div>;

  const running = isRunning(dep);
  const startedAt = dep.started_at ?? dep.created_at;
  const backHref = dep.incident_id ? incidentHref(dep.incident_id) : "/incidents";

  return (
    <div className="flex h-svh min-h-0 flex-col bg-background" data-testid="deploy-console">
      <header className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b px-4 py-3 lg:px-6">
        <Link href={backHref} className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground">
          <ChevronLeft className="size-3.5" /> Back to incident
        </Link>
        <div className="flex min-w-0 items-center gap-2">
          <h1 className="truncate text-base font-semibold tracking-tight">
            {dep.method === "rollback" ? "Rolling back" : "Deploying fix to"} <span className="font-mono">{dep.service}</span>
          </h1>
          <DeployStatusBadge status={dep.status} />
        </div>
        <dl className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
          <div className="flex items-center gap-1">
            <dt className="sr-only">Project</dt>
            <dd>{dep.project}</dd>
          </div>
          <div className="flex items-center gap-1" title={dep.commit_sha ?? ""}>
            <GitCommitHorizontal className="size-3.5" />
            <dd className="font-mono" data-testid="deploy-commit">{shortSha(dep.commit_sha)}</dd>
          </div>
          <div>{methodLabel(dep.method)}</div>
          <div className="flex items-center gap-1">
            <dt>Duration</dt>
            <dd><Duration from={startedAt} to={dep.finished_at} /></dd>
          </div>
        </dl>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          {running && dep.can_cancel && (
            <Button size="sm" variant="outline" disabled={command.isPending} onClick={() => command.mutate({ id: dep.id, cmd: "cancel" })}>
              <Octagon /> Cancel
            </Button>
          )}
          {!running && dep.can_rollback && (
            <Button
              size="sm"
              variant="outline"
              disabled={command.isPending}
              onClick={async () => {
                const next = await command.mutateAsync({ id: dep.id, cmd: "rollback" });
                router.push(deploymentHref(next.id));
              }}
            >
              <RotateCcw /> Roll back
            </Button>
          )}
          {!running && (dep.status === "failed" || dep.status === "rolled_back" || dep.status === "cancelled") && dep.incident_id && dep.method !== "rollback" && (
            <Button
              size="sm"
              disabled={redeploy.isPending}
              onClick={async () => {
                const next = await redeploy.mutateAsync(dep.incident_id!);
                router.push(deploymentHref(next.id));
              }}
            >
              <Play /> Retry
            </Button>
          )}
          <Button size="sm" variant="ghost" asChild>
            <Link href="/deployments">All deployments</Link>
          </Button>
        </div>
      </header>

      <div className="flex min-h-0 flex-1 flex-col gap-3 p-3 lg:flex-row lg:p-4">
        <aside className="shrink-0 lg:w-64" aria-label="Deployment steps">
          <ol className="flex gap-2 overflow-x-auto pb-1 lg:flex-col lg:gap-0 lg:overflow-visible" data-testid="deploy-steps">
            {dep.steps.map((s, i) => {
              const v = STEP_ICON[s.status];
              const Icon = v.icon;
              return (
                <li key={s.id} data-step={s.id} data-status={s.status} className="relative flex min-w-36 items-start gap-2.5 rounded-md border bg-card px-3 py-2 lg:min-w-0 lg:border-0 lg:bg-transparent lg:px-0 lg:py-0">
                  <div className="flex flex-col items-center lg:self-stretch">
                    <Icon className={cn("size-4 shrink-0", v.cls, v.spin && "animate-spin")} />
                    {i < dep.steps.length - 1 && <span className="mt-1 hidden w-px flex-1 bg-border lg:block lg:min-h-6" />}
                  </div>
                  <div className="min-w-0 lg:pb-4">
                    <div className={cn("text-[13px] leading-5 font-medium", s.status === "pending" && "text-muted-foreground")}>{s.title}</div>
                    <div className="text-[11px] text-muted-foreground">
                      {s.status === "running" ? <Duration from={s.started_at} to={null} /> : s.started_at && s.finished_at ? <Duration from={s.started_at} to={s.finished_at} /> : s.status === "skipped" ? "skipped" : " "}
                    </div>
                  </div>
                </li>
              );
            })}
          </ol>
          {(dep.image_before || dep.image_after) && (
            <dl className="mt-3 hidden space-y-1 rounded-md border bg-card p-3 text-[11px] text-muted-foreground lg:block">
              <div>
                <dt>Image before</dt>
                <dd className="truncate font-mono text-foreground/80" title={dep.image_before ?? ""}>{dep.image_before?.slice(0, 19) ?? "—"}</dd>
              </div>
              <div>
                <dt>Image now</dt>
                <dd className="truncate font-mono text-foreground/80" title={dep.image_after ?? ""}>{dep.image_after?.slice(0, 19) ?? "—"}</dd>
              </div>
            </dl>
          )}
        </aside>

        <section className="flex min-h-0 min-w-0 flex-1 flex-col gap-3">
          <Banner dep={dep} />
          <div className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-lg border border-zinc-800 bg-[#09090b]">
            <div className="flex items-center gap-2 border-b border-zinc-800 px-3 py-1.5 text-xs text-zinc-400">
              <span className="font-mono">deployment {dep.id.slice(0, 8)}</span>
              {running && <span className="flex items-center gap-1 text-sky-300"><span className="size-1.5 animate-pulse rounded-full bg-sky-400" /> live</span>}
              <div className="ml-auto flex items-center gap-1">
                <Button size="xs" variant="ghost" className={cn("text-zinc-300 hover:text-white", follow && "bg-zinc-800")} onClick={() => setFollow(!follow)} aria-pressed={follow} data-testid="deploy-follow">
                  <ArrowDownToLine /> Follow
                </Button>
                <Button size="xs" variant="ghost" className={cn("text-zinc-300 hover:text-white", wrap && "bg-zinc-800")} onClick={() => setWrap(!wrap)} aria-pressed={wrap} data-testid="deploy-wrap">
                  <WrapText /> Wrap
                </Button>
                <Button
                  size="xs"
                  variant="ghost"
                  className="text-zinc-300 hover:text-white"
                  data-testid="deploy-copy"
                  onClick={() => navigator.clipboard?.writeText(text).then(() => toast.success("Log copied"), () => toast.error("Couldn't copy"))}
                >
                  <Copy /> Copy
                </Button>
              </div>
            </div>
            <div ref={box} onScroll={onScroll} className="min-h-0 flex-1 overflow-auto px-3 py-2 font-mono text-[12.5px] leading-[1.55] scrollbar-thin" data-testid="deploy-log" role="log" aria-live="off">
              {lines === null ? (
                <div className="text-zinc-500">Loading log…</div>
              ) : lines.length === 0 ? (
                <div className="text-zinc-500">Waiting for output…</div>
              ) : (
                lines.map((ln, i) => (
                  <div key={i} className={cn(lineClass(ln), wrap ? "break-words whitespace-pre-wrap" : "whitespace-pre")}>
                    {ln || " "}
                  </div>
                ))
              )}
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}
