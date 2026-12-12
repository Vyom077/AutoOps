"use client";
import Link from "next/link";
import { BookOpen } from "lucide-react";
import { Card } from "@/components/ui/card";
import type { PostmortemMatch } from "@/lib/types";
import { postmortemHref } from "@/lib/routes";

export function SimilarPostmortems({ matches }: { matches: PostmortemMatch[] }) {
  return (
    <Card>
      <div className="flex items-center gap-2 border-b px-4 py-2.5">
        <BookOpen className="size-4 text-muted-foreground" />
        <h3 className="text-sm font-semibold">Similar past incidents</h3>
      </div>
      <div className="p-2">
        {matches.length ? (
          matches.map((m) => (
            <Link key={m.postmortem_id} href={postmortemHref(m.postmortem_id)} className="flex items-center gap-3 rounded-md px-2 py-2 hover:bg-muted/50">
              <div className="min-w-0 flex-1 truncate text-[13px]">{m.title}</div>
              <div className="flex w-24 shrink-0 items-center gap-2">
                <div className="h-1 flex-1 overflow-hidden rounded-full bg-muted">
                  <div className="h-full rounded-full bg-primary" style={{ width: `${Math.round(m.score * 100)}%` }} />
                </div>
                <span className="font-mono text-[11px] text-muted-foreground tabular">{m.score.toFixed(2)}</span>
              </div>
            </Link>
          ))
        ) : (
          <p className="px-2 py-2 text-sm text-muted-foreground">No similar postmortems found yet.</p>
        )}
      </div>
    </Card>
  );
}
