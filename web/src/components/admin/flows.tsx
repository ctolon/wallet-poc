"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState, type FormEvent, type ReactNode } from "react";
import { dateTime } from "@/lib/format";
import type { Flow, FlowChanged, FlowDetail, FlowProposal, FlowStateAt } from "@/lib/types";
import { Badge, Button, Failure, Input, Notice, PageTitle, Select, Skeleton, TextArea, type Tone } from "../ui";
import { PagedTable, staff, usePages } from "./data";

const STATUS: Record<Flow["status"], [label: string, tone: Tone]> = {
  held: ["Needs an operator", "bad"], waiting: ["Waits for the user", "warn"], running: ["Running", "neutral"],
  completed: ["Completed", "good"], failed: ["Failed", "neutral"], cancelled: ["Given up", "neutral"],
};
const REASON: Record<string, string> = {
  outcome_unknown: "The other system did not confirm a call. It may have been applied.",
  arguments_changed: "A step ran again and asked for something else than the first time.",
  action_unresolved: "An earlier call with the same target has no confirmed result.",
  run_failed: "The run ended while a call had no result.",
};
const CALL: Record<string, string> = { succeeded: "Done", failed: "Refused", unknown: "Result unknown", pending: "No answer yet", waiting: "Waits for the user" };

export function FlowsView() {
  const [status, setStatus] = useState("held");
  const list = usePages<Flow>(`flows${status && `?status=${status}`}`);
  return (
    <>
      <PageTitle title="Flows" action={<div className="w-52"><Select label="Status" value={status} onChange={(e) => setStatus(e.target.value)}><option value="">All</option>{Object.entries(STATUS).map(([id, [label]]) => <option key={id} value={id}>{label}</option>)}</Select></div>}>
        Processes with fixed steps. One that needs an operator sends nothing until you have found out what happened.
      </PageTitle>
      <PagedTable query={list} label="Flows" id={(f) => f.id} empty={status === "held" ? "No flow needs an operator" : "No flow with this status"} columns={[
        { head: "Flow", cell: (f) => <Link href={`/admin/flows/${f.id}`} className="font-semibold text-brand underline underline-offset-4">{f.name}</Link> },
        { head: "Status", cell: (f) => <Badge tone={STATUS[f.status][1]}>{STATUS[f.status][0]}</Badge> },
        { head: "Reason", cell: (f) => f.status === "held" && f.reason ? REASON[f.reason] ?? f.reason : null, className: "min-w-64" },
        { head: "Last change", cell: (f) => dateTime(f.updated_at), className: "whitespace-nowrap" },
      ]} />
    </>
  );
}

export function FlowView({ id }: { id: string }) {
  const client = useQueryClient();
  const [said, setSaid] = useState("");
  const flow = useQuery({ queryKey: ["staff", "flow", id], queryFn: () => staff<FlowDetail>(`flows/${id}`) });
  const act = useMutation({
    mutationFn: ({ path, json }: { path: string; json?: unknown }) => staff<FlowChanged | undefined>(`flows/${path}`, { method: "POST", body: json }),
    onSuccess: (done) => {
      setSaid(done?.run_id ? "The flow goes on. The user is asked again for whatever still needs an approval." : done?.proposal ? "Saved as a proposal. Another operator has to approve it." : "Saved.");
      return client.invalidateQueries({ queryKey: ["staff"] });
    },
  });
  if (flow.isPending) return <Skeleton rows={8} />;
  if (flow.isError) return <Failure error={flow.error} retry={() => flow.refetch()} />;
  const f = flow.data;
  const post = (path: string, json?: unknown) => { setSaid(""); act.mutate({ path, json }); };
  const held = f.status === "held";
  return (
    <div className="max-w-3xl space-y-8">
      <div>
        <PageTitle title={f.name} action={<Badge tone={STATUS[f.status][1]}>{STATUS[f.status][0]}</Badge>}>{held && f.reason ? REASON[f.reason] ?? f.reason : null}</PageTitle>
        <p className="-mt-3 text-sm text-muted">Started {dateTime(f.created_at)}. Conversation <code className="font-mono wrap-anywhere">{f.thread_id}</code></p>
      </div>
      {act.isError || said ? <div className="sticky top-2 z-10">{act.isError ? <Failure error={act.error} /> : <Notice tone="good">{said}</Notice>}</div> : null}
      {f.proposals.length ? <Part title="Proposals">{f.proposals.map((p) => <Proposal key={p.id} proposal={p} busy={act.isPending} decide={(what) => post(`proposals/${p.id}/${what}`)} />)}</Part> : null}
      <Part title="Calls to other systems">
        {f.actions.length ? f.actions.map((a) => {
          const open = f.unresolved.find((u) => u.call === a.call || a.call.startsWith(`${u.call}~`) && u.why === "arguments_changed");
          return (
            <div key={a.call} className="space-y-3 rounded-xl border p-4">
              <p className="flex flex-wrap items-center gap-2"><code className="font-mono text-sm">{a.tool}</code><Badge tone={a.status === "succeeded" ? "good" : a.status === "unknown" || a.status === "pending" ? "bad" : "neutral"}>{CALL[a.status] ?? a.status}</Badge><span className="text-sm text-muted">{dateTime(a.created_at)}</span></p>
              {a.status === "succeeded" ? <p className="text-sm text-muted">It is not sent again.</p> : null}
              {a.result ? <Json value={a.result} /> : null}
              {held && open ? <Settle changed={a.changed} open={a.status === "unknown" || a.status === "pending"} busy={act.isPending} onSettle={(json) => post(`${id}/actions/${encodeURIComponent(a.call)}/settle`, json)} /> : null}
            </div>
          );
        }) : <p className="text-muted">None yet.</p>}
      </Part>
      <Part title="State"><Json value={f.state} /></Part>
      {held && f.editable.length ? <Part title="Correct a field"><Edit fields={f.editable} state={f.state} busy={act.isPending} onEdit={(json) => post(`${id}/edit`, json)} /></Part> : null}
      {held ? (
        <Part title="Continue">
          {f.unresolved.length ? <Notice tone="warn">Settle the open calls first.</Notice> : null}
          <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); const way = (e.nativeEvent as SubmitEvent).submitter?.getAttribute("value"); post(`${id}/${way}`, { reason: new FormData(e.currentTarget).get("reason") }); }}>
            <Input label="Reason" name="reason" required maxLength={2000} hint="For the audit log" />
            <div className="flex flex-wrap justify-end gap-2">
              <Button type="submit" value="close" busy={act.isPending} disabled={f.actions.some((a) => a.status === "unknown" || a.status === "pending")}>Give up</Button>
              <Button type="submit" value="resume" look="primary" busy={act.isPending} disabled={!!f.unresolved.length}>Let it go on</Button>
            </div>
          </form>
        </Part>
      ) : null}
      {f.engine === "langgraph" ? <History id={id} /> : null}
      <Part title="Steps"><ol className="space-y-1">{f.steps.map((s, i) => <li key={i} className="flex justify-between gap-4"><span>{s.step}</span><span className="text-sm whitespace-nowrap text-muted">{dateTime(s.at)}</span></li>)}</ol></Part>
    </div>
  );
}

/** The state before each step. Loaded when it is opened, because every look is in the audit log. */
function History({ id }: { id: string }) {
  const [open, setOpen] = useState(false);
  const list = useQuery({ queryKey: ["staff", "flow", id, "history"], queryFn: () => staff<{ data: FlowStateAt[] }>(`flows/${id}/history`).then((x) => x.data), enabled: open });
  return (
    <details onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary className="cursor-pointer text-lg font-bold">State before each step</summary>
      <div className="mt-3 space-y-4">
        {list.isError ? <Failure error={list.error} retry={() => list.refetch()} /> : open && list.isPending ? <Skeleton /> : null}
        {list.data?.map((s, i) => <div key={i} className="space-y-1"><p className="font-semibold">{s.next.join(", ") || "End"} <span className="text-sm font-normal text-muted">{dateTime(s.at)}</span></p><Json value={s.state} /></div>)}
      </div>
    </details>
  );
}
function Part({ title, children }: { title: string; children: ReactNode }) {
  return <section className="space-y-3"><h2 className="text-lg font-bold">{title}</h2>{children}</section>;
}
function Json({ value }: { value: unknown }) {
  return <pre tabIndex={0} className="max-h-72 overflow-auto rounded-lg bg-panel p-3 font-mono text-sm">{JSON.stringify(value, null, 2)}</pre>;
}

function Settle({ open, changed, busy, onSettle }: { open: boolean; changed: boolean; busy: boolean; onSettle: (json: unknown) => void }) {
  const [wrong, setWrong] = useState("");
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const text = String(form.get("result") ?? "").trim();
    const result = text ? parsed(text) : undefined;
    if (text && !isObject(result)) return setWrong("This is not a valid JSON object.");
    setWrong("");
    onSettle({ status: form.get("status"), note: form.get("note"), ...(text ? { result } : {}) });
  }
  return (
    <form className="space-y-3 border-t pt-3" onSubmit={submit}>
      <Select label="What the other system says" name="status" required defaultValue="">
        <option value="" disabled>Choose</option>
        {open ? <><option value="succeeded">It was applied</option><option value="failed">It was not applied</option></> : null}
        {changed && !open ? <option value="accept">The first result counts</option> : null}
      </Select>
      <Input label="How you know" name="note" required maxLength={2000} hint="Such as the reference in the other system" />
      {open ? <TextArea label="Its answer (JSON, optional)" name="result" rows={3} error={wrong} hint="The next step goes on with it" className="font-mono text-sm" /> : null}
      <div className="flex justify-end"><Button type="submit" busy={busy}>Record the result</Button></div>
    </form>
  );
}

function Edit({ fields, state, busy, onEdit }: { fields: string[]; state: Record<string, unknown>; busy: boolean; onEdit: (json: unknown) => void }) {
  return (
    <form className="space-y-3" onSubmit={(e) => {
      e.preventDefault();
      const form = new FormData(e.currentTarget);
      const field = String(form.get("field")), text = String(form.get("value"));
      const value = parsed(text);
      onEdit({ values: { [field]: typeof state[field] === "string" || value === undefined ? text : value }, reason: form.get("reason") });
    }}>
      <Select label="Field" name="field">{fields.map((x) => <option key={x}>{x}</option>)}</Select>
      <TextArea label="New value" name="value" rows={2} required />
      <Input label="Reason" name="reason" required maxLength={2000} hint="The user is asked again for what they have approved" />
      <div className="flex justify-end"><Button type="submit" busy={busy}>Correct the field</Button></div>
    </form>
  );
}

function Proposal({ proposal, busy, decide }: { proposal: FlowProposal; busy: boolean; decide: (what: "approve" | "reject") => void }) {
  return (
    <div className="space-y-3 rounded-xl border p-4">
      <p><span className="font-semibold">{proposal.kind === "edit" ? "Correct the state" : "Let it go on"}</span> <span className="text-sm text-muted">{dateTime(proposal.created_at)}</span></p>
      <Json value={proposal.data} />
      <div className="flex flex-wrap justify-end gap-2">
        <Button busy={busy} onClick={() => decide("reject")}>Reject</Button>
        <Button look="primary" busy={busy} onClick={() => decide("approve")}>Approve</Button>
      </div>
    </div>
  );
}

function parsed(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return undefined;
  }
}
const isObject = (value: unknown) => typeof value === "object" && value !== null && !Array.isArray(value);
