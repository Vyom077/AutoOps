"use client";
import { Bar, BarChart, CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { Stats } from "@/lib/types";
import { formatDuration } from "@/lib/format";

const axis = { fontSize: 11, fill: "var(--muted-foreground)" };

function label(date: string, hourly: boolean) {
  const d = new Date(date);
  return hourly ? d.toLocaleTimeString(undefined, { hour: "2-digit" }) : d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function ChartTooltip({ active, payload, label: l, fmt }: { active?: boolean; payload?: { name?: string; value?: number; color?: string }[]; label?: string; fmt?: (v: number) => string }) {
  if (!active || !payload?.length) return null;
  return (
    <div className="min-w-32 rounded-md border bg-popover px-2.5 py-2 text-xs shadow-lg">
      <div className="mb-1 font-medium">{l}</div>
      {payload.map((p) => (
        <div key={p.name} className="flex items-center gap-2 text-muted-foreground">
          <span className="size-2 rounded-sm" style={{ background: p.color }} />
          <span className="flex-1">{p.name}</span>
          <span className="font-mono text-foreground tabular">{p.value === null || p.value === undefined ? "—" : fmt ? fmt(p.value) : p.value}</span>
        </div>
      ))}
    </div>
  );
}

export function IncidentsChart({ stats, hourly }: { stats: Stats; hourly: boolean }) {
  const data = stats.timeseries.map((p) => ({ ...p, label: label(p.date, hourly) }));
  return (
    <div className="h-[220px] w-full">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ top: 8, right: 4, bottom: 0, left: -24 }} barGap={2} barCategoryGap="22%">
          <CartesianGrid vertical={false} stroke="var(--chart-grid)" />
          <XAxis dataKey="label" tickLine={false} axisLine={false} tick={axis} interval="preserveStartEnd" minTickGap={16} />
          <YAxis allowDecimals={false} tickLine={false} axisLine={false} tick={axis} />
          <Tooltip cursor={{ fill: "var(--muted)", opacity: 0.5 }} content={<ChartTooltip />} />
          <Bar dataKey="incidents" name="Incidents" fill="var(--chart-1)" radius={[4, 4, 0, 0]} maxBarSize={18} />
          <Bar dataKey="resolved" name="Resolved" fill="var(--chart-2)" radius={[4, 4, 0, 0]} maxBarSize={18} />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

export function MttrChart({ stats, hourly }: { stats: Stats; hourly: boolean }) {
  const data = stats.timeseries.map((p) => ({ label: label(p.date, hourly), mttr: p.mttr_seconds_avg === null ? null : Math.round(p.mttr_seconds_avg) }));
  return (
    <div className="h-[220px] w-full">
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: -12 }}>
          <CartesianGrid vertical={false} stroke="var(--chart-grid)" />
          <XAxis dataKey="label" tickLine={false} axisLine={false} tick={axis} interval="preserveStartEnd" minTickGap={16} />
          <YAxis tickLine={false} axisLine={false} tick={axis} tickFormatter={(v: number) => formatDuration(v, { compact: true })} width={52} />
          <Tooltip
            cursor={{ stroke: "var(--muted-foreground)", strokeDasharray: "3 3" }}
            content={<ChartTooltip fmt={(v) => formatDuration(v)} />}
          />
          <Line
            type="monotone"
            dataKey="mttr"
            name="Avg MTTR"
            stroke="var(--chart-1)"
            strokeWidth={2}
            connectNulls
            dot={{ r: 3, strokeWidth: 2, fill: "var(--card)" }}
            activeDot={{ r: 5, strokeWidth: 2, stroke: "var(--card)" }}
          />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
