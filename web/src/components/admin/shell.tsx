"use client";

import { BookOpen, Bot, ChartColumn, KeyRound, LogOut, MessageCircleWarning, ScrollText, Settings2, Webhook, Workflow } from "lucide-react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import type { FeatureInfo } from "@/lib/types";
import { useLogout } from "../shell";
import { Failure, IconButton, ThemeButton } from "../ui";
import { staff } from "./data";

const LINKS = [
  ["/admin", "Usage", ChartColumn],
  ["/admin/feedback", "Feedback", MessageCircleWarning],
  ["/admin/assistants", "Assistants", Bot],
  ["/admin/flows", "Flows", Workflow],
  ["/admin/knowledge", "Knowledge bases", BookOpen],
  ["/admin/audit", "Audit log", ScrollText],
  ["/admin/keys", "API keys", KeyRound],
  ["/admin/webhooks", "Webhooks", Webhook],
  ["/admin/system", "System", Settings2],
] as const;

export function AdminShell({ children }: { children: ReactNode }) {
  const path = usePathname();
  const logout = useLogout("/api/staff-session");
  const info = useQuery({ queryKey: ["staff", "features"], queryFn: () => staff<FeatureInfo>("admin/features") });
  const links = LINKS.filter(([href]) => (href !== "/admin/knowledge" || info.data?.features.rag) && (href !== "/admin/flows" || info.data?.features.graph_flows));
  return (
    <div className="flex min-h-dvh flex-col md:flex-row">
      <aside className="border-b bg-panel md:sticky md:top-0 md:h-dvh md:w-60 md:shrink-0 md:overflow-y-auto md:border-r md:border-b-0">
        <div className="flex items-center gap-1 px-4 py-2 md:py-4">
          <span className="flex-1 text-lg font-bold tracking-tight">Administration</span>
          <ThemeButton />
          <IconButton label="Log out" onClick={() => logout.mutate()} disabled={logout.isPending}><LogOut /></IconButton>
        </div>
        {logout.isError ? <div className="px-3 pb-2"><Failure error={logout.error} /></div> : null}
        <nav aria-label="Administration" className="flex gap-1 overflow-x-auto px-3 pb-2 md:flex-col">
          {links.map(([href, label, Icon]) => {
            const current = href === "/admin" ? path === href : path.startsWith(href);
            return (
              <Link key={href} href={href} ref={current ? (el) => el?.scrollIntoView({ block: "nearest", inline: "center" }) : undefined} aria-current={current ? "page" : undefined} className="flex min-h-10 shrink-0 items-center gap-2.5 rounded-lg px-3 whitespace-nowrap hover:bg-hover aria-[current]:bg-tint aria-[current]:font-semibold">
                <Icon className="size-4 text-muted" aria-hidden />{label}
              </Link>
            );
          })}
        </nav>
      </aside>
      <main className="min-w-0 flex-1 px-4 py-6 md:px-8 md:py-8"><div className="mx-auto max-w-5xl">{children}</div></main>
    </div>
  );
}
