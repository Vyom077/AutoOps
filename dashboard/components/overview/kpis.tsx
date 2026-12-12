"use client";
import { Siren, Timer, Bot, Zap, Hourglass } from "lucide-react";
import { Card } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { Sparkline } from "@/components/charts/sparkline";
import { formatDuration, formatPercent } from "@/lib/format";
import type { Stats } from "@/lib/types";
import { cn } from "@/lib/utils";

function Tile({
  label,
  value,
  sub,
  icon: Icon,
  spark,
  accent,
  sparkFmt,
}: {
  label: string;
  value: React.ReactNode;
  sub?: React.ReactNode;
  icon: typeof Siren;
  spark?: { t: string; v: number }[];
  accent?: string;
  sparkFmt?: (v: number) => string;
}) {
  return (
    <Card className="relative overflow-hidden p-4">
      <div className="flex items-center justify-between">
        <span className="text-xs font-medium text-muted-foreground">{label}</span>
        <Icon className={cn("size-4 text-muted-foreground/70", accent)} />
      </div>
      <div className="mt-2 text-[26px] leading-none font-semibold tracking-tight tabular">{value}</div>
      <div className="mt-1.5 min-h-4 text-xs text-muted-foreground">{sub}</div>
      {spark && spark.length > 1 && (
        <div className="-mx-4 -mb-4 mt-2">
          <Sparkline data={spark} height={34} format={sparkFmt} />
        </div>
      )}
    </Card>
  );
}

export function KpiTiles({ stats, loading }: { stats?: Stats; loading: boolean }) {
  if (loading || !stats)
    return (
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5">
        {Array.from({ length: 5 }).map((_, i) => (
          <Card key={i} className="p-4">
            <Skeleton className="h-3 w-24" />
            <Skeleton className="mt-3 h-7 w-16" />
            <Skeleton className="mt-2 h-3 w-28" />
            <Skeleton className="mt-4 h-8 w-full" />
          </Card>
        ))}
      </div>
    );
  const ts = stats.timeseries;
  const spark = (f: (p: Stats["timeseries"][number]) => number | null) =>
    ts.filter((p) => f(p) !== null).map((p) => ({ t: p.date, v: f(p) as number }));
  return (
    <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5">
      <Tile
        label="Open incidents"
        icon={Siren}
        value={<span className={stats.open_incidents ? "text-critical" : ""}>{stats.open_incidents}</span>}
        sub={`${stats.by_severity.critical} critical · ${stats.by_severity.warning} warning in period`}
        spark={spark((p) => p.incidents)}
      />
      <Tile
        label="MTTR (avg)"
        icon={Timer}
        value={formatDuration(stats.mttr_seconds_avg)}
        sub={<>p50 {formatDuration(stats.mttr_seconds_p50)} · manual ≈ 25m</>}
        spark={spark((p) => p.mttr_seconds_avg)}
        sparkFmt={(v) => formatDuration(v)}
      />
      <Tile
        label="Autonomy rate"
        icon={Bot}
        accent="text-primary"
        value={formatPercent(stats.autonomy_rate)}
        sub={`${stats.resolved_incidents} resolved in period`}
      />
      <Tile
        label="Actions executed"
        icon={Zap}
        value={stats.actions_executed}
        sub={stats.actions_failed ? <span className="text-critical">{stats.actions_failed} failed</span> : "0 failed"}
      />
      <Tile
        label="Engineer time saved"
        icon={Hourglass}
        accent="text-success"
        value={
          <>
            {stats.estimated_minutes_saved >= 120 ? (stats.estimated_minutes_saved / 60).toFixed(1) : stats.estimated_minutes_saved}
            <span className="ml-1 text-sm font-medium text-muted-foreground">{stats.estimated_minutes_saved >= 120 ? "h" : "min"}</span>
          </>
        }
        sub="vs 25-min manual baseline"
      />
    </div>
  );
}
