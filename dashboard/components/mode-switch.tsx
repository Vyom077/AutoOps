"use client";
import { Bot, Eye, Hand } from "lucide-react";
import { useSettings } from "@/lib/queries";
import { useSetMode } from "@/lib/mutations";
import { cn } from "@/lib/utils";
import { Tip } from "@/components/ui/tooltip";
import type { Mode } from "@/lib/types";

const OPTIONS: { mode: Mode; label: string; icon: typeof Bot; tip: string }[] = [
  { mode: "observe", label: "Observe", icon: Eye, tip: "Watches and proposes, never acts. Nothing is executed and no approvals are asked" },
  { mode: "approval", label: "Approval", icon: Hand, tip: "Every fix waits for a human click" },
  { mode: "autonomous", label: "Autonomous", icon: Bot, tip: "Low-risk fixes allowed by policy run automatically; high-risk still ask" },
];

/** Segmented Observe / Approval / Autonomous switch. `size="lg"` is the prominent Settings variant. */
export function ModeSwitch({ size = "sm", className }: { size?: "sm" | "lg"; className?: string }) {
  const { data } = useSettings();
  const setMode = useSetMode();
  const current = data?.mode;
  const killed = data && !data.auto_remediation_enabled;
  return (
    <div
      role="radiogroup"
      aria-label="Operating mode"
      className={cn(
        "relative inline-flex items-center rounded-lg border bg-muted/50 p-0.5",
        size === "lg" ? "h-11" : "h-8",
        !data && "opacity-60",
        className,
      )}
    >
      {OPTIONS.map((o) => {
        const active = current === o.mode;
        const auto = o.mode === "autonomous";
        return (
          <Tip key={o.mode} content={auto && killed ? "Auto-remediation kill switch is ON — nothing runs automatically" : o.tip}>
            <button
              role="radio"
              aria-label={o.label}
              aria-checked={active}
              disabled={!data || setMode.isPending}
              onClick={() => !active && setMode.mutate(o.mode)}
              className={cn(
                "relative flex h-full items-center gap-1.5 rounded-md font-medium transition-all",
                size === "lg" ? "px-4 text-sm" : "px-2.5 text-xs",
                active
                  ? auto
                    ? "bg-primary text-primary-foreground shadow-sm shadow-primary/30"
                    : "bg-background text-foreground shadow-sm dark:bg-input/60"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              <o.icon className={size === "lg" ? "size-4" : "size-3.5"} />
              <span className={size === "sm" ? "hidden lg:inline" : undefined}>{o.label}</span>
              {auto && active && killed && <span className="ml-0.5 size-1.5 rounded-full bg-warning" />}
            </button>
          </Tip>
        );
      })}
    </div>
  );
}
