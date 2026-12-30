import type { Metadata } from "next";
import { redirect } from "next/navigation";
import type { ReactNode } from "react";
import { AdminShell } from "@/components/admin/shell";
import { isOpen, staffSession } from "@/lib/session";

export const metadata: Metadata = { title: { default: "Administration", template: "%s · Administration" } };

export default async function Layout({ children }: { children: ReactNode }) {
  if (!isOpen(await staffSession())) redirect("/admin/login");
  return <AdminShell>{children}</AdminShell>;
}
