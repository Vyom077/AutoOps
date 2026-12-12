import { cn } from "@/lib/utils";

export function Logo({ className, compact }: { className?: string; compact?: boolean }) {
  return (
    <div className={cn("flex items-center gap-2", className)}>
      <div className="relative flex size-7 items-center justify-center rounded-lg bg-gradient-to-br from-primary to-[oklch(0.6_0.2_300)] shadow-[0_0_20px_-4px] shadow-primary/60">
        <svg viewBox="0 0 24 24" className="size-4 text-white" fill="none" stroke="currentColor" strokeWidth={2.4} strokeLinecap="round" strokeLinejoin="round" aria-hidden>
          <path d="M3 12h4l3-8 4 16 3-8h4" />
        </svg>
      </div>
      {!compact && (
        <div className="leading-none">
          <div className="text-[15px] font-semibold tracking-tight">AutoOps</div>
          <div className="mt-0.5 text-[10px] font-medium tracking-wide text-muted-foreground uppercase">AI on-call</div>
        </div>
      )}
    </div>
  );
}
