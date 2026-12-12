"use client";
import { useDeferredValue, useState } from "react";
import Link from "next/link";
import { BookOpen, Plus, Search, ScanSearch } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { PageHeader } from "@/components/page-header";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { EmptyState, ErrorState } from "@/components/empty-state";
import { CategoryBadge } from "@/components/status";
import { RelativeTime } from "@/components/time";
import { NewPostmortemDialog } from "@/components/knowledge/new-postmortem";
import { usePostmortems, qk } from "@/lib/queries";
import { api } from "@/lib/api";
import type { Postmortem } from "@/lib/types";
import { postmortemHref } from "@/lib/routes";

function PostmortemRow({ p, score }: { p: Postmortem; score?: number }) {
  return (
    <Link href={postmortemHref(p.id)} className="block px-4 py-3 transition-colors hover:bg-muted/40">
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium">{p.title}</span>
            <CategoryBadge category={p.category} />
            <Badge variant={p.source === "generated" ? "default" : "muted"}>{p.source}</Badge>
          </div>
          <p className="mt-1 line-clamp-2 text-[13px] text-muted-foreground">
            <span className="text-foreground/80">Root cause:</span> {p.root_cause}
          </p>
          <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
            <span className="font-mono">
              {p.project ?? "any"}/{p.service ?? "—"}
            </span>
            {p.tags.map((t) => (
              <span key={t} className="rounded bg-muted px-1.5">
                #{t}
              </span>
            ))}
            <span>·</span>
            <RelativeTime iso={p.created_at} />
          </div>
        </div>
        {score !== undefined && (
          <div className="flex w-28 shrink-0 flex-col items-end gap-1">
            <span className="font-mono text-xs tabular">{score.toFixed(2)}</span>
            <div className="h-1 w-full overflow-hidden rounded-full bg-muted">
              <div className="h-full rounded-full bg-primary" style={{ width: `${Math.round(score * 100)}%` }} />
            </div>
            <span className="text-[10px] text-muted-foreground">similarity</span>
          </div>
        )}
      </div>
    </Link>
  );
}

export default function KnowledgePage() {
  const [mode, setMode] = useState<"semantic" | "keyword">("semantic");
  const [q, setQ] = useState("");
  const dq = useDeferredValue(q.trim());
  const [newOpen, setNewOpen] = useState(false);
  const all = usePostmortems(mode === "keyword" && dq ? { q: dq } : {});
  const search = useQuery({ queryKey: qk.search(dq), queryFn: () => api.searchPostmortems(dq, 20), enabled: mode === "semantic" && dq.length > 2 });
  const semantic = mode === "semantic" && dq.length > 2;
  const byId = new Map((all.data ?? []).map((p) => [p.id, p]));

  return (
    <div>
      <PageHeader
        title="Knowledge base"
        description="Postmortems AutoOps learns from. Every resolved incident adds one."
        actions={
          <Button onClick={() => setNewOpen(true)}>
            <Plus /> New postmortem
          </Button>
        }
      />
      <Card className="overflow-hidden">
        <div className="flex flex-wrap items-center gap-2 border-b p-3">
          <div className="relative min-w-60 flex-1">
            {semantic ? <ScanSearch className="absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-primary" /> : <Search className="absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />}
            <Input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder={mode === "semantic" ? "Describe a symptom… e.g. “writes failing, memory full”" : "Filter by keyword"}
              className="h-8 pl-8 text-[13px]"
            />
          </div>
          <Tabs value={mode} onValueChange={(v) => setMode(v as typeof mode)}>
            <TabsList className="h-8">
              <TabsTrigger value="semantic">
                <ScanSearch /> Semantic
              </TabsTrigger>
              <TabsTrigger value="keyword">Keyword</TabsTrigger>
            </TabsList>
          </Tabs>
          <span className="ml-auto text-xs text-muted-foreground tabular">{semantic ? `${search.data?.length ?? 0} matches` : `${all.data?.length ?? 0} postmortems`}</span>
        </div>
        {all.error ? (
          <ErrorState error={all.error} className="m-3" />
        ) : all.isLoading || (semantic && search.isLoading) ? (
          <div className="space-y-3 p-4">
            {Array.from({ length: 5 }).map((_, i) => (
              <Skeleton key={i} className="h-16 w-full" />
            ))}
          </div>
        ) : semantic ? (
          search.data?.length ? (
            <div className="divide-y">
              {search.data.map((m) => {
                const p = byId.get(m.postmortem_id);
                return p ? (
                  <PostmortemRow key={m.postmortem_id} p={p} score={m.score} />
                ) : (
                  <Link key={m.postmortem_id} href={postmortemHref(m.postmortem_id)} className="block px-4 py-3 hover:bg-muted/40">
                    {m.title} <span className="font-mono text-xs text-muted-foreground">{m.score.toFixed(2)}</span>
                  </Link>
                );
              })}
            </div>
          ) : (
            <EmptyState icon={ScanSearch} title="No similar postmortems" description="Nothing in the knowledge base is semantically close to that description." />
          )
        ) : all.data?.length ? (
          <div className="divide-y">
            {all.data.map((p) => (
              <PostmortemRow key={p.id} p={p} />
            ))}
          </div>
        ) : (
          <EmptyState icon={BookOpen} title={dq ? "No postmortems match" : "Knowledge base is empty"} description="Resolved incidents add postmortems automatically, or write one by hand." action={<Button size="sm" onClick={() => setNewOpen(true)}>New postmortem</Button>} />
        )}
      </Card>
      <NewPostmortemDialog open={newOpen} onOpenChange={setNewOpen} />
    </div>
  );
}
