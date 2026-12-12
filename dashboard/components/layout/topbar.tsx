"use client";
import { useTheme } from "next-themes";
import { Menu, Moon, Search, Sun, FlaskConical, Radio, ShieldOff } from "lucide-react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { Kbd } from "@/components/ui/kbd";
import { Badge } from "@/components/ui/badge";
import { Tip } from "@/components/ui/tooltip";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { ModeSwitch } from "@/components/mode-switch";
import { SidebarNav } from "./sidebar";
import { UserMenu } from "./user-menu";
import { Logo } from "./logo";
import { useDataSource } from "@/lib/datasource";
import { useLiveStatus } from "@/lib/live";
import { useSettings } from "@/lib/queries";
import { cn } from "@/lib/utils";
import { useState } from "react";

function DataSourceBadge() {
  const { source, reason } = useDataSource();
  if (source !== "mock") return null;
  return (
    <Tip content={reason || "In-browser mock data"}>
      <Badge variant="warning" className="h-6 gap-1.5 px-2 text-xs">
        <FlaskConical />
        Demo data
      </Badge>
    </Tip>
  );
}

function LiveIndicator() {
  const status = useLiveStatus();
  const tone = status === "open" ? "bg-success" : status === "connecting" ? "bg-pending" : "bg-warning";
  const label = status === "open" ? "Live" : status === "connecting" ? "Connecting" : status === "reconnecting" ? "Reconnecting" : "Offline";
  return (
    <Tip content={`Event stream: ${label.toLowerCase()} (GET /events/stream)`}>
      <div className="hidden items-center gap-1.5 rounded-md px-1.5 text-xs text-muted-foreground sm:flex">
        <span className="relative flex size-2">
          {status === "open" && <span className={cn("absolute inline-flex size-full animate-ping rounded-full opacity-60", tone)} />}
          <span className={cn("relative inline-flex size-2 rounded-full", tone)} />
        </span>
        <Radio className="size-3.5" />
        {label}
      </div>
    </Tip>
  );
}

function KillSwitchBadge() {
  const { data } = useSettings();
  if (!data || data.auto_remediation_enabled) return null;
  return (
    <Tip content="Auto-remediation is disabled globally. Nothing runs without a human.">
      <Link href="/settings">
        <Badge variant="critical" className="h-6 gap-1.5 px-2 text-xs">
          <ShieldOff />
          Auto-fix off
        </Badge>
      </Link>
    </Tip>
  );
}

export function Topbar({ onOpenPalette }: { onOpenPalette: () => void }) {
  const { resolvedTheme, setTheme } = useTheme();
  const [menu, setMenu] = useState(false);
  return (
    <header className="sticky top-0 z-30 flex h-14 items-center gap-2 border-b bg-background/80 px-3 backdrop-blur-md md:px-4 lg:px-6">
      <Button variant="ghost" size="icon-sm" className="md:hidden" onClick={() => setMenu(true)} aria-label="Open navigation">
        <Menu />
      </Button>
      <Sheet open={menu} onOpenChange={setMenu}>
        <SheetContent side="left" className="p-3">
          <SheetTitle className="sr-only">Navigation</SheetTitle>
          <div className="mb-4 px-1 pt-1">
            <Logo />
          </div>
          <SidebarNav onNavigate={() => setMenu(false)} />
        </SheetContent>
      </Sheet>

      <button
        onClick={onOpenPalette}
        className="flex h-8 w-full max-w-xs items-center gap-2 rounded-md border bg-muted/40 px-2.5 text-[13px] text-muted-foreground transition-colors hover:bg-muted/70 hover:text-foreground"
      >
        <Search className="size-3.5" />
        <span className="flex-1 truncate text-left">Search or jump to…</span>
        <Kbd>⌘K</Kbd>
      </button>

      <div className="ml-auto flex items-center gap-2">
        <DataSourceBadge />
        <KillSwitchBadge />
        <LiveIndicator />
        <ModeSwitch />
        <Tip content={`Switch to ${resolvedTheme === "dark" ? "light" : "dark"} theme`}>
          <Button variant="ghost" size="icon-sm" onClick={() => setTheme(resolvedTheme === "dark" ? "light" : "dark")} aria-label="Toggle theme">
            <Sun className="hidden dark:block" />
            <Moon className="dark:hidden" />
          </Button>
        </Tip>
        <UserMenu />
      </div>
    </header>
  );
}
