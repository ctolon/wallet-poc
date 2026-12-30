"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { dateTime } from "@/lib/format";
import type { Agent, AgentDetail, AgentVersion } from "@/lib/types";
import { Badge, Button, Confirm, Dialog, Failure, Input, Notice, PageTitle, Skeleton, TextArea } from "../ui";
import { Chat } from "../chat";
import { groupsHint, groupsOf, PagedTable, staff, usePages } from "./data";

const START = JSON.stringify({ system_prompt: "You are a helpful assistant. Answer briefly and clearly.", tools: [] }, null, 2);

function parse(text: string): Record<string, unknown> | null {
  try {
    const value: unknown = JSON.parse(text);
    return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
  } catch {
    return null;
  }
}

export function AgentsView() {
  const router = useRouter();
  const list = usePages<Agent>("agents");
  const [creating, setCreating] = useState(false);
  const [bad, setBad] = useState(false);
  const create = useMutation({ mutationFn: (body: object) => staff<AgentDetail>("agents", { method: "POST", body }), onSuccess: (a) => router.push(`/admin/assistants/${a.id}`) });
  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const config = parse(String(f.get("config")));
    setBad(!config);
    if (config) create.mutate({ slug: f.get("slug"), name: f.get("name"), description: f.get("description"), allowed_groups: groupsOf(f), config });
  };
  return (
    <>
      <PageTitle title="Assistants" action={<Button look="primary" onClick={() => setCreating(true)}>Create assistant</Button>}>Every change makes a new version; you can go back to an old one.</PageTitle>
      <PagedTable query={list} label="Assistants" id={(a) => a.id} empty="No assistants yet" columns={[
        { head: "Name", cell: (a) => <Link href={`/admin/assistants/${a.id}`} className="font-semibold text-brand underline underline-offset-4">{a.name}</Link> },
        { head: "Short name", cell: (a) => <code className="font-mono text-sm">{a.slug}</code> },
        { head: "Description", cell: (a) => a.description, className: "min-w-52" },
        { head: "Version", right: true, cell: (a) => a.version },
        { head: "Last change", cell: (a) => dateTime(a.updated_at), className: "whitespace-nowrap" },
      ]} />
      <Dialog open={creating} onClose={() => { setCreating(false); create.reset(); }} title="Create assistant">
        <form className="space-y-4" onSubmit={submit}>
          <Input label="Name" name="name" required maxLength={200} autoFocus />
          <Input label="Short name" name="slug" required pattern="[a-z0-9][a-z0-9\-]{1,62}" hint="Its name in the API: lower-case letters, digits and hyphens." />
          <Input label="Description" name="description" maxLength={2000} />
          <Input label="Groups that may use it" name="groups" hint={groupsHint} />
          <TextArea label="Settings (JSON)" name="config" defaultValue={START} rows={9} spellCheck={false} className="font-mono text-sm" error={bad ? "This is not a valid JSON object." : undefined} hint="The System page lists the tools. All fields: docs/agents.md" />
          {create.isError ? <Failure error={create.error} /> : null}
          <div className="flex justify-end"><Button type="submit" look="primary" busy={create.isPending}>Create assistant</Button></div>
        </form>
      </Dialog>
    </>
  );
}

export function AgentView({ id }: { id: string }) {
  const agent = useQuery({ queryKey: ["staff", "agent", id], queryFn: () => staff<AgentDetail>(`agents/${id}`), staleTime: Infinity, refetchOnWindowFocus: false });
  if (agent.isError) return <Failure error={agent.error} retry={() => agent.refetch()} />;
  if (!agent.data) return <Skeleton rows={10} />;
  return <Editor key={agent.data.version} agent={agent.data} />;
}

export function TryView({ id, threadId }: { id: string; threadId?: string }) {
  const agent = useQuery({ queryKey: ["staff", "agent", id], queryFn: () => staff<AgentDetail>(`agents/${id}`), staleTime: Infinity, refetchOnWindowFocus: false });
  if (agent.isError) return <Failure error={agent.error} retry={() => agent.refetch()} />;
  if (!agent.data) return <Skeleton rows={10} />;
  return (
    <div className="-my-6 flex h-[calc(100dvh-6.5rem-1px)] flex-col md:-my-8 md:h-dvh">
      <div className="flex flex-wrap items-center gap-x-4 border-b py-2">
        <Link href={`/admin/assistants/${id}`} className="font-medium text-brand underline underline-offset-4">{agent.data.name}, version {agent.data.version}</Link>
        {threadId ? <Link href={`/admin/assistants/${id}/try`} className="ml-auto font-medium text-brand underline underline-offset-4">New conversation</Link> : null}
      </div>
      <Chat key={threadId ?? "new"} threadId={threadId} tried={agent.data} />
    </div>
  );
}

function Editor({ agent }: { agent: AgentDetail }) {
  const client = useQueryClient();
  const router = useRouter();
  const [bad, setBad] = useState(false);
  const [target, setTarget] = useState<AgentVersion | null>(null);
  const [deleting, setDeleting] = useState(false);
  const versions = useQuery({ queryKey: ["staff", "versions", agent.id, agent.version], queryFn: () => staff<{ data: AgentVersion[] }>(`agents/${agent.id}/versions`) });
  const saved = (a: AgentDetail) => {
    setTarget(null);
    client.setQueryData(["staff", "agent", agent.id], a);
    return client.invalidateQueries({ queryKey: ["staff", "agents"] });
  };
  const save = useMutation({ mutationFn: (body: object) => staff<AgentDetail>(`agents/${agent.id}`, { method: "PATCH", body, headers: { "If-Match": `"${agent.version}"` } }), onSuccess: saved });
  const back = useMutation({ mutationFn: (version: number) => staff<AgentDetail>(`agents/${agent.id}/rollback`, { method: "POST", body: { version } }), onSuccess: saved });
  const remove = useMutation({ mutationFn: () => staff(`agents/${agent.id}`, { method: "DELETE" }), onSuccess: () => { router.replace("/admin/assistants"); return client.invalidateQueries({ queryKey: ["staff", "agents"] }); } });
  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const config = parse(String(f.get("config")));
    setBad(!config);
    if (!config) return;
    // The API merges the given fields, so a field that was taken out has to be reset by name.
    const removed = Object.fromEntries(Object.keys(agent.config).filter((k) => !(k in config)).map((k) => [k, null]));
    save.mutate({ name: f.get("name"), description: f.get("description"), allowed_groups: groupsOf(f), config: { ...removed, ...config } });
  };
  return (
    <div className="space-y-10">
      <PageTitle title={agent.name} action={<div className="flex flex-wrap gap-2"><Button look="primary" onClick={() => router.push(`/admin/assistants/${agent.id}/try`)}>Try it</Button><Button look="danger" onClick={() => setDeleting(true)}>Delete assistant</Button></div>}>
        <code className="font-mono">{agent.slug}</code> · version {agent.version} · {dateTime(agent.updated_at)}
      </PageTitle>
      <form className="space-y-4" onSubmit={submit}>
        <Input label="Name" name="name" defaultValue={agent.name} required maxLength={200} />
        <Input label="Description" name="description" defaultValue={agent.description} maxLength={2000} />
        <Input label="Groups that may use it" name="groups" defaultValue={agent.allowed_groups.join(", ")} hint={`${groupsHint} Counts for all versions.`} />
        <TextArea label="Settings (JSON)" name="config" defaultValue={JSON.stringify(agent.config, null, 2)} rows={20} spellCheck={false} className="font-mono text-sm" error={bad ? "This is not a valid JSON object." : undefined} hint="New answers use these settings; answers in progress finish with the old version." />
        {save.isError ? <Failure error={save.error} /> : null}
        <Button type="submit" look="primary" busy={save.isPending}>Save as a new version</Button>
      </form>
      <section>
        <h2 className="mb-3 text-lg font-bold">Versions</h2>
        {versions.isError ? <Failure error={versions.error} /> : versions.data ? (
          <ul className="divide-y rounded-xl border">
            {versions.data.data.map((v) => (
              <li key={v.version} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-2">
                <span className="w-20 font-semibold">Version {v.version}</span>
                <span className="flex-1 text-sm text-muted"><span className="whitespace-nowrap">{dateTime(v.created_at)}</span> · <span className="break-all">{v.created_by}</span></span>
                {v.version === agent.version ? <Badge tone="good">In use</Badge> : <Button look="quiet" onClick={() => setTarget(v)}>Go back to this version</Button>}
              </li>
            ))}
          </ul>
        ) : <Skeleton />}
      </section>
      <Dialog open={!!target} onClose={() => { setTarget(null); back.reset(); }} title={`Version ${target?.version}`}>
        <div className="space-y-4">
          <pre className="max-h-80 overflow-auto rounded-lg bg-panel p-3 font-mono text-sm whitespace-pre-wrap">{JSON.stringify(target?.config, null, 2)}</pre>
          <Notice>These settings are saved as a new version and used at once.</Notice>
          {back.isError ? <Failure error={back.error} /> : null}
          <div className="flex justify-end"><Button look="primary" busy={back.isPending} onClick={() => target && back.mutate(target.version)}>Restore version {target?.version}</Button></div>
        </div>
      </Dialog>
      <Confirm open={deleting} onClose={() => { setDeleting(false); remove.reset(); }} title="Delete the assistant?" action="Delete assistant" busy={remove.isPending} error={remove.error} onConfirm={() => remove.mutate()}>Users can no longer start conversations with “{agent.name}”.</Confirm>
    </div>
  );
}
