"use client";
import Link from "next/link";
import { useState } from "react";
import { ChevronLeft, RefreshCw, CheckCircle2, ArrowUpCircle, Timer, MoreHorizontal, Copy } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Textarea } from "@/components/ui/textarea";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { IncidentStatusBadge, SeverityBadge, SourceBadge, TestBadge, isTestIncident } from "@/components/status";
import { MttrTimer, RelativeTime } from "@/components/time";
import { useIncidentCommand } from "@/lib/mutations";
import { shortId } from "@/lib/format";
import type { IncidentDetail } from "@/lib/types";
import { cn } from "@/lib/utils";

export function IncidentHeader({ incident }: { incident: IncidentDetail }) {
  const cmd = useIncidentCommand();
  const [dialog, setDialog] = useState<null | "resolve" | "escalate">(null);
  const [note, setNote] = useState("");
  const closed = incident.status === "resolved" || incident.status === "escalated";
  const resolved = incident.status === "resolved";

  return (
    <div className="space-y-3">
      <Link href="/incidents" className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground">
        <ChevronLeft className="size-3.5" /> Incidents
      </Link>
      <div className="flex flex-col gap-4 lg:flex-row lg:items-start">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <SeverityBadge severity={incident.severity} />
            <IncidentStatusBadge status={incident.status} />
            <Badge variant="outline" className="font-mono">
              {incident.alert_name}
            </Badge>
            <SourceBadge source={incident.source} />
            {isTestIncident(incident) && <TestBadge />}
            {incident.alert_count > 1 && <Badge variant="muted">{incident.alert_count} alerts grouped</Badge>}
          </div>
          <h1 className="mt-2 text-xl leading-tight font-semibold tracking-tight lg:text-2xl">{incident.title}</h1>
          <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
            <span className="font-mono text-foreground/80">
              {incident.project ?? "—"}/{incident.service ?? "—"}
            </span>
            <span>·</span>
            <span>
              started <RelativeTime iso={incident.started_at} />
            </span>
            <span>·</span>
            <button
              className="inline-flex items-center gap-1 font-mono hover:text-foreground"
              onClick={() => {
                navigator.clipboard?.writeText(incident.id);
                toast("Incident ID copied");
              }}
            >
              #{shortId(incident.id)} <Copy className="size-3" />
            </button>
          </div>
          {incident.summary && <p className="mt-2 max-w-3xl text-sm text-muted-foreground">{incident.summary}</p>}
        </div>

        <div className="flex shrink-0 flex-col gap-3 sm:flex-row lg:flex-col lg:items-end">
          <Card className={cn("flex items-center gap-3 px-4 py-2.5", resolved ? "border-success/40" : !closed && "border-primary/30")}>
            <Timer className={cn("size-5", resolved ? "text-success" : "text-primary")} />
            <div>
              <div className="text-[10.5px] font-medium tracking-wide text-muted-foreground uppercase">{resolved ? "Resolved in" : closed ? "Open for" : "Time to resolve"}</div>
              <MttrTimer startedAt={incident.started_at} resolvedAt={incident.resolved_at} mttrSeconds={incident.mttr_seconds} className={cn("text-2xl font-semibold", resolved && "text-success")} />
            </div>
            {resolved && incident.resolved_by && (
              <Badge variant={incident.resolved_by === "autoops" ? "default" : "muted"} className="ml-2">
                by {incident.resolved_by}
              </Badge>
            )}
          </Card>
          <div className="flex items-center gap-2">
            <Button variant="outline" size="sm" onClick={() => cmd.mutate({ id: incident.id, cmd: "investigate" })} disabled={cmd.isPending}>
              <RefreshCw className={cn(cmd.isPending && cmd.variables?.cmd === "investigate" && "animate-spin")} /> Re-investigate
            </Button>
            <Button variant="outline" size="sm" onClick={() => setDialog("escalate")} disabled={closed}>
              <ArrowUpCircle /> Escalate
            </Button>
            <Button size="sm" onClick={() => setDialog("resolve")} disabled={resolved}>
              <CheckCircle2 /> Resolve
            </Button>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="ghost" size="icon-sm" aria-label="More">
                  <MoreHorizontal />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem asChild>
                  <Link href={`/audit?incident=${incident.id}`}>View audit trail</Link>
                </DropdownMenuItem>
                {incident.project && (
                  <DropdownMenuItem asChild>
                    <Link href={`/services?project=${incident.project}`}>Open {incident.project} services</Link>
                  </DropdownMenuItem>
                )}
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </div>
      </div>

      <Dialog open={!!dialog} onOpenChange={(o) => !o && setDialog(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{dialog === "resolve" ? "Resolve incident" : "Escalate incident"}</DialogTitle>
            <DialogDescription>
              {dialog === "resolve"
                ? "Mark this incident as resolved by a human. Running agents are stopped."
                : "Hand this incident to a human on-call engineer. AutoOps stops acting on it."}
            </DialogDescription>
          </DialogHeader>
          <Textarea placeholder="Optional note (goes to the audit log)…" value={note} onChange={(e) => setNote(e.target.value)} />
          <DialogFooter>
            <Button variant="outline" onClick={() => setDialog(null)}>
              Cancel
            </Button>
            <Button
              variant={dialog === "escalate" ? "destructive" : "default"}
              onClick={() => {
                cmd.mutate({ id: incident.id, cmd: dialog!, note: note || undefined });
                setDialog(null);
                setNote("");
              }}
            >
              {dialog === "resolve" ? "Resolve" : "Escalate"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
