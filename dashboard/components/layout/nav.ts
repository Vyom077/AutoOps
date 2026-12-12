import {
  LayoutDashboard,
  Siren,
  Boxes,
  Rocket,
  BookOpen,
  FlaskConical,
  FolderKanban,
  ScrollText,
  Settings,
  ShieldCheck,
  type LucideIcon,
} from "lucide-react";

export interface NavItem {
  href: string;
  label: string;
  icon: LucideIcon;
  group: string;
  keywords?: string;
}

export const NAV: NavItem[] = [
  { href: "/", label: "Overview", icon: LayoutDashboard, group: "Operate", keywords: "home dashboard kpi" },
  { href: "/incidents", label: "Incidents", icon: Siren, group: "Operate", keywords: "alerts" },
  { href: "/deployments", label: "Deployments", icon: Rocket, group: "Operate", keywords: "deploy rollback release ship merged fix" },
  { href: "/services", label: "Services", icon: Boxes, group: "Operate", keywords: "containers health logs" },
  { href: "/knowledge", label: "Knowledge base", icon: BookOpen, group: "Learn", keywords: "postmortems" },
  { href: "/chaos", label: "Chaos Lab", icon: FlaskConical, group: "Learn", keywords: "scenarios demo inject" },
  { href: "/projects", label: "Projects", icon: FolderKanban, group: "Configure", keywords: "profiles policy" },
  { href: "/audit", label: "Audit log", icon: ScrollText, group: "Configure", keywords: "history" },
  { href: "/privacy", label: "Data & privacy", icon: ShieldCheck, group: "Configure", keywords: "egress redaction llm leaves network" },
  { href: "/settings", label: "Settings", icon: Settings, group: "Configure", keywords: "llm mode slack github" },
];

export function isActive(pathname: string, href: string) {
  return href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(href + "/");
}
