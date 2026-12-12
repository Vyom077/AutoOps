"use client";
import Link from "next/link";
import { Radio } from "lucide-react";
import { useActivity, type ActivityItem } from "@/lib/activity";
import { useAudit } from "@/lib/queries";
import { useNow } from "@/lib/use-now";
import { relativeTime } from "@/lib/format";
import { EmptyState } from "@/components/empty-state";
import { cn } from "@/lib/utils";
import { incidentHref } from "@/lib/routes";

const toneColor: Record<ActivityItem["tone"], string> = {
  critical: "bg-critical",
  warning: "bg-warning",
  info: "bg-info",
  success: "bg-success",
  neutral: "bg-pending",
  primary: "bg-primary",
};

export function ActivityFeed({ className }: { className?: string }) {
  const live = useActivity();
  const audit = useAudit();
  const now = useNow();
  // seed with recent audit history so the feed is never empty on load
  const history: ActivityItem[] = (audit.data ?? []).slice(0, 25).map((a) => ({
    id: a.id,
    at: Date.parse(a.at),
    kind: "incident",
    tone: a.action.includes("resolved") || a.action.includes("executed") ? "success" : a.action.includes("approval") ? "warning" : a.action.includes("escalated") ? "critical" : "neutral",
    title: `${a.action.replace(".", " ")} · ${a.target}`,
    detail: a.detail,
    href: a.incident_id ? incidentHref(a.incident_id) : undefined,
  }));
  const liveIds = live.length ? live[live.length - 1].at : Infinity;
  const items = [...live, ...history.filter((h) => h.at < liveIds)].slice(0, 40);

  if (!items.length) return <EmptyState icon={Radio} title="Waiting for events" description="Live agent activity appears here as it happens." />;

  return (
    <ol className={cn("relative space-y-0", className)}>
      {items.map((it, idx) => {
        const isLive = idx < live.length;
        const body = (
          <div className="group flex gap-3 rounded-md px-2 py-2 transition-colors hover:bg-muted/50">
            <div className="flex flex-col items-center pt-1">
              <span className={cn("size-2 shrink-0 rounded-full", toneColor[it.tone], !isLive && "opacity-60")} />
            </div>
            <div className="min-w-0 flex-1">
              <div className={cn("text-[13px] leading-snug", isLive ? "text-foreground" : "text-foreground/80")}>{it.title}</div>
              {it.detail && <div className="mt-0.5 line-clamp-1 text-xs text-muted-foreground">{it.detail}</div>}
            </div>
            <span className="shrink-0 pt-0.5 text-[11px] text-muted-foreground tabular" suppressHydrationWarning>
              {now ? relativeTime(new Date(it.at).toISOString(), now) : ""}
            </span>
          </div>
        );
        return (
          <li key={it.id} className={cn(isLive && idx === 0 && "animate-in fade-in-0 slide-in-from-top-1")}>
            {it.href ? <Link href={it.href}>{body}</Link> : body}
          </li>
        );
      })}
    </ol>
  );
}
