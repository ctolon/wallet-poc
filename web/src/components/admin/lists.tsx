"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ThumbsDown, ThumbsUp } from "lucide-react";
import { useState, type FormEvent } from "react";
import { dateTime } from "@/lib/format";
import type { ApiKey, ApiKeyCreated, AuditEntry, FeatureInfo, Feedback, Tool, Webhook, WebhookCreated } from "@/lib/types";
import { Badge, Button, Check, Confirm, Dialog, Empty, Failure, Input, OneTimeSecret, PageTitle, Select, Skeleton } from "../ui";
import { groupsOf, PagedTable, staff, Table, usePages } from "./data";

const useRefresh = () => {
  const client = useQueryClient();
  return () => client.invalidateQueries({ queryKey: ["staff"] });
};

export function FeedbackView() {
  const [score, setScore] = useState("");
  const list = usePages<Feedback>(`admin/feedback${score && `?score=${score}`}`);
  return (
    <>
      <PageTitle title="Feedback" action={<div className="w-44"><Select label="Rating" value={score} onChange={(e) => setScore(e.target.value)}><option value="">All</option><option value="-1">Not helpful</option><option value="1">Helpful</option></Select></div>}>
        How users rated answers. Personal information is hidden and the user is not shown.
      </PageTitle>
      <PagedTable query={list} label="Feedback" id={(f) => f.id} empty="No feedback with this filter" columns={[
        { head: "Rating", cell: (f) => f.score > 0 ? <span className="inline-flex items-center gap-1.5 whitespace-nowrap text-good"><ThumbsUp className="size-4" aria-hidden />Helpful</span> : f.score < 0 ? <span className="inline-flex items-center gap-1.5 whitespace-nowrap text-bad"><ThumbsDown className="size-4" aria-hidden />Not helpful</span> : "Neutral" },
        { head: "Description", cell: (f) => f.comment || <span className="text-muted">None</span>, className: "min-w-64 wrap-anywhere" },
        { head: "Run", cell: (f) => <code className="font-mono text-sm">{f.run_id}</code> },
        { head: "Date", cell: (f) => dateTime(f.created_at), className: "whitespace-nowrap" },
      ]} />
    </>
  );
}

export function AuditView() {
  const list = usePages<AuditEntry>("admin/audit-logs");
  return (
    <>
      <PageTitle title="Audit log">Every entry carries the hash of the one before, so later changes show. Users appear under a pseudonym.</PageTitle>
      <PagedTable query={list} label="Audit log" id={(a) => a.id} empty="No entries yet" columns={[
        { head: "No.", right: true, cell: (a) => a.seq },
        { head: "Date", cell: (a) => dateTime(a.created_at), className: "whitespace-nowrap" },
        { head: "Action", cell: (a) => <code className="font-mono text-sm">{a.action}</code> },
        { head: "By", cell: (a) => <code className="font-mono text-sm whitespace-nowrap">{a.actor}</code> },
        { head: "Record", cell: (a) => <code className="font-mono text-sm whitespace-nowrap">{a.resource}</code> },
        { head: "Details", cell: (a) => Object.keys(a.detail).length ? <code className="font-mono text-sm whitespace-nowrap">{JSON.stringify(a.detail)}</code> : null },
      ]} />
    </>
  );
}

const SCOPES: [string, string, string][] = [
  ["chat", "Chat", "Talk to the assistant"],
  ["act_as", "On behalf of users", "For applications that name the user themselves"],
  ["agents:read", "Read assistants", ""],
  ["agents:write", "Change assistants", ""],
  ["knowledge:read", "Read knowledge bases", ""],
  ["knowledge:write", "Change knowledge bases", ""],
  ["flows:read", "Read flows", "Their state and calls, with personal data hidden"],
  ["flows:write", "Operate flows", "Record results, correct a state, let one go on"],
  ["admin", "Full access", "This console and every endpoint"],
];

export function KeysView() {
  const refresh = useRefresh();
  const list = usePages<ApiKey>("admin/api-keys");
  const [creating, setCreating] = useState(false);
  const [target, setTarget] = useState<{ key: ApiKey; what: "revoke" | "rotate" } | null>(null);
  const [made, setMade] = useState<ApiKeyCreated[]>([]); // kept until the page is left, whatever else is done here
  const now = list.dataUpdatedAt + 60_000; // a minute of difference between the clocks does not matter here
  const create = useMutation({ mutationFn: (body: object) => staff<ApiKeyCreated>("admin/api-keys", { method: "POST", body }), onSuccess: (key) => { setMade((old) => [key, ...old]); setCreating(false); return refresh(); } });
  const change = useMutation({
    mutationFn: ({ key, what }: { key: ApiKey; what: "revoke" | "rotate" }): Promise<ApiKeyCreated | undefined> =>
      what === "revoke" ? staff(`admin/api-keys/${key.id}`, { method: "DELETE" }) : staff(`admin/api-keys/${key.id}/rotate`, { method: "POST", body: { grace_seconds: 3600 } }),
    onSuccess: (key) => { if (key) setMade((old) => [key, ...old]); setTarget(null); return refresh(); },
  });
  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const until = String(form.get("until"));
    create.mutate({ name: String(form.get("name")).trim(), scopes: form.getAll("scope"), groups: groupsOf(form), expires_at: until ? new Date(`${until}T23:59:59`).toISOString() : null });
  };
  return (
    <>
      <PageTitle title="API keys" action={<Button look="primary" onClick={() => setCreating(true)}>Create key</Button>}>Applications and administrators connect with these keys.</PageTitle>
      {made.length ? <div className="mb-6 space-y-3">{made.map((k) => <OneTimeSecret key={k.id} label={`The key “${k.name}”`} value={k.key} />)}</div> : null}
      <PagedTable query={list} label="API keys" id={(k) => k.id} empty="No keys yet" columns={[
        { head: "Name", cell: (k) => <><span className="font-medium">{k.name}</span><code className="block font-mono text-sm text-muted">abk_{k.prefix}…</code></> },
        { head: "Permissions", cell: (k) => k.scopes.map((s) => SCOPES.find(([id]) => id === s)?.[1] ?? s).join(", "), className: "min-w-44" },
        { head: "Groups", cell: (k) => k.groups.join(", ") },
        { head: "Status", cell: (k) => state(k, now) },
        { head: "Created", cell: (k) => dateTime(k.created_at), className: "whitespace-nowrap" },
        { head: "Actions", cell: (k) => k.revoked_at && Date.parse(k.revoked_at) <= now ? null : <div className="flex gap-1">{k.revoked_at ? null : <Button look="quiet" className="px-2.5" onClick={() => setTarget({ key: k, what: "rotate" })}>Rotate</Button>}<Button look="quiet" className="px-2.5 text-bad" onClick={() => setTarget({ key: k, what: "revoke" })}>Revoke</Button></div> },
      ]} />
      <Dialog open={creating} onClose={() => { setCreating(false); create.reset(); }} title="Create an API key">
        <form className="space-y-4" onSubmit={submit}>
          <Input label="Name" name="name" required maxLength={200} hint="The person or application that uses the key" autoFocus />
          <fieldset><legend className="mb-1 font-semibold">Permissions</legend>{SCOPES.map(([id, label, hint]) => <Check key={id} name="scope" value={id} label={label} hint={hint} />)}</fieldset>
          <Input label="Groups" name="groups" hint="Decides which restricted assistants the key may use; * is all. Separated by commas." />
          <Input label="Valid until (optional)" name="until" type="date" />
          {create.isError ? <Failure error={create.error} /> : null}
          <div className="flex justify-end"><Button type="submit" look="primary" busy={create.isPending}>Create key</Button></div>
        </form>
      </Dialog>
      <Confirm open={!!target} onClose={() => { setTarget(null); change.reset(); }} busy={change.isPending} error={change.error} onConfirm={() => target && change.mutate(target)}
        title={target?.what === "rotate" ? "Rotate the key?" : "Revoke the key?"} action={target?.what === "rotate" ? "Rotate the key" : "Revoke the key"}>
        {target?.what === "rotate" ? `“${target.key.name}” gets a new key. The old one works for another hour.` : `Applications that use “${target?.key.name}” lose access at once.`}
      </Confirm>
    </>
  );
}
function state(k: ApiKey, now: number) {
  if (k.revoked_at) return Date.parse(k.revoked_at) > now ? <Badge tone="warn">Rotated, ends {dateTime(k.revoked_at)}</Badge> : <Badge tone="bad">Revoked</Badge>;
  if (k.expires_at) return Date.parse(k.expires_at) > now ? <Badge tone="good">Until {dateTime(k.expires_at)}</Badge> : <Badge tone="bad">Expired</Badge>;
  return <Badge tone="good">Valid</Badge>;
}

const EVENTS: [string, string][] = [["run.succeeded", "Answer completed"], ["run.interrupted", "Waiting for the user's approval"], ["run.failed", "Answer failed"], ["run.cancelled", "Answer stopped"], ["run.expired", "Approval expired"]];

export function WebhooksView() {
  const refresh = useRefresh();
  const list = usePages<Webhook>("webhooks");
  const [creating, setCreating] = useState(false);
  const [target, setTarget] = useState<Webhook | null>(null);
  const [made, setMade] = useState<WebhookCreated[]>([]);
  const create = useMutation({ mutationFn: (body: object) => staff<WebhookCreated>("webhooks", { method: "POST", body }), onSuccess: (hook) => { setMade((old) => [hook, ...old]); setCreating(false); return refresh(); } });
  const remove = useMutation({ mutationFn: (id: string) => staff(`webhooks/${id}`, { method: "DELETE" }), onSuccess: () => { setTarget(null); return refresh(); } });
  return (
    <>
      <PageTitle title="Webhooks" action={<Button look="primary" onClick={() => setCreating(true)}>Add webhook</Button>}>Events are sent, signed, to the address you choose.</PageTitle>
      {made.length ? <div className="mb-6 space-y-3">{made.map((w) => <OneTimeSecret key={w.id} label={`The signing secret of ${w.url}`} value={w.secret} />)}</div> : null}
      <PagedTable query={list} label="Webhooks" id={(w) => w.id} empty="No webhooks yet" columns={[
        { head: "Address", cell: (w) => w.url, className: "min-w-56 break-all" },
        { head: "Events", cell: (w) => w.events.map((e) => EVENTS.find(([id]) => id === e)?.[1] ?? e).join(", ") },
        { head: "Added", cell: (w) => dateTime(w.created_at), className: "whitespace-nowrap" },
        { head: "Actions", cell: (w) => <Button look="quiet" className="px-2.5 text-bad" onClick={() => setTarget(w)}>Delete</Button> },
      ]} />
      <Dialog open={creating} onClose={() => { setCreating(false); create.reset(); }} title="Add webhook">
        <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); const f = new FormData(e.currentTarget); create.mutate({ url: f.get("url"), events: f.getAll("event") }); }}>
          <Input label="Address" name="url" type="url" placeholder="https://" required autoFocus />
          <fieldset><legend className="mb-1 font-semibold">Events</legend>{EVENTS.map(([id, label]) => <Check key={id} name="event" value={id} label={label} />)}</fieldset>
          {create.isError ? <Failure error={create.error} /> : null}
          <div className="flex justify-end"><Button type="submit" look="primary" busy={create.isPending}>Add webhook</Button></div>
        </form>
      </Dialog>
      <Confirm open={!!target} onClose={() => { setTarget(null); remove.reset(); }} title="Delete the webhook?" action="Delete the webhook" busy={remove.isPending} error={remove.error} onConfirm={() => target && remove.mutate(target.id)}>Events are no longer sent to {target?.url}.</Confirm>
    </>
  );
}

const FEATURES: Record<string, string> = {
  hitl: "User approval", rag: "Knowledge bases", files: "Files",
  memory: "Memory", mcp: "MCP tools", openai_compat: "OpenAI-compatible endpoint", agui: "AG-UI endpoint", a2a: "A2A endpoint", mcp_server: "MCP endpoint", web_search: "Web search", playground: "Playground and recorded steps", harness_info: "Description of the installation", schedules: "Scheduled runs", guardrails: "Guardrails", pii_masking: "Masking of personal data", webhooks: "Webhooks", rate_limit: "Rate limit", langfuse: "Langfuse", live_config: "Live configuration", conversation_messages: "Messages between conversations", mlflow: "Prompts from MLflow", graph_flows: "Graph flows",
};
const BACKENDS: Record<string, string> = { queue: "Queue", eventbus: "Live events", vector: "Vector store", storage: "File storage" };

export function SystemView() {
  const info = useQuery({ queryKey: ["staff", "features"], queryFn: () => staff<FeatureInfo>("admin/features") });
  const tools = useQuery({ queryKey: ["staff", "tools"], queryFn: () => staff<{ data: Tool[] }>("admin/tools") });
  if (info.isError) return <Failure error={info.error} retry={() => info.refetch()} />;
  if (!info.data) return <Skeleton rows={10} />;
  return (
    <div className="space-y-10">
      <PageTitle title="System">The settings in use. To change them, edit deploy/config.yaml and restart the services.</PageTitle>
      <div className="grid gap-x-12 gap-y-10 lg:grid-cols-2">
        <section>
          <h2 className="mb-2 text-lg font-bold">Features</h2>
          <ul className="divide-y border-y">{Object.entries(info.data.features).map(([k, on]) => <li key={k} className="flex items-center justify-between gap-3 py-2">{FEATURES[k] ?? k}{on ? <Badge tone="good">On</Badge> : <Badge>Off</Badge>}</li>)}</ul>
        </section>
        <div className="space-y-10">
          <section>
            <h2 className="mb-2 text-lg font-bold">Connected systems</h2>
            <dl className="divide-y border-y">{Object.entries(info.data.backends).map(([k, v]) => <div key={k} className="flex justify-between gap-3 py-2"><dt>{BACKENDS[k] ?? k}</dt><dd className="font-medium">{v}</dd></div>)}</dl>
          </section>
          <section>
            <h2 className="mb-2 text-lg font-bold">Language models</h2>
            <dl className="divide-y border-y">{Object.entries(info.data.models).map(([k, m]) => <div key={k} className="flex justify-between gap-3 py-2"><dt>{k}</dt><dd className="font-medium">{m.provider} · {m.model}</dd></div>)}</dl>
          </section>
        </div>
      </div>
      <section>
        <h2 className="mb-3 text-lg font-bold">Tools assistants can use</h2>
        {tools.isError ? <Failure error={tools.error} /> : tools.data ? tools.data.data.length ? <Table label="Tools" rows={tools.data.data} id={(t) => t.name} columns={[
          { head: "Tool", cell: (t) => <code className="font-mono text-sm">{t.name}</code> },
          { head: "Description", cell: (t) => <span lang="en">{t.description}</span>, className: "min-w-72" },
          { head: "Effect", cell: (t) => t.writes ? <Badge tone="warn">Makes changes</Badge> : "Only reads", className: "whitespace-nowrap" },
          { head: "Approval", cell: (t) => t.requires_approval ? "The user approves" : t.writes ? <Badge tone="bad">Without approval</Badge> : "Not needed", className: "whitespace-nowrap" },
        ]} /> : <Empty title="No tools are on" /> : <Skeleton />}
      </section>
    </div>
  );
}
