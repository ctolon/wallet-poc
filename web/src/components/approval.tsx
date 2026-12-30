"use client";

import { useEffect, useState } from "react";
import { countdown } from "@/lib/format";
import { describe } from "@/lib/tools";
import type { Approval } from "@/lib/types";
import { KeyForm } from "./connections";
import { FormFields, type Form } from "./form-fields";
import { Button, Notice } from "./ui";

export type Decision = { approval_id: string; type: "approve" | "reject" | "answer"; message?: string };

export function Approvals({ approvals, onDecide, busy }: { approvals: Approval[]; onDecide: (d: Decision[]) => void; busy: boolean }) {
  const [chosen, setChosen] = useState<Record<string, Omit<Decision, "approval_id">>>({});
  const [now, setNow] = useState(() => Date.now());
  // A second card may take the place of the first one: a click meant for that one must not answer this one.
  const [fresh, setFresh] = useState(true);
  useEffect(() => {
    const timer = setTimeout(() => setFresh(false), 500);
    return () => clearTimeout(timer);
  }, []);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  const decide = (id: string, type: Decision["type"], message?: string) => {
    const next = { ...chosen, [id]: { type, message } };
    setChosen(next);
    // The run only continues once every question has been answered.
    if (approvals.every((a) => next[a.id])) onDecide(approvals.map((a) => ({ approval_id: a.id, ...next[a.id]! })));
  };
  return (
    <div className="space-y-4">
      {approvals.length > 1 ? <p className="font-medium">{approvals.length} answers are needed from you. It goes on once you have given all of them.</p> : null}
      {approvals.map((a) => {
        if (a.tool === "ask_user") return <Question key={a.id} approval={a} given={chosen[a.id]} busy={busy} onAnswer={(text) => (text === null ? decide(a.id, "reject") : decide(a.id, "answer", text))} />;
        const d = describe(a.tool, a.args);
        const left = Date.parse(a.expires_at) - now;
        return (
          <section key={a.id} aria-label={d.title} className="animate-slip max-w-md rounded-2xl border bg-raised shadow-card">
            <div className="px-5 pt-4 pb-5">
              <div className="flex items-baseline justify-between gap-3">
                <h2 className="font-semibold">{d.title}</h2>
                <span className={`text-sm tabular-nums ${left < 60_000 ? "font-semibold text-warn" : "text-muted"}`}>{left > 0 ? `${countdown(left)} left` : "Expired"}</span>
              </div>
              {d.rows.length ? <dl className="mt-4 space-y-2.5">
                {d.rows.map(([k, v]) => (
                  <div key={k} className="grid grid-cols-[7.5rem_1fr] gap-3">
                    <dt className="text-muted">{k}</dt><dd className="max-h-60 overflow-y-auto font-medium wrap-anywhere whitespace-pre-wrap">{v}</dd>
                  </div>
                ))}
              </dl> : null}
            </div>
            <div className="relative border-t border-dashed border-control/70 before:absolute before:top-0 before:-left-px before:h-4 before:w-2 before:-translate-y-1/2 before:rounded-r-full before:border before:border-l-0 before:bg-bg after:absolute after:top-0 after:-right-px after:h-4 after:w-2 after:-translate-y-1/2 after:rounded-l-full after:border after:border-r-0 after:bg-bg" />
            <div className="space-y-3 px-5 pt-4 pb-5">
              {left > 0 ? (
                <>
                  <p className="text-sm text-muted">{d.note ?? "Check the details. What you approve is done at once and cannot be undone here."}</p>
                  <div className="flex flex-wrap gap-2">
                    {a.allowed_decisions.includes("approve") ? <Button look="primary" aria-pressed={approvals.length > 1 ? chosen[a.id]?.type === "approve" : undefined} busy={busy && chosen[a.id]?.type === "approve"} disabled={busy || fresh} onClick={() => decide(a.id, "approve")} className="flex-1 aria-pressed:ring-2 aria-pressed:ring-brand aria-pressed:ring-offset-2 aria-pressed:ring-offset-raised">{d.approve}</Button> : null}
                    <Button aria-pressed={approvals.length > 1 ? chosen[a.id]?.type === "reject" : undefined} busy={busy && chosen[a.id]?.type === "reject"} disabled={busy} onClick={() => decide(a.id, "reject")} className="aria-pressed:border-bad aria-pressed:bg-bad-bg">Reject</Button>
                  </div>
                </>
              ) : (
                <Notice>Time is up. Checking what became of it.</Notice>
              )}
            </div>
          </section>
        );
      })}
    </div>
  );
}

/** A question of the assistant: one of its suggestions, or the user's own words. `null` skips it. */
function Question({ approval, given, busy, onAnswer }: { approval: Approval; given?: Omit<Decision, "approval_id">; busy: boolean; onAnswer: (text: string | null) => void }) {
  const [text, setText] = useState("");
  const { question, options, form, url, connect } = approval.args as { question?: unknown; options?: unknown; form?: Form; url?: string; connect?: string };
  const page = typeof url === "string" && /^https?:\/\//.test(url) ? url : null;
  const fixed = Boolean(page || connect || form?.properties);
  const title = typeof question === "string" ? question : "I have a question";
  const choices = Array.isArray(options) ? options.filter((x): x is string => typeof x === "string") : [];
  return (
    <section aria-label={title} className="animate-slip max-w-md space-y-3 rounded-2xl border bg-raised px-5 pt-4 pb-5 shadow-card">
      <h2 className="font-semibold wrap-anywhere">{title}</h2>
      {page ? <a href={page} target="_blank" rel="noopener noreferrer" className="block font-medium wrap-anywhere text-brand underline">{page}</a> : null}
      {connect && !page ? <KeyForm name={connect} onSaved={() => onAnswer("Done")} /> : null}
      {form?.properties ? <FormFields form={form} busy={busy} onSend={onAnswer} onSkip={() => onAnswer(null)} /> : null}
      {choices.length && !form?.properties ? (
        <div className="flex flex-wrap gap-2">
          {choices.map((x) => <Button key={x} aria-pressed={given?.message === x} disabled={busy} onClick={() => onAnswer(x)} className="aria-pressed:ring-2 aria-pressed:ring-brand">{x}</Button>)}
        </div>
      ) : null}
      {fixed ? null : <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); if (text.trim()) onAnswer(text.trim()); }}>
        <input aria-label="Your answer" placeholder="Your answer" value={text} maxLength={4000} disabled={busy} onChange={(e) => setText(e.target.value)} className="min-w-0 flex-1 rounded-lg border border-control bg-bg px-3 py-2" />
        <Button look="primary" type="submit" busy={busy && given?.type === "answer"} disabled={busy || !text.trim()}>Answer</Button>
        <Button type="button" disabled={busy} onClick={() => onAnswer(null)}>Skip</Button>
      </form>}
      {fixed && !form?.properties ? <Button disabled={busy} onClick={() => onAnswer(null)}>Not now</Button> : null}
    </section>
  );
}
