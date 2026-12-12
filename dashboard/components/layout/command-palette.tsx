"use client";
import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useTheme } from "next-themes";
import { Bot, Eye, FlaskConical, Hand, Moon, Plus, Sun, Siren } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Command, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList, CommandSeparator } from "@/components/ui/command";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { NAV } from "./nav";
import { useChaosScenarios, useIncidents } from "@/lib/queries";
import { useSetMode } from "@/lib/mutations";
import { api, errorMessage } from "@/lib/api";
import { SeverityIcon, INCIDENT_STATUS } from "@/components/status";
import { incidentHref } from "@/lib/routes";

export function CommandPalette({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const router = useRouter();
  const { resolvedTheme, setTheme } = useTheme();
  const incidents = useIncidents({});
  const chaos = useChaosScenarios();
  const setMode = useSetMode();
  const qc = useQueryClient();

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        onOpenChange(!open);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onOpenChange]);

  const run = (fn: () => void) => {
    onOpenChange(false);
    fn();
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent showClose={false} className="top-[18%] max-w-xl translate-y-0 gap-0 overflow-hidden p-0">
        <DialogTitle className="sr-only">Command palette</DialogTitle>
        <Command loop>
          <CommandInput placeholder="Search incidents, pages, actions…" />
          <CommandList>
            <CommandEmpty>No results.</CommandEmpty>
            <CommandGroup heading="Go to">
              {NAV.map((n) => (
                <CommandItem key={n.href} value={`go ${n.label} ${n.keywords ?? ""}`} onSelect={() => run(() => router.push(n.href))}>
                  <n.icon />
                  {n.label}
                </CommandItem>
              ))}
            </CommandGroup>
            {!!incidents.data?.length && (
              <>
                <CommandSeparator />
                <CommandGroup heading="Incidents">
                  {incidents.data.slice(0, 12).map((i) => (
                    <CommandItem
                      key={i.id}
                      value={`incident ${i.title} ${i.alert_name} ${i.service} ${i.id}`}
                      onSelect={() => run(() => router.push(incidentHref(i.id)))}
                    >
                      <SeverityIcon severity={i.severity} />
                      <span className="truncate">{i.title}</span>
                      <span className="ml-auto shrink-0 text-xs text-muted-foreground">{INCIDENT_STATUS[i.status].label}</span>
                    </CommandItem>
                  ))}
                </CommandGroup>
              </>
            )}
            <CommandSeparator />
            <CommandGroup heading="Actions">
              <CommandItem value="mode autonomous" onSelect={() => run(() => setMode.mutate("autonomous"))}>
                <Bot /> Switch to Autonomous mode
              </CommandItem>
              <CommandItem value="mode observe" onSelect={() => run(() => setMode.mutate("observe"))}>
                <Eye /> Switch to Observe mode
              </CommandItem>
              <CommandItem value="mode approval" onSelect={() => run(() => setMode.mutate("approval"))}>
                <Hand /> Switch to Approval mode
              </CommandItem>
              <CommandItem value="theme toggle dark light" onSelect={() => run(() => setTheme(resolvedTheme === "dark" ? "light" : "dark"))}>
                {resolvedTheme === "dark" ? <Sun /> : <Moon />} Toggle {resolvedTheme === "dark" ? "light" : "dark"} theme
              </CommandItem>
              <CommandItem value="new manual incident" onSelect={() => run(() => router.push("/incidents?new=1"))}>
                <Siren /> Declare an incident
              </CommandItem>
              <CommandItem value="new project onboard" onSelect={() => run(() => router.push("/projects/new"))}>
                <Plus /> Onboard a project
              </CommandItem>
            </CommandGroup>
            {!!chaos.data?.length && (
              <>
                <CommandSeparator />
                <CommandGroup heading="Chaos Lab">
                  {chaos.data.map((s) => (
                    <CommandItem
                      key={s.name}
                      value={`chaos run ${s.name} ${s.title}`}
                      onSelect={() =>
                        run(async () => {
                          try {
                            await api.runChaos(s.name);
                            qc.invalidateQueries({ queryKey: ["audit"] });
                            toast(`Injecting ${s.title}…`, { description: "Watch the incident appear live.", action: { label: "Chaos Lab", onClick: () => router.push("/chaos") } });
                          } catch (e) {
                            toast.error("Chaos run failed", { description: errorMessage(e) });
                          }
                        })
                      }
                    >
                      <FlaskConical /> Run {s.title}
                      <span className="ml-auto font-mono text-[11px] text-muted-foreground">{s.name}</span>
                    </CommandItem>
                  ))}
                </CommandGroup>
              </>
            )}
          </CommandList>
        </Command>
      </DialogContent>
    </Dialog>
  );
}
