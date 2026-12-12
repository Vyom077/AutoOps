"use client";
import { useState } from "react";
import { ChevronRight, ScrollText, Activity, Zap, GitCommitHorizontal, BookOpen, HeartPulse } from "lucide-react";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Sparkline } from "@/components/charts/sparkline";
import type { Evidence } from "@/lib/types";
import { cn } from "@/lib/utils";

const ICON = { log: ScrollText, metric: Activity, event: Zap, change: GitCommitHorizontal, postmortem: BookOpen, health: HeartPulse };

export function LogBlock({ content, className }: { content: string; className?: string }) {
  return (
    <pre className={cn("max-h-72 overflow-auto rounded-md border bg-black/[0.035] p-2.5 font-mono text-[11.5px] leading-[1.55] scrollbar-thin dark:bg-black/40", className)}>
      {content.split("\n").map((line, i) => {
        const lvl = /\b(ERROR|FATAL|CRITICAL|Traceback|Exception|Killed)\b/.test(line)
          ? "text-critical"
          : /\bWARN(ING)?\b/.test(line)
            ? "text-warning"
            : /\bDEBUG\b/.test(line)
              ? "text-muted-foreground/70"
              : "text-foreground/85";
        const m = line.match(/^(\d{4}-\d{2}-\d{2}T[\d:.]+Z)\s(.*)$/);
        return (
          <div key={i} className={cn("whitespace-pre-wrap break-all", lvl)}>
            {m ? (
              <>
                <span className="text-muted-foreground/60 select-none">{m[1].slice(11, 23)} </span>
                {m[2]}
              </>
            ) : (
              line
            )}
          </div>
        );
      })}
    </pre>
  );
}

export function EvidenceItem({ e, defaultOpen }: { e: Evidence; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(!!defaultOpen);
  const Icon = ICON[e.kind] ?? Zap;
  const last = e.data?.length ? e.data[e.data.length - 1].v : null;
  return (
    <Collapsible open={open} onOpenChange={setOpen} className="rounded-md border bg-background/40">
      <CollapsibleTrigger className="flex w-full items-center gap-2 px-2.5 py-1.5 text-left text-xs hover:bg-muted/40">
        <ChevronRight className={cn("size-3.5 shrink-0 text-muted-foreground transition-transform", open && "rotate-90")} />
        <Icon className="size-3.5 shrink-0 text-muted-foreground" />
        <span className="truncate font-medium">{e.title}</span>
        {e.kind === "metric" && e.data && !open && (
          <div className="ml-auto w-24 shrink-0">
            <Sparkline data={e.data} height={18} />
          </div>
        )}
        {e.source && (open || e.kind !== "metric") && <span className="ml-auto max-w-[45%] truncate font-mono text-[10.5px] text-muted-foreground">{e.source}</span>}
      </CollapsibleTrigger>
      <CollapsibleContent className="px-2.5 pb-2.5">
        {e.kind === "metric" && e.data ? (
          <div className="space-y-1.5">
            <div className="flex items-baseline justify-between text-xs">
              <span className="text-muted-foreground">{e.content}</span>
              {last !== null && <span className="font-mono font-medium tabular">{last}</span>}
            </div>
            <div className="rounded-md border bg-background/50 pt-1">
              <Sparkline data={e.data} height={64} />
            </div>
          </div>
        ) : e.kind === "log" ? (
          <LogBlock content={e.content} />
        ) : (
          <pre className="overflow-x-auto rounded-md border bg-muted/40 p-2.5 font-mono text-[11.5px] leading-relaxed whitespace-pre-wrap scrollbar-thin">{e.content}</pre>
        )}
      </CollapsibleContent>
    </Collapsible>
  );
}
