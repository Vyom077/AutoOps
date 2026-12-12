import { cn } from "@/lib/utils";

/** Minimal meter bar. `tone` picks a status colour. */
function Meter({
  value,
  className,
  tone = "primary",
}: {
  value: number; // 0..1
  className?: string;
  tone?: "primary" | "success" | "warning" | "critical" | "info";
}) {
  const pct = Math.max(0, Math.min(1, value)) * 100;
  const color = {
    primary: "bg-primary",
    success: "bg-success",
    warning: "bg-warning",
    critical: "bg-critical",
    info: "bg-info",
  }[tone];
  return (
    <div className={cn("h-1.5 w-full overflow-hidden rounded-full bg-muted", className)}>
      <div className={cn("h-full rounded-full transition-[width] duration-500", color)} style={{ width: `${pct}%` }} />
    </div>
  );
}

export { Meter };
