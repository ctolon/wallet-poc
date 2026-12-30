import { redirect } from "next/navigation";
import type { ReactNode } from "react";
import { UserShell } from "@/components/shell";
import { userSession, isOpen } from "@/lib/session";

export default async function Layout({ children }: { children: ReactNode }) {
  const session = await userSession();
  if (!isOpen(session)) redirect("/login");
  return <UserShell name={session.name ?? session.userId ?? ""}>{children}</UserShell>;
}
