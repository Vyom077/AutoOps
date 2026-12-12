"use client";
import Link from "next/link";
import { FileText, ArrowUpRight } from "lucide-react";
import { Card } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { Markdown } from "@/components/markdown";
import { usePostmortem } from "@/lib/queries";
import { postmortemHref } from "@/lib/routes";

export function PostmortemCard({ id }: { id: string }) {
  const { data, isLoading } = usePostmortem(id);
  return (
    <Card>
      <div className="flex items-center gap-2 border-b px-4 py-2.5">
        <FileText className="size-4 text-muted-foreground" />
        <h3 className="text-sm font-semibold">Generated postmortem</h3>
        <Link href={postmortemHref(id)} className="ml-auto flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground">
          Open in knowledge base <ArrowUpRight className="size-3" />
        </Link>
      </div>
      <div className="p-5">
        {isLoading || !data ? (
          <div className="space-y-2">
            <Skeleton className="h-5 w-1/2" />
            <Skeleton className="h-3 w-full" />
            <Skeleton className="h-3 w-4/5" />
          </div>
        ) : (
          <Markdown className="max-w-3xl">{data.markdown}</Markdown>
        )}
      </div>
    </Card>
  );
}
