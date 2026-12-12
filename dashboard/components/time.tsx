"use client";
import { useNow } from "@/lib/use-now";
import { formatClock, formatDateTime, formatDuration, relativeTime } from "@/lib/format";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

export function RelativeTime({ iso, className }: { iso: string | null | undefined; className?: string }) {
  const now = useNow();
  if (!iso) return <span className={className}>—</span>;
  return (
    <Tip content={formatDateTime(iso)}>
      <time dateTime={iso} className={cn("tabular whitespace-nowrap", className)} suppressHydrationWarning>
        {now ? relativeTime(iso, now) : ""}
      </time>
    </Tip>
  );
}

/** Live MTTR clock: counts up while the incident is open, freezes once resolved. */
export function MttrTimer({
  startedAt,
  resolvedAt,
  mttrSeconds,
  className,
}: {
  startedAt: string;
  resolvedAt: string | null;
  mttrSeconds: number | null;
  className?: string;
}) {
  const now = useNow();
  const done = !!resolvedAt;
  const secs = done ? (mttrSeconds ?? (Date.parse(resolvedAt!) - Date.parse(startedAt)) / 1000) : now ? (now - Date.parse(startedAt)) / 1000 : 0;
  return (
    <span className={cn("tabular font-mono", className)} suppressHydrationWarning>
      {done ? formatDuration(secs) : formatClock(secs)}
    </span>
  );
}

export function Duration({ from, to, className }: { from: string | null; to: string | null; className?: string }) {
  const now = useNow();
  if (!from) return null;
  const end = to ? Date.parse(to) : now;
  if (!end) return null;
  const s = (end - Date.parse(from)) / 1000;
  return <span className={cn("tabular font-mono", className)}>{s < 10 ? `${s.toFixed(1)}s` : formatDuration(s)}</span>;
}
