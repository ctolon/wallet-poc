"use client";

import { ChevronRight } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState, type ReactNode, type SyntheticEvent } from "react";
import { call } from "@/lib/api";
import demoUsers from "@/lib/demo-users.json";
import { Avatar, Button, Failure, Input, ThemeButton } from "./ui";

export function LoginFrame({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="flex min-h-dvh flex-col">
      <div className="flex justify-end p-3"><ThemeButton /></div>
      <main className="mx-auto flex w-full max-w-md flex-1 flex-col justify-center px-5 pb-28">
        <h1 className="mb-6 text-3xl font-bold tracking-tight">{title}</h1>
        {children}
      </main>
    </div>
  );
}

function useLogin(url: string, next: string) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const submit = async (event: SyntheticEvent, body: object) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await call(url, { method: "POST", body });
      router.replace(next);
    } catch (e) {
      setError(e);
      setBusy(false);
    }
  };
  return { busy, error, submit };
}

/** The four people whose wallets wallet-mcp knows. */
export function DemoLogin() {
  const [chosen, setChosen] = useState("");
  const { busy, error, submit } = useLogin("/api/session", "/chat");
  return (
    <div className="space-y-4">
      <p className="text-muted">Choose who you are. Each person has a wallet, conversations and preferences of their own, all made up.</p>
      <ul className="divide-y overflow-hidden rounded-xl border">
        {demoUsers.map((u) => (
          <li key={u.id}>
            <button type="button" disabled={busy} aria-busy={busy && chosen === u.id} onClick={(e) => { setChosen(u.id); void submit(e, { userId: u.id }); }} className="flex w-full items-center gap-3 bg-raised px-4 py-3 text-left transition-colors hover:bg-hover focus-visible:-outline-offset-2 disabled:opacity-60">
              <Avatar name={u.name} />
              <span className="min-w-0 flex-1"><span className="block font-semibold">{u.name}</span><span className="block text-sm text-muted">{u.about}</span></span>
              <ChevronRight className="size-4 shrink-0 text-muted" aria-hidden />
            </button>
          </li>
        ))}
      </ul>
      {error ? <Failure error={error} /> : null}
    </div>
  );
}

export function StaffLogin() {
  const [apiKey, setApiKey] = useState("");
  const { busy, error, submit } = useLogin("/api/staff-session", "/admin");
  return (
    <form className="space-y-4" onSubmit={(e) => submit(e, { apiKey: apiKey.trim() })}>
      <Input label="Administrator key" hint="Your own key, starting with abk_. What you do is recorded under it." type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)} autoComplete="current-password" required autoFocus />
      {error ? <Failure error={error} /> : null}
      <Button type="submit" look="primary" busy={busy} className="w-full">Open the console</Button>
    </form>
  );
}
