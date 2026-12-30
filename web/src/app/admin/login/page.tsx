import type { Metadata } from "next";
import { redirect } from "next/navigation";
import { LoginFrame, StaffLogin } from "@/components/login";
import { isOpen, staffSession } from "@/lib/session";

export const metadata: Metadata = { title: "Administrator login" };

export default async function Login() {
  if (isOpen(await staffSession())) redirect("/admin");
  return <LoginFrame title="Administration"><StaffLogin /></LoginFrame>;
}
