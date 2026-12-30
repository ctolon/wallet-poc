"use client";

import { useQuery } from "@tanstack/react-query";
import { Brain, Layers, ShieldAlert, Wrench } from "lucide-react";
import { useState, type ReactNode } from "react";
import { follow, type Area } from "@/lib/api";
import { startLive } from "@/lib/live";
import { passages, type ContextPart, type TraceStep } from "@/lib/trace";
import { Failure, Skeleton } from "./ui";

const ICON = { model: Brain, tool: Wrench, guardrail: ShieldAlert, context: Layers };
const SHELLS = ["execute", "run_command"];

const took = (s: number) => (s < 1 ? `${Math.round(s * 1000)} ms` : `${s.toFixed(1)} s`);
const json = (value: unknown) => JSON.stringify(value, null, 2);
const pretty = (text: string) => { try { return json(JSON.parse(text)); } catch { return text; } };

const Part = ({ title, children }: { title: string; children: ReactNode }) => <div><h3 className="mb-1 text-sm font-semibold text-muted">{title}</h3>{children}</div>;
const Text = ({ label, wrap = true, children }: { label: string; wrap?: boolean; children: ReactNode }) => <pre tabIndex={0} role="region" aria-label={label} className={`max-h-72 overflow-auto rounded-lg bg-panel p-3 font-mono text-sm ${wrap ? "wrap-anywhere whitespace-pre-wrap" : ""}`}>{children}</pre>;

const count = (n: number) => n.toLocaleString("en");
const parts = (context: ContextPart[] = []) => context.map((c) => `${c.name} ${count(c.tokens)}${c.of > c.tokens ? ` of ${count(c.of)}` : ""}`).join(", ");

function gist(s: TraceStep): string {
  if (s.kind === "model") return s.note ?? (s.tokens ? `${s.tokens[0].toLocaleString("en")} tokens in, ${s.tokens[1].toLocaleString("en")} out` : "");
  if (s.kind === "guardrail") return s.note ?? "";
  if (s.kind === "context") return parts(s.context);
  return Object.values(s.args ?? {}).map((v) => (typeof v === "string" ? v : JSON.stringify(v))).join(", ").slice(0, 200);
}

function Inside({ step: s }: { step: TraceStep }) {
  if (s.kind === "guardrail") return <p>{s.note}</p>;
  if (s.kind === "context") return <p>Added to the instructions, in tokens: {parts(s.context)}</p>;
  if (s.kind === "model")
    return (
      <>
        {s.thought ? <Part title="Reasoning"><p className="max-w-[68ch] wrap-anywhere whitespace-pre-wrap">{s.thought}</p></Part> : null}
        {s.sent ? <p className="text-sm text-muted">About {count(s.sent.system)} tokens of instructions and {count(s.sent.conversation)} of conversation{s.context?.length ? `. Added to the instructions: ${parts(s.context)}` : ""}</p> : null}
        {s.prompt?.length ? <details><summary className="min-h-8 text-sm text-muted">What the model received: {s.prompt.length} {s.prompt.length === 1 ? "message" : "messages"}</summary><div className="mt-2 space-y-3">{s.prompt.map((m, i) => <Part key={i} title={m.role}><Text label={`Message ${i + 1}`}>{m.text}</Text></Part>)}</div></details> : null}
      </>
    );
  if (SHELLS.includes(s.name)) return <Text label="Terminal" wrap={false}><span className="font-semibold text-brand">$ {String(s.args?.command ?? "")}</span>{"\n"}{s.result}</Text>;
  const found = s.result ? passages(s.result) : null;
  return (
    <>
      {s.args && Object.keys(s.args).length ? <Part title="Arguments"><Text label="Arguments">{json(s.args)}</Text></Part> : null}
      {found ? (
        <Part title={`Found: ${found.length} ${found.length === 1 ? "passage" : "passages"}`}>
          <ol className="divide-y rounded-lg border">{found.map((p, i) => <li key={i} className="px-3 py-2.5"><p className="flex justify-between gap-3 font-semibold"><span className="wrap-anywhere">{p.source ?? p.title ?? p.document_id}</span>{p.score === undefined ? null : <span className="font-normal text-muted tabular-nums">score {p.score.toFixed(2)}</span>}</p><p className="mt-0.5 text-sm wrap-anywhere whitespace-pre-line">{p.text}</p></li>)}</ol>
        </Part>
      ) : s.result === undefined ? null : <Part title="Result"><Text label="Result">{pretty(s.result) || "(empty)"}</Text></Part>}
    </>
  );
}

/** Reasoning, tool calls with their results, retrieved passages and terminal output, in the order they happened. */
export function Trace({ steps }: { steps: TraceStep[] }) {
  return (
    <ol aria-label="Steps of the run" className="space-y-1.5">
      {steps.map((s) => {
        const Icon = ICON[s.kind];
        const said = gist(s);
        const open = !!s.thought || s.kind === "tool"; // what one switched the view on for; everything else opens with a click
        return (
          <li key={s.id}>
            <details open={open} className="rounded-lg border bg-raised">
              <summary className="flex min-h-10 items-center gap-2 rounded-lg px-3 hover:bg-hover">
                <Icon className={`size-4 shrink-0 ${s.state === "failed" ? "text-bad" : "text-muted"}`} aria-hidden />
                <span className="max-w-[60%] shrink-0 truncate font-medium">{s.name}</span>
                <span className="min-w-0 flex-1 truncate text-sm text-muted">{said}</span>
                {s.state === "failed" ? <span className="text-sm font-medium text-bad">{s.kind === "guardrail" ? "stopped" : "failed"}</span> : null}
                {s.state === "running" ? <span className="animate-caret mx-1 size-2 shrink-0 rounded-full bg-brand" role="img" aria-label="running" /> : s.seconds === undefined ? null : <span className="shrink-0 text-sm text-muted tabular-nums">{took(s.seconds)}</span>}
              </summary>
              <div className="space-y-3 border-t p-3"><Inside step={s} /></div>
            </details>
          </li>
        );
      })}
    </ol>
  );
}

/** The steps of an answer that is finished: its events are read again when someone asks for them. */
export function PastTrace({ area, runId, open: atOnce = false }: { area: Area; runId: string; open?: boolean }) {
  const [open, setOpen] = useState(atOnce);
  const run = useQuery({ queryKey: [area, "trace", runId], enabled: open, staleTime: Infinity, queryFn: ({ signal }) => follow(area, startLive(runId), () => {}, signal) });
  return (
    <details open={atOnce} className="mt-3" onToggle={(e) => { if (e.target === e.currentTarget) setOpen(e.currentTarget.open); }}>
      <summary className="inline-flex min-h-8 items-center text-sm font-medium text-brand underline underline-offset-4">Steps of this answer</summary>
      <div className="mt-2">
        {run.isError ? <Failure error={run.error} retry={() => run.refetch()} /> : !run.data ? <Skeleton rows={3} /> : run.data.trace.length ? <Trace steps={run.data.trace} /> : (
          <p className="text-muted">Nothing was recorded. Steps are kept for a while, and only when the feature “debug” is on.</p>
        )}
      </div>
    </details>
  );
}
