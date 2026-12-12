"use client";
import { useEffect, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { Loader2 } from "lucide-react";
import { Sidebar } from "./sidebar";
import { Topbar } from "./topbar";
import { CommandPalette } from "./command-palette";
import { Logo } from "./logo";
import { useAuth } from "@/lib/auth";
import { consumeDeliberateLogout } from "@/lib/auth-events";

function Splash({ label }: { label: string }) {
  return (
    <div className="flex min-h-svh flex-col items-center justify-center gap-4" role="status" aria-live="polite">
      <Logo />
      <div className="flex items-center gap-2 text-xs text-muted-foreground">
        <Loader2 className="size-3.5 animate-spin" /> {label}
      </div>
    </div>
  );
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const [palette, setPalette] = useState(false);
  const pathname = usePathname();
  const router = useRouter();
  const { status, ready } = useAuth();
  const onLogin = pathname === "/login";

  // not signed in → /login, remembering where the person was going
  useEffect(() => {
    if (status !== "anon" || onLogin) return;
    if (consumeDeliberateLogout()) {
      router.replace("/login");
      return;
    }
    const target = pathname + window.location.search;
    router.replace(`/login?next=${encodeURIComponent(target)}`);
  }, [status, onLogin, pathname, router]);

  if (onLogin) return <>{children}</>;
  if (status === "loading") return <Splash label="Connecting…" />;
  if (!ready) return <Splash label="Redirecting to sign in…" />;

  // the deployment console owns the whole screen: no sidebar, no top bar
  if (/^\/deployments\/view\/?$/.test(pathname)) return <div className="min-h-svh">{children}</div>;

  return (
    <div className="flex min-h-svh">
      <Sidebar />
      <div className="flex min-w-0 flex-1 flex-col">
        <Topbar onOpenPalette={() => setPalette(true)} />
        <main className="mx-auto w-full max-w-[1520px] flex-1 px-4 py-5 lg:px-6 lg:py-6">{children}</main>
      </div>
      <CommandPalette open={palette} onOpenChange={setPalette} />
    </div>
  );
}
