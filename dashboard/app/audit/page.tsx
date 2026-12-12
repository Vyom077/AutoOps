"use client";
import { Suspense, useMemo, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Bot, ScrollText, Search, User, Cog, X } from "lucide-react";
import { PageHeader } from "@/components/page-header";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { EmptyState, ErrorState } from "@/components/empty-state";
import { useAudit } from "@/lib/queries";
import { formatDateTime, shortId } from "@/lib/format";
import type { AuditEntry } from "@/lib/types";
import { incidentHref } from "@/lib/routes";

const ACTOR: Record<AuditEntry["actor"], { icon: typeof Bot; variant: "default" | "info" | "muted" }> = {
  autoops: { icon: Bot, variant: "default" },
  user: { icon: User, variant: "info" },
  system: { icon: Cog, variant: "muted" },
};

function AuditInner() {
  const params = useSearchParams();
  const [incident, setIncident] = useState(params.get("incident") ?? "");
  const [actor, setActor] = useState("all");
  const [q, setQ] = useState("");
  const { data, isLoading, error } = useAudit(incident ? { incident_id: incident } : {});
  const rows = useMemo(
    () =>
      (data ?? []).filter(
        (a) => (actor === "all" || a.actor === actor) && (!q || `${a.action} ${a.target} ${a.detail}`.toLowerCase().includes(q.toLowerCase())),
      ),
    [data, actor, q],
  );
  return (
    <div>
      <PageHeader title="Audit log" description="Every alert, decision and action — by AutoOps, by people, by the system." />
      <Card className="overflow-hidden">
        <div className="flex flex-wrap items-center gap-2 border-b p-3">
          <div className="relative min-w-52 flex-1">
            <Search className="absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
            <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search action, target, detail…" className="h-8 pl-8 text-[13px]" />
          </div>
          <Select value={actor} onValueChange={setActor}>
            <SelectTrigger size="sm" className="min-w-32">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All actors</SelectItem>
              <SelectItem value="autoops">AutoOps</SelectItem>
              <SelectItem value="user">User</SelectItem>
              <SelectItem value="system">System</SelectItem>
            </SelectContent>
          </Select>
          <Input value={incident} onChange={(e) => setIncident(e.target.value.trim())} placeholder="Incident ID" className="h-8 w-44 font-mono text-xs" />
          {(incident || actor !== "all" || q) && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                setIncident("");
                setActor("all");
                setQ("");
              }}
            >
              <X /> Clear
            </Button>
          )}
          <span className="ml-auto text-xs text-muted-foreground tabular">{rows.length} entries</span>
        </div>
        {error ? (
          <ErrorState error={error} className="m-3" />
        ) : (
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead className="w-44">Time</TableHead>
                <TableHead className="w-28">Actor</TableHead>
                <TableHead>Action</TableHead>
                <TableHead>Target</TableHead>
                <TableHead className="hidden lg:table-cell">Detail</TableHead>
                <TableHead className="w-24">Incident</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {isLoading &&
                Array.from({ length: 10 }).map((_, i) => (
                  <TableRow key={i}>
                    <TableCell colSpan={6}>
                      <Skeleton className="h-4 w-full" />
                    </TableCell>
                  </TableRow>
                ))}
              {!isLoading && !rows.length && (
                <TableRow className="hover:bg-transparent">
                  <TableCell colSpan={6}>
                    <EmptyState icon={ScrollText} title="No audit entries" description="Nothing matches these filters." />
                  </TableCell>
                </TableRow>
              )}
              {rows.map((a) => {
                const A = ACTOR[a.actor] ?? ACTOR.system;
                return (
                  <TableRow key={a.id}>
                    <TableCell className="font-mono text-xs whitespace-nowrap text-muted-foreground tabular">{formatDateTime(a.at)}</TableCell>
                    <TableCell>
                      <Badge variant={A.variant}>
                        <A.icon />
                        {a.actor}
                      </Badge>
                    </TableCell>
                    <TableCell className="font-mono text-xs">{a.action}</TableCell>
                    <TableCell className="max-w-56 truncate font-mono text-xs">{a.target}</TableCell>
                    <TableCell className="hidden max-w-md truncate text-xs text-muted-foreground lg:table-cell">{a.detail}</TableCell>
                    <TableCell className="font-mono text-xs">
                      {a.incident_id ? (
                        <Link href={incidentHref(a.incident_id)} className="text-primary hover:underline">
                          #{shortId(a.incident_id)}
                        </Link>
                      ) : (
                        <span className="text-muted-foreground">—</span>
                      )}
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        )}
      </Card>
    </div>
  );
}

export default function AuditPage() {
  return (
    <Suspense fallback={<Skeleton className="h-96 w-full" />}>
      <AuditInner />
    </Suspense>
  );
}
