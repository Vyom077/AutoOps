"use client";
import { Area, AreaChart, ResponsiveContainer, Tooltip, YAxis } from "recharts";
import { useId } from "react";

export function Sparkline({
  data,
  color = "var(--chart-1)",
  height = 36,
  format = (v: number) => String(v),
}: {
  data: { t: string; v: number }[];
  color?: string;
  height?: number;
  format?: (v: number) => string;
}) {
  const id = useId().replace(/:/g, "");
  if (!data.length) return null;
  return (
    <div style={{ height }} className="w-full">
      <ResponsiveContainer width="100%" height="100%">
        <AreaChart data={data} margin={{ top: 2, right: 0, bottom: 0, left: 0 }}>
          <defs>
            <linearGradient id={`sg-${id}`} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={color} stopOpacity={0.28} />
              <stop offset="100%" stopColor={color} stopOpacity={0} />
            </linearGradient>
          </defs>
          <YAxis hide domain={["dataMin", "dataMax"]} />
          <Tooltip
            cursor={{ stroke: "var(--muted-foreground)", strokeWidth: 1, strokeDasharray: "3 3" }}
            content={({ active, payload }) =>
              active && payload?.length ? (
                <div className="rounded border bg-popover px-1.5 py-0.5 font-mono text-[11px] shadow">
                  {format(Number(payload[0].value))}
                  <span className="ml-1.5 text-muted-foreground">{new Date(String(payload[0].payload.t)).toLocaleTimeString()}</span>
                </div>
              ) : null
            }
          />
          <Area type="monotone" dataKey="v" stroke={color} strokeWidth={1.75} fill={`url(#sg-${id})`} isAnimationActive={false} dot={false} />
        </AreaChart>
      </ResponsiveContainer>
    </div>
  );
}
