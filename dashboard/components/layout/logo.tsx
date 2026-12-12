import { cn } from "@/lib/utils";

/** The mark: an open ring (detect, fix, verify) closed by one solid block, your container. */
export function Logo({ className, compact }: { className?: string; compact?: boolean }) {
  return (
    <div className={cn("flex items-center gap-2.5", className)}>
      <svg viewBox="0 0 32 32" className="size-6 shrink-0" role="img" aria-label="AutoOps">
        <path d="M27 16a11 11 0 1 1-11-11" fill="none" stroke="currentColor" strokeWidth={4.5} />
        <rect x="20" y="3" width="9" height="9" rx="1.5" className="fill-primary" />
      </svg>
      {!compact && <span className="text-[17px] leading-none font-semibold tracking-tight">AutoOps</span>}
    </div>
  );
}
