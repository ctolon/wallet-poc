/** What an operator sees of a run besides its answer. The API sends these events only to them, and only with features.playground. */
export type TraceStep = {
  id: string;
  kind: "model" | "tool" | "guardrail" | "context";
  name: string;
  state: "running" | "done" | "failed";
  /** When the call began, by the clock of the server. */
  at?: number;
  seconds?: number;
  thought?: string;
  prompt?: { role: string; text: string }[];
  tokens?: [input: number, output: number];
  /** Estimated size of what the model received. */
  sent?: { system: number; conversation: number };
  /** What was added to the instructions; `of` is the size before it was cut to fit. */
  context?: ContextPart[];
  args?: Record<string, unknown>;
  result?: string;
  /** Why it failed, or what the guardrail stopped. */
  note?: string;
};

export type ContextPart = { name: string; tokens: number; of: number };
type Data = Record<string, unknown>;

function put(steps: TraceStep[], id: string, blank: Omit<TraceStep, "id" | "state">, change: (old: TraceStep) => Partial<TraceStep>): TraceStep[] {
  const old = steps.find((s) => s.id === id) ?? { id, state: "running" as const, ...blank };
  const now = { ...old, ...change(old) };
  return steps.some((s) => s.id === id) ? steps.map((s) => (s.id === id ? now : s)) : [...steps, now];
}

const PLACES: Record<string, string> = { input: "Guardrail on the question", tools: "Guardrail on a tool", output: "Guardrail on the answer" };

export function applyTrace(steps: TraceStep[], type: string, d: Data): TraceStep[] {
  const model = (change: (old: TraceStep) => Partial<TraceStep>) => put(steps, String(d.id), { kind: "model", name: String(d.model ?? "model") }, change);
  const tool = (change: (old: TraceStep) => Partial<TraceStep>) => put(steps, String(d.call_id), { kind: "tool", name: String(d.tool) }, change);
  switch (type) {
    case "trace.context": // assembled for the model call that follows
      return [...steps, { id: `context-${steps.length}`, kind: "context", name: "Context", state: "done", context: d.sources as ContextPart[] }];
    case "trace.model.started": {
      const last = steps.at(-1);
      const context = last?.kind === "context" ? last.context : undefined;
      if (context) steps = steps.slice(0, -1);
      return model(() => ({ name: String(d.model), prompt: d.prompt as TraceStep["prompt"], sent: d.tokens as TraceStep["sent"], context }));
    }
    case "trace.reasoning":
      return model((s) => ({ thought: (s.thought ?? "") + String(d.text) }));
    case "trace.model.completed":
      return model(() => ({ state: "done", seconds: Number(d.seconds), tokens: [Number(d.input_tokens), Number(d.output_tokens)] }));
    case "trace.model.failed":
      return model(() => ({ state: "failed", seconds: Number(d.seconds), note: String(d.error) }));
    case "trace.call":
      return tool(() => ({ args: d.args as Data, at: Number(d.at) }));
    case "trace.result":
      return tool((s) => ({ result: String(d.text), state: s.state === "running" ? "done" : s.state, seconds: s.at ? Number(d.at) - s.at : undefined }));
    case "tool.completed": // an ordinary event, which users get too: it only completes what is known
      return steps.map((s) => (s.id === d.call_id ? { ...s, state: d.status === "error" ? "failed" : "done" } : s));
    case "trace.guardrail":
      return [...steps, { id: `guardrail-${steps.length}`, kind: "guardrail", name: PLACES[String(d.place)] ?? "Guardrail", state: /refused|stopped/.test(String(d.text)) ? "failed" : "done", note: [d.rule, d.text].filter(Boolean).join(": ") }];
    default:
      return steps;
  }
}

export type Passage = { source?: string; title?: string; document_id?: string; text: string; score?: number };

/** The passages in the result of a search, or null when it is something else. */
export function passages(result: string): Passage[] | null {
  try {
    const value: unknown = JSON.parse(result);
    return Array.isArray(value) && value.length > 0 && value.every((x) => typeof x?.text === "string") ? (value as Passage[]) : null;
  } catch {
    return null;
  }
}
