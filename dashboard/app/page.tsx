"use client";
import { useState } from "react";
import Link from "next/link";
import { PageHeader } from "@/components/page-header";
import { Card } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { KpiTiles } from "@/components/overview/kpis";
import { ApprovalQueue } from "@/components/overview/approval-queue";
import { ActivityFeed } from "@/components/overview/activity-feed";
import { ServiceHealthGrid } from "@/components/overview/service-grid";
import { ActiveIncidents } from "@/components/overview/active-incidents";
import { IncidentsChart, MttrChart } from "@/components/charts/trend-charts";
import { ErrorState } from "@/components/empty-state";
import { FirstRun } from "@/components/overview/first-run";
import { useProjects, useStats } from "@/lib/queries";

const RANGES = { "24h": 1, "7d": 7, "30d": 30 } as const;

export default function OverviewPage() {
  const [range, setRange] = useState<keyof typeof RANGES>("7d");
  const days = RANGES[range];
  const stats = useStats(days);
  const hourly = days === 1;
  const projects = useProjects();

  // nothing to watch yet: a clear next step instead of empty charts
  if (projects.isSuccess && projects.data.length === 0) {
    return (
      <div className="space-y-4">
        <PageHeader title="Overview" description="What AutoOps is doing across your Compose projects, live." className="mb-1" />
        <FirstRun />
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <PageHeader
        title="Overview"
        description="What AutoOps is doing across your Compose projects, live."
        actions={
          <Tabs value={range} onValueChange={(v) => setRange(v as keyof typeof RANGES)}>
            <TabsList>
              {Object.keys(RANGES).map((r) => (
                <TabsTrigger key={r} value={r} className="px-3">
                  {r}
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
        }
        className="mb-1"
      />

      <ApprovalQueue />

      {stats.isError ? <ErrorState error={stats.error} /> : <KpiTiles stats={stats.data} loading={stats.isLoading} />}

      <div className="grid gap-4 xl:grid-cols-3">
        <Card className="p-4">
          <div className="mb-2 flex items-center justify-between">
            <div>
              <h3 className="text-sm font-semibold">Incidents over time</h3>
              <p className="text-xs text-muted-foreground">Opened vs. resolved</p>
            </div>
            <div className="flex items-center gap-3 text-xs text-muted-foreground">
              <span className="flex items-center gap-1.5">
                <span className="size-2 rounded-sm bg-chart-1" />
                Incidents
              </span>
              <span className="flex items-center gap-1.5">
                <span className="size-2 rounded-sm bg-chart-2" />
                Resolved
              </span>
            </div>
          </div>
          {stats.data ? <IncidentsChart stats={stats.data} hourly={hourly} /> : <Skeleton className="h-[220px]" />}
        </Card>
        <Card className="p-4">
          <div className="mb-2">
            <h3 className="text-sm font-semibold">MTTR trend</h3>
            <p className="text-xs text-muted-foreground">Average time from failure to verified recovery</p>
          </div>
          {stats.data ? <MttrChart stats={stats.data} hourly={hourly} /> : <Skeleton className="h-[220px]" />}
        </Card>
        <Card className="flex flex-col p-4">
          <div className="mb-2 flex items-center justify-between">
            <h3 className="text-sm font-semibold">Active incidents</h3>
            <Link href="/incidents" className="text-xs text-muted-foreground hover:text-foreground">
              View all →
            </Link>
          </div>
          <div className="-mx-2 max-h-[228px] flex-1 overflow-y-auto scrollbar-thin">
            <ActiveIncidents />
          </div>
        </Card>
      </div>

      <div className="grid gap-4 xl:grid-cols-3">
        <div className="xl:col-span-2">
          <ServiceHealthGrid />
        </div>
        <Card className="flex flex-col p-4">
          <div className="mb-2 flex items-center gap-2">
            <h3 className="text-sm font-semibold">Live activity</h3>
            <span className="relative flex size-1.5">
              <span className="absolute inline-flex size-full animate-ping rounded-full bg-success opacity-60" />
              <span className="relative inline-flex size-1.5 rounded-full bg-success" />
            </span>
          </div>
          <div className="-mx-2 max-h-[340px] overflow-y-auto scrollbar-thin">
            <ActivityFeed />
          </div>
        </Card>
      </div>
    </div>
  );
}
