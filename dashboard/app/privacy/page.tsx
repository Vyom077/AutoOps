"use client";
import { ArrowUpRight, GitMerge, GitPullRequest, Globe, MessageSquare, Radio, Sparkles } from "lucide-react";
import { PageHeader } from "@/components/page-header";
import { Card } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { EmptyState, ErrorState } from "@/components/empty-state";
import { EgressBanner } from "@/components/privacy/egress-banner";
import { RedactionTester } from "@/components/privacy/redaction-tester";
import { RelativeTime } from "@/components/time";
import { useEgress } from "@/lib/queries";
import { formatBytes } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { EgressDestination } from "@/lib/types";

const DEST_ICON = { llm: Sparkles, anthropic: Sparkles, gemini: Sparkles, github: GitPullRequest, gitlab: GitMerge, slack: MessageSquare } as const;

function Tile({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <Card className="p-4">
      <div className="text-[11px] font-medium tracking-wide text-muted-foreground uppercase">{label}</div>
      <div className="mt-1 text-2xl font-semibold tabular">{value}</div>
      {hint && <div className="mt-0.5 text-xs text-muted-foreground">{hint}</div>}
    </Card>
  );
}

function DestinationRow({ d }: { d: EgressDestination }) {
  const Icon = DEST_ICON[d.id] ?? Globe;
  return (
    <TableRow className={cn(!d.enabled && "opacity-70")}>
      <TableCell className="align-top">
        <div className="flex items-center gap-2">
          <Icon className="size-4 text-muted-foreground" />
          <span className="font-medium">{d.name}</span>
        </div>
      </TableCell>
      <TableCell className="align-top font-mono text-xs text-muted-foreground">{d.host ?? "—"}</TableCell>
      <TableCell className="max-w-[260px] align-top text-[13px] whitespace-normal text-muted-foreground">{d.purpose}</TableCell>
      <TableCell className="align-top whitespace-normal">
        <div className="flex flex-wrap gap-1">
          {d.data.map((x) => (
            <span key={x} className="rounded border bg-muted/40 px-1.5 py-px text-[11px]">
              {x}
            </span>
          ))}
        </div>
      </TableCell>
      <TableCell className="align-top">
        {d.enabled ? (
          <Badge variant="warning">
            <ArrowUpRight /> Sends data
          </Badge>
        ) : (
          <Badge variant="success">Off · nothing sent</Badge>
        )}
      </TableCell>
    </TableRow>
  );
}

export default function PrivacyPage() {
  const { data, isLoading, error } = useEgress();
  return (
    <div className="space-y-4">
      <PageHeader title="Data & privacy" description="Exactly what can leave your network, where it goes, and proof of what did. AutoOps sends no telemetry to its authors." />
      {error ? (
        <ErrorState error={error} />
      ) : isLoading || !data ? (
        <div className="space-y-4">
          <Skeleton className="h-20 rounded-xl" />
          <Skeleton className="h-32 rounded-xl" />
          <Skeleton className="h-48 rounded-xl" />
        </div>
      ) : (
        <>
          <EgressBanner egress={data} />

          <div className="grid gap-3 sm:grid-cols-3">
            <Tile label="Outbound calls, 24 h" value={String(data.totals_24h.calls)} hint={data.totals_24h.calls === 0 ? "None. Nothing has left." : undefined} />
            <Tile label="Data sent, 24 h" value={formatBytes(data.totals_24h.bytes)} hint="Size only; content is never logged" />
            <Tile label="Items redacted, 24 h" value={String(data.totals_24h.redactions)} hint={data.redact ? "Redaction is on" : "Redaction is OFF"} />
          </div>

          <Card className="overflow-hidden">
            <div className="border-b px-4 py-3">
              <h2 className="text-sm font-semibold">Destinations</h2>
              <p className="mt-0.5 text-xs text-muted-foreground">These are the only places AutoOps can send data. Everything else stays on your server.</p>
            </div>
            <div className="overflow-x-auto scrollbar-thin">
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>Destination</TableHead>
                    <TableHead>Host</TableHead>
                    <TableHead>Why</TableHead>
                    <TableHead>What is sent</TableHead>
                    <TableHead>Status</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {data.destinations.map((d) => (
                    <DestinationRow key={d.id} d={d} />
                  ))}
                </TableBody>
              </Table>
            </div>
          </Card>

          <Card className="overflow-hidden">
            <div className="flex items-center gap-2 border-b px-4 py-3">
              <Radio className="size-4 text-muted-foreground" />
              <div>
                <h2 className="text-sm font-semibold">Recent outbound calls</h2>
                <p className="mt-0.5 text-xs text-muted-foreground">Metadata only: when, where, how big and how many items were redacted. Never the content.</p>
              </div>
            </div>
            {data.last_calls.length === 0 ? (
              <EmptyState icon={Globe} title="No outbound calls yet" description="When AutoOps contacts a destination above, the call is listed here." />
            ) : (
              <div className="max-h-80 overflow-auto scrollbar-thin">
                <Table>
                  <TableHeader>
                    <TableRow className="hover:bg-transparent">
                      <TableHead>Time</TableHead>
                      <TableHead>Destination</TableHead>
                      <TableHead className="text-right">Size</TableHead>
                      <TableHead className="text-right">Redactions</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {data.last_calls.map((c, i) => {
                      const Icon = DEST_ICON[c.destination] ?? Globe;
                      return (
                        <TableRow key={`${c.at}-${i}`}>
                          <TableCell className="text-xs text-muted-foreground">
                            <RelativeTime iso={c.at} />
                          </TableCell>
                          <TableCell>
                            <span className="inline-flex items-center gap-1.5 text-[13px]">
                              <Icon className="size-3.5 text-muted-foreground" />
                              {data.destinations.find((d) => d.id === c.destination)?.name ?? c.destination}
                            </span>
                          </TableCell>
                          <TableCell className="text-right font-mono text-xs tabular">{formatBytes(c.bytes)}</TableCell>
                          <TableCell className="text-right font-mono text-xs tabular">{c.redactions}</TableCell>
                        </TableRow>
                      );
                    })}
                  </TableBody>
                </Table>
              </div>
            )}
          </Card>

          <RedactionTester redactOn={data.redact} />
        </>
      )}
    </div>
  );
}
