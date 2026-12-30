"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { useState } from "react";
import { api, ApiError } from "@/lib/api";
import { dateTime } from "@/lib/format";
import type { Memory } from "@/lib/types";
import { Connections } from "./connections";
import { Button, Confirm, Failure, IconButton, Notice, PageTitle, Skeleton } from "./ui";

export function Privacy() {
  const client = useQueryClient();
  const [erasing, setErasing] = useState(false);
  const memories = useQuery({ queryKey: ["memories"], queryFn: () => api<{ data: Memory[] }>("user", "memories").catch((e: unknown) => {
    if (e instanceof ApiError && e.status === 404) return { data: [] }; // features.memory is off
    throw e;
  }) });
  const forget = useMutation({
    mutationFn: (id?: string) => api("user", id ? `memories/${id}` : "memories", { method: "DELETE" }),
    onSuccess: () => client.invalidateQueries({ queryKey: ["memories"] }),
  });
  const download = useMutation({
    mutationFn: () => api("user", "privacy/export", { method: "POST" }),
    onSuccess: (data) => {
      const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
      const link = Object.assign(document.createElement("a"), { href: url, download: "my-data.json" });
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
    },
  });
  const erase = useMutation({
    mutationFn: () => api("user", "privacy/erase", { method: "POST" }),
    onSuccess: async () => { setErasing(false); client.removeQueries({ queryKey: ["messages"] }); await client.invalidateQueries(); },
  });
  return (
    <main className="min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto max-w-3xl space-y-10 px-4 py-8">
        <PageTitle title="My data">See, download and delete what the assistant keeps about you.</PageTitle>
        <section className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h2 className="text-lg font-bold">Remembered preferences</h2>
            {(memories.data?.data.length ?? 0) > 1 ? <Button onClick={() => forget.mutate(undefined)} busy={forget.isPending}>Forget all</Button> : null}
          </div>
          {memories.isPending ? <Skeleton rows={3} /> : memories.isError ? <Failure error={memories.error} retry={() => memories.refetch()} /> : memories.data.data.length ? (
            <ul className="divide-y rounded-xl border">
              {memories.data.data.map((m) => (
                <li key={m.id} className="flex items-center gap-3 py-2 pr-2 pl-4">
                  <div className="min-w-0 flex-1"><p className="wrap-anywhere">{m.text}</p><p className="text-sm text-muted">{dateTime(m.created_at)}</p></div>
                  <IconButton label={`Forget: ${m.text}`} onClick={() => forget.mutate(m.id)}><Trash2 /></IconButton>
                </li>
              ))}
            </ul>
          ) : <p className="text-muted">Nothing yet. What you ask the assistant to remember appears here.</p>}
          {forget.isError ? <Failure error={forget.error} /> : null}
        </section>
        <Connections />
        <section className="space-y-3">
          <h2 className="text-lg font-bold">A copy of your data</h2>
          <p className="max-w-[65ch] text-muted">Your conversations, preferences, approvals and action records in one file. It contains personal information.</p>
          <Button onClick={() => download.mutate()} busy={download.isPending}>Download my data</Button>
          {download.isError ? <Failure error={download.error} /> : null}
        </section>
        <section className="space-y-3">
          <h2 className="text-lg font-bold">Deleting your data</h2>
          <p className="max-w-[65ch] text-muted">Your conversations, preferences and files are deleted. The record of actions you approved is kept.</p>
          <Button look="danger" onClick={() => setErasing(true)}>Delete my data</Button>
          {erase.isSuccess ? <Notice tone="good">Your data was deleted.</Notice> : null}
        </section>
      </div>
      <Confirm open={erasing} onClose={() => { setErasing(false); erase.reset(); }} title="Delete all your data?" action="Delete my data" word="DELETE" busy={erase.isPending} error={erase.error} onConfirm={() => erase.mutate()}>
        Your conversations, preferences and files are deleted for good. This cannot be undone.
      </Confirm>
    </main>
  );
}
