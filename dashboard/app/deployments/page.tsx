"use client";
import Link from "next/link";
import { Rocket } from "lucide-react";
import { PageHeader } from "@/components/page-header";
import { Card } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { EmptyState, ErrorState } from "@/components/empty-state";
import { RelativeTime, Duration } from "@/components/time";
import { DeployStatusBadge, methodLabel, shortSha } from "@/components/deploy/deploy-status";
import { useDeployments } from "@/lib/queries";
import { deploymentHref } from "@/lib/routes";

export default function DeploymentsPage() {
  const { data, isLoading, error } = useDeployments();
  return (
    <div>
      <PageHeader title="Deployments" description="Every time a merged fix was deployed (or rolled back) from the dashboard. Open one to watch its log." />
      {error ? (
        <ErrorState error={error} />
      ) : isLoading ? (
        <Skeleton className="h-48 w-full" />
      ) : !data?.length ? (
        <EmptyState icon={Rocket} title="No deployments yet" description="When a fix pull request is merged, press “Deploy this fix” on the incident to roll it out and watch it live here." />
      ) : (
        <Card className="overflow-hidden p-0">
          <Table data-testid="deployments-table">
            <TableHeader>
              <TableRow>
                <TableHead>Service</TableHead>
                <TableHead>Method</TableHead>
                <TableHead>Commit</TableHead>
                <TableHead>Status</TableHead>
                <TableHead>Duration</TableHead>
                <TableHead>Started</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.map((d) => (
                <TableRow key={d.id} className="cursor-pointer">
                  <TableCell>
                    <Link href={deploymentHref(d.id)} className="font-medium hover:underline">
                      {d.project}/<span className="font-mono">{d.service}</span>
                    </Link>
                  </TableCell>
                  <TableCell className="text-muted-foreground">{methodLabel(d.method)}</TableCell>
                  <TableCell className="font-mono text-xs">{shortSha(d.commit_sha)}</TableCell>
                  <TableCell>
                    <DeployStatusBadge status={d.status} />
                  </TableCell>
                  <TableCell>
                    <Duration from={d.started_at ?? d.created_at} to={d.finished_at} />
                  </TableCell>
                  <TableCell>
                    <RelativeTime iso={d.created_at} className="text-muted-foreground" />
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </Card>
      )}
    </div>
  );
}
