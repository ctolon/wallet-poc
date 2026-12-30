import type { Approval, RunStatus, Source } from "./types";
import type { ServerEvent } from "./sse";
import { applyTrace, type TraceStep } from "./trace";

export type Step = { id: string; tool: string; state: "running" | "done" | "failed" };
/** A run while it is followed. */
export type Live = {
  runId: string;
  lastEventId: string | null;
  status: RunStatus;
  text: string;
  steps: Step[];
  sources: Source[];
  approvals: Approval[];
  error: string | null;
  /** Only operators get it. */
  trace: TraceStep[];
};

export const startLive = (runId: string, status: RunStatus = "queued"): Live => ({
  runId, status, lastEventId: null, text: "", steps: [], sources: [], approvals: [], error: null, trace: [],
});

export const isWorking = (s: RunStatus) => s === "queued" || s === "running";
export const isFinal = (s: RunStatus) => !isWorking(s) && s !== "interrupted";

export function applyEvent(live: Live, event: ServerEvent): Live {
  const next = { ...live, lastEventId: event.id ?? live.lastEventId, trace: applyTrace(live.trace, event.type, event.data) };
  const d = event.data;
  switch (event.type) {
    case "run.started": // also after a decision, and when another worker takes over: the text starts again
      return { ...next, status: "running", text: "", approvals: [] };
    case "message.delta":
      return { ...next, text: next.text + String(d.text ?? "") };
    case "tool.started": {
      const id = String(d.call_id);
      const steps = next.steps.filter((s) => s.id !== id);
      return { ...next, steps: [...steps, { id, tool: String(d.tool), state: "running" }] };
    }
    case "tool.completed": {
      const state = d.status === "error" ? "failed" : "done";
      return { ...next, steps: next.steps.map((s) => (s.id === d.call_id ? { ...s, state } : s)) };
    }
    case "sources": {
      const known = new Set(next.sources.map((s) => s.document_id + s.text));
      const added = (d.sources as Source[]).filter((s) => !known.has(s.document_id + s.text));
      return { ...next, sources: [...next.sources, ...added] };
    }
    case "run.interrupted":
      return { ...next, status: "interrupted", approvals: d.approvals as Approval[] };
    case "run.succeeded":
    case "run.failed":
    case "run.cancelled":
    case "run.expired": {
      const status = event.type.slice(4) as RunStatus;
      const error = (d.error as { code?: string } | null)?.code ?? null;
      const text = typeof d.output === "string" && d.output ? d.output : next.text;
      return { ...next, status, text, error, approvals: [] };
    }
    default:
      return next;
  }
}
