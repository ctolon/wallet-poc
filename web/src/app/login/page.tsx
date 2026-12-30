import type { Metadata } from "next";
import { redirect } from "next/navigation";
import { DemoLogin, LoginFrame } from "@/components/login";
import { Notice } from "@/components/ui";
import { config } from "@/lib/config";
import { userSession, isOpen } from "@/lib/session";

export const metadata: Metadata = { title: "Log in" };
const ERRORS: Record<string, string> = {
  connection: "The login service cannot be reached. Try again shortly.",
  login: "The login could not be completed. Try again.",
};

export default async function Login({ searchParams }: { searchParams: Promise<{ error?: string }> }) {
  if (isOpen(await userSession())) redirect("/chat");
  const error = ERRORS[(await searchParams).error ?? ""];
  return (
    <LoginFrame title="Wallet Assistant">
      {error ? <div className="mb-4"><Notice tone="bad">{error}</Notice></div> : null}
      {config.authMode === "demo" ? (
        <DemoLogin />
      ) : (
        <div className="space-y-4">
          <p className="text-muted">You will be taken to your organisation’s login page.</p>
          {/* A plain link: the address answers with a redirect to the identity provider. */}
          <a href="/api/oidc/login" className="flex min-h-10 items-center justify-center rounded-lg bg-brand px-4 font-semibold text-on-brand hover:bg-brand-hover">Log in</a>
        </div>
      )}
    </LoginFrame>
  );
}
