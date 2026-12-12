"use client";
import Link from "next/link";
import { LogOut, ShieldCheck, UserRound } from "lucide-react";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { useAuth, useLogout } from "@/lib/auth";
import { useDataSource } from "@/lib/datasource";

/** Account menu in the top bar; only shown when the server requires a login. */
export function UserMenu() {
  const { authEnabled, status } = useAuth();
  const logout = useLogout();
  const { source } = useDataSource();
  if (!authEnabled || status !== "authed") return null;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="icon-sm" aria-label="Account menu">
          <UserRound />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-52">
        <DropdownMenuLabel className="text-xs font-normal text-muted-foreground">
          Signed in as <span className="font-medium text-foreground">admin</span>
          {source === "mock" && <span className="block">(demo session)</span>}
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        <DropdownMenuItem asChild>
          <Link href="/privacy">
            <ShieldCheck /> Data &amp; privacy
          </Link>
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => logout.mutate()}>
          <LogOut /> Sign out
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
