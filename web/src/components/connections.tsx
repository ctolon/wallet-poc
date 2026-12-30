"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, ApiError } from "@/lib/api";
import { Button, Failure, Input, Notice, PageTitle } from "./ui";

type Server = { name: string; auth: string | null; hint: string; connected: boolean | null };

/** Accounts of the user at MCP servers. Shows nothing when no server needs one. */
export function Connections() {
  const client = useQueryClient();
  const servers = useQuery({ queryKey: ["mcp-servers"], queryFn: () => api<{ data: Server[] }>("user", "mcp/servers").catch((e: unknown) => {
    if (e instanceof ApiError && e.status === 404) return { data: [] }; // features.mcp is off
    throw e;
  }) });
  const again = () => client.invalidateQueries({ queryKey: ["mcp-servers"] });
  const disconnect = useMutation({ mutationFn: (name: string) => api("user", `mcp/servers/${name}/connection`, { method: "DELETE" }), onSuccess: again });
  const own = servers.data?.data.filter((s) => s.connected !== null) ?? [];
  if (!own.length) return null;
  return (
    <section className="space-y-4">
      <h2 className="text-lg font-bold">Connected services</h2>
      <ul className="divide-y rounded-xl border">
        {own.map((s) => (
          <li key={s.name} className="space-y-2 px-4 py-3">
            <div className="flex flex-wrap items-center gap-3">
              <div className="min-w-0 flex-1"><p className="font-medium">{s.name}</p><p className="text-sm text-muted">{s.connected ? "Connected" : s.hint || "Not connected"}</p></div>
              {s.connected ? <Button onClick={() => disconnect.mutate(s.name)} busy={disconnect.isPending && disconnect.variables === s.name}>Disconnect</Button> : s.auth === "oauth" ? <SignIn name={s.name} /> : null}
            </div>
            {!s.connected && s.auth === "user_key" ? <KeyForm name={s.name} onSaved={again} /> : null}
          </li>
        ))}
      </ul>
      {disconnect.isError ? <Failure error={disconnect.error} /> : null}
    </section>
  );
}

function SignIn({ name }: { name: string }) {
  const start = useMutation({
    mutationFn: () => api<{ url: string }>("user", `mcp/servers/${name}/connect`, { method: "POST" }),
    onSuccess: ({ url }) => window.location.assign(url),
  });
  return <><Button look="primary" onClick={() => start.mutate()} busy={start.isPending}>Connect</Button>{start.isError ? <Failure error={start.error} /> : null}</>;
}

export function KeyForm({ name, onSaved }: { name: string; onSaved: () => void }) {
  const [key, setKey] = useState("");
  const save = useMutation({ mutationFn: () => api("user", `mcp/servers/${name}/key`, { method: "PUT", body: { key } }), onSuccess: () => { setKey(""); onSaved(); } });
  const submit = (e: FormEvent) => { e.preventDefault(); if (key.trim()) save.mutate(); };
  return (
    <form className="space-y-2" onSubmit={submit}>
      <Input type="password" autoComplete="off" label={`Your key for ${name}`} value={key} onChange={(e) => setKey(e.target.value)} />
      <Button look="primary" type="submit" busy={save.isPending} disabled={!key.trim()}>Save</Button>
      {save.isError ? <Failure error={save.error} /> : null}
    </form>
  );
}

/** Where a sign-in service sends the browser back to. */
export function Connected() {
  const sent = useRef(false);
  const finish = useMutation({ mutationFn: () => api<{ server: string }>("user", "mcp/callback", { method: "POST", body: { url: window.location.href } }) });
  const { mutate } = finish;
  useEffect(() => {
    if (sent.current) return; // a sign-in can be finished once
    sent.current = true;
    mutate();
  }, [mutate]);
  return (
    <main className="mx-auto w-full max-w-xl space-y-4 px-4 py-8">
      <PageTitle title="Connecting">{finish.isPending || finish.isIdle ? "One moment." : ""}</PageTitle>
      {finish.isSuccess ? <Notice tone="good">{finish.data.server} is connected. Go back to your conversation and choose Done.</Notice> : null}
      {finish.isError ? <Failure error={finish.error} /> : null}
    </main>
  );
}
