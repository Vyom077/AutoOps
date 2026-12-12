"use client";
import { useState } from "react";
import { Check, ListChecks, X, Wrench, User, Bot, CheckCircle2, XCircle } from "lucide-react";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Textarea } from "@/components/ui/textarea";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { ActionStatusBadge, RiskBadge } from "@/components/status";
import { RelativeTime } from "@/components/time";
import { useDecideAction } from "@/lib/mutations";
import { useSettings } from "@/lib/queries";
import { cn } from "@/lib/utils";
import type { IncidentDetail, RemediationAction } from "@/lib/types";

function RejectButton({ action, big }: { action: RemediationAction; big?: boolean }) {
  const decide = useDecideAction();
  const [note, setNote] = useState("");
  const [open, setOpen] = useState(false);
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button variant="outline" size={big ? "lg" : "sm"} disabled={decide.isPending}>
          <X /> Reject
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80">
        <div className="space-y-2">
          <div className="text-sm font-medium">Reject this action?</div>
          <Textarea placeholder="Optional note for the audit log…" value={note} onChange={(e) => setNote(e.target.value)} className="min-h-16 text-[13px]" />
          <div className="flex justify-end gap-2">
            <Button variant="ghost" size="sm" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button
              variant="destructive"
              size="sm"
              onClick={() => {
                decide.mutate({ action, decision: "reject", note: note || undefined });
                setOpen(false);
              }}
            >
              Reject action
            </Button>
          </div>
        </div>
      </PopoverContent>
    </Popover>
  );
}

type ProposedFile = { path: string; content: string };

function isFileList(v: unknown): v is ProposedFile[] {
  return Array.isArray(v) && v.length > 0 && v.every((f) => f && typeof f.path === "string" && typeof f.content === "string");
}

function short(v: unknown, max = 80): string {
  const text = typeof v === "string" ? v : JSON.stringify(v);
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

/** Action parameters as compact chips. File contents (code-fix PRs) are never dumped inline: the
 *  card shows each file's path and size, and the proposed code scrolls inside its own box. */
function ParamsView({ params }: { params: [string, unknown][] }) {
  const files = params.find(([k, v]) => k === "files" && isFileList(v))?.[1] as ProposedFile[] | undefined;
  const chips = params.filter(([k]) => !(k === "files" && files));
  return (
    <div className="min-w-0 space-y-1.5 border-t px-2.5 py-1.5">
      <div className="flex flex-wrap gap-1.5">
        {chips.map(([k, v]) => (
          <code key={k} title={typeof v === "string" ? v : JSON.stringify(v)} className="max-w-full rounded bg-background/60 px-1.5 py-0.5 font-mono text-[11px] break-all text-muted-foreground">
            {k}=<span className="text-foreground">{short(v)}</span>
          </code>
        ))}
        {files?.map((f) => (
          <code key={f.path} className="max-w-full rounded bg-background/60 px-1.5 py-0.5 font-mono text-[11px] break-all text-muted-foreground">
            file=<span className="text-foreground">{f.path}</span> · {f.content.split("\n").length} lines
          </code>
        ))}
      </div>
      {files?.map((f) => (
        <details key={f.path} className="group rounded-md border bg-background/40">
          <summary className="cursor-pointer px-2 py-1 text-[11.5px] text-muted-foreground select-none hover:text-foreground">
            Proposed new content of <span className="font-mono text-foreground">{f.path}</span> (the PR shows the diff)
          </summary>
          <pre className="max-h-72 overflow-auto border-t p-2 font-mono text-[11px] leading-relaxed whitespace-pre scrollbar-thin">{f.content}</pre>
        </details>
      ))}
    </div>
  );
}

export function ActionCard({ action, big }: { action: RemediationAction; big?: boolean }) {
  const decide = useDecideAction();
  const awaiting = action.status === "awaiting_approval";
  const observe = useSettings().data?.mode === "observe";
  const params = Object.entries(action.params ?? {});
  return (
    <div className={cn("min-w-0 rounded-lg border bg-card", awaiting && "border-warning/50 shadow-[0_0_0_3px] shadow-warning/10")}>
      <div className="flex flex-wrap items-center gap-2 px-3 pt-3">
        <Wrench className="size-4 text-muted-foreground" />
        <code className="font-mono text-[13px] font-medium">
          {action.action} <span className="text-muted-foreground">→</span> {action.target}
        </code>
        <div className="ml-auto flex flex-wrap items-center gap-1.5">
          <RiskBadge risk={action.risk} />
          <Badge variant={action.approval === "human" ? "warning" : "info"}>
            {action.approval === "human" ? <User /> : <Bot />}
            {action.approval === "human" ? "Human approval" : "Auto"}
          </Badge>
          <ActionStatusBadge status={action.status} />
        </div>
      </div>
      <div className="space-y-2.5 p-3">
        <p className="text-[13px] text-foreground/85">{action.reason}</p>
        <div className="rounded-md border bg-muted/40">
          <div className="border-b px-2.5 py-1 text-[10.5px] font-semibold tracking-wide text-muted-foreground uppercase">Dry run</div>
          <p className="px-2.5 py-2 text-[12.5px] leading-relaxed">{action.dry_run}</p>
          {params.length > 0 && <ParamsView params={params} />}
        </div>
        {action.result && (
          <div className={cn("flex items-start gap-2 rounded-md px-2.5 py-2 text-[12.5px]", action.status === "failed" ? "bg-critical/10 text-critical" : "bg-success/10")}>
            {action.status === "failed" ? <XCircle className="mt-0.5 size-3.5 shrink-0" /> : <CheckCircle2 className="mt-0.5 size-3.5 shrink-0 text-success" />}
            <span>{action.result}</span>
          </div>
        )}
        {action.decided_by && (
          <div className="text-[11px] text-muted-foreground">
            {action.status === "rejected" ? "Rejected" : "Approved"} by <span className="text-foreground/80">{action.decided_by}</span> · <RelativeTime iso={action.decided_at} />
          </div>
        )}
        {awaiting && (
          <div className="flex items-center justify-end gap-2 pt-1">
            <RejectButton action={action} big={big} />
            <Button variant="success" size={big ? "lg" : "sm"} disabled={decide.isPending || observe} title={observe ? "Observe mode: AutoOps never acts. Switch to Approval mode to run this." : undefined} onClick={() => decide.mutate({ action, decision: "approve" })} className={big ? "min-w-36" : ""}>
              <Check /> Approve &amp; run
            </Button>
          </div>
        )}
      </div>
    </div>
  );
}

export function RemediationPlan({ incident }: { incident: IncidentDetail }) {
  const awaiting = incident.actions.filter((a) => a.status === "awaiting_approval").length;
  return (
    <Card className={cn(awaiting && "border-warning/40")}>
      <div className="flex items-center gap-2 border-b px-4 py-2.5">
        <ListChecks className="size-4 text-muted-foreground" />
        <h3 className="text-sm font-semibold">Remediation plan</h3>
        {awaiting > 0 && <Badge variant="warning" className="ml-auto">{awaiting} awaiting approval</Badge>}
      </div>
      <div className="space-y-3 p-4">
        {incident.actions.length ? (
          incident.actions.map((a) => <ActionCard key={a.id} action={a} big />)
        ) : (
          <p className="text-sm text-muted-foreground">
            {["open", "investigating"].includes(incident.status) ? "The planner proposes actions once the root cause is known." : "No remediation actions were proposed."}
          </p>
        )}
      </div>
    </Card>
  );
}
