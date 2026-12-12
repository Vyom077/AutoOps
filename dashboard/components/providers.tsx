"use client";
import { useEffect, useState } from "react";
import { QueryClient, QueryClientProvider, useQueryClient } from "@tanstack/react-query";
import { ThemeProvider, useTheme } from "next-themes";
import { Toaster } from "sonner";
import { TooltipProvider } from "@/components/ui/tooltip";
import { configureRuntime } from "@/lib/config";
import { useRouter } from "next/navigation";
import { setNavigator, useLiveEvents } from "@/lib/live";
import { AUTH_KEY, useAuth } from "@/lib/auth";
import { setUnauthorizedHandler } from "@/lib/auth-events";
import type { AuthMe } from "@/lib/types";

function LiveEvents() {
  const router = useRouter();
  const qc = useQueryClient();
  const { ready } = useAuth();
  useEffect(() => setNavigator((href) => router.push(href)), [router]);
  // any 401 means the session is gone: the shell then redirects to /login (keeping the target)
  useEffect(() => {
    setUnauthorizedHandler(() => qc.setQueryData<AuthMe>(AUTH_KEY, { authenticated: false, auth_enabled: true }));
    return () => setUnauthorizedHandler(null);
  }, [qc]);
  // the event stream needs the session cookie, so only open it once we are signed in (or auth is off)
  useLiveEvents(ready);
  return null;
}

function ThemedToaster() {
  const { resolvedTheme } = useTheme();
  return (
    <Toaster
      theme={resolvedTheme === "light" ? "light" : "dark"}
      position="bottom-right"
      closeButton
      toastOptions={{ classNames: { toast: "!bg-popover !border-border !text-popover-foreground !shadow-xl", description: "!text-muted-foreground" } }}
    />
  );
}

export function Providers({ children }: { children: React.ReactNode }) {
  const [client] = useState(() => {
    configureRuntime();
    return new QueryClient({
      defaultOptions: {
        queries: { staleTime: 15_000, refetchOnWindowFocus: false, retry: 1 },
      },
    });
  });
  return (
    <ThemeProvider attribute="class" defaultTheme="dark" enableSystem={false} disableTransitionOnChange>
      <QueryClientProvider client={client}>
        <TooltipProvider delayDuration={250}>
          <LiveEvents />
          {children}
          <ThemedToaster />
        </TooltipProvider>
      </QueryClientProvider>
    </ThemeProvider>
  );
}
