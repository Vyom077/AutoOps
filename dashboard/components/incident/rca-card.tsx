"use client";
import { Brain } from "lucide-react";
import { Card } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { CategoryBadge, AGENT_META } from "@/components/status";
import { Markdown } from "@/components/markdown";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { cn } from "@/lib/utils";
import type { IncidentDetail } from "@/lib/types";

export function ConfidenceMeter({ value }: { value: number }) {
  const pct = Math.round(value * 100);
  const tone = value >= 0.8 ? "bg-success" : value >= 0.5 ? "bg-warning" : "bg-critical";
  const label = value >= 0.8 ? "High" : value >= 0.5 ? "Medium" : "Low";
  return (
    <div>
      <div className="mb-1.5 flex items-baseline justify-between">
        <span className="text-xs text-muted-foreground">Confidence</span>
        <span className="text-sm font-semibold tabular">
          {pct}% <span className="text-xs font-normal text-muted-foreground">{label}</span>
        </span>
      </div>
      <div className="flex gap-0.5" role="meter" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
        {Array.from({ length: 20 }).map((_, i) => (
          <div key={i} className={cn("h-1.5 flex-1 rounded-[2px]", i < Math.round(value * 20) ? tone : "bg-muted")} />
        ))}
      </div>
    </div>
  );
}

export function RcaCard({ incident }: { incident: IncidentDetail }) {
  const rca = incident.rca;
  const investigating = !rca && ["open", "investigating"].includes(incident.status);
  return (
    <Card className={cn("overflow-hidden", rca && "border-primary/30")}>
      <div className="flex items-center gap-2 border-b px-4 py-2.5">
        <Brain className="size-4 text-primary" />
        <h3 className="text-sm font-semibold">Root cause analysis</h3>
        {rca && (
          <div className="ml-auto">
            <CategoryBadge category={rca.category} />
          </div>
        )}
      </div>
      <div className="space-y-4 p-4">
        {!rca ? (
          investigating ? (
            <div className="space-y-2">
              <p className="text-shimmer text-sm">Correlating logs, metrics and changes…</p>
              <div className="h-3 w-full animate-pulse rounded bg-muted" />
              <div className="h-3 w-4/5 animate-pulse rounded bg-muted" />
            </div>
          ) : (
            <p className="text-sm text-muted-foreground">No root cause was produced for this incident.</p>
          )
        ) : (
          <>
            <p className="text-[15px] leading-snug font-medium">{rca.root_cause}</p>
            <ConfidenceMeter value={rca.confidence} />
            <div>
              <div className="mb-1.5 text-xs text-muted-foreground">Affected services</div>
              <div className="flex flex-wrap gap-1.5">
                {rca.affected_services.map((s) => (
                  <Badge key={s} variant="outline" className="font-mono text-foreground">
                    {s}
                  </Badge>
                ))}
              </div>
            </div>
            {rca.explanation && (
              <Collapsible defaultOpen>
                <CollapsibleTrigger className="text-xs text-muted-foreground hover:text-foreground">Reasoning ▾</CollapsibleTrigger>
                <CollapsibleContent>
                  <Markdown className="mt-2 text-[13px]">{rca.explanation}</Markdown>
                </CollapsibleContent>
              </Collapsible>
            )}
            {rca.evidence_refs.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                Evidence:
                {rca.evidence_refs.map((ref) => {
                  const step = incident.steps.find((s) => s.id === ref);
                  if (!step) return null;
                  return (
                    <a key={ref} href={`#step-${step.agent}`} className="rounded border px-1.5 py-0.5 text-foreground/80 hover:bg-muted">
                      {AGENT_META[step.agent].label}
                    </a>
                  );
                })}
              </div>
            )}
          </>
        )}
      </div>
    </Card>
  );
}
