"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Download, FileText, GitBranch, Pencil, Square, ThumbsDown, ThumbsUp, Volume2, X } from "lucide-react";
import { useRouter } from "next/navigation";
import { memo, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { api, ApiError, BASE, follow, raw, type Area } from "@/lib/api";
import { isFinal, isWorking, startLive, type Live } from "@/lib/live";
import { useDebug } from "@/lib/debug";
import { imageUrl, spoken, useCapabilities } from "@/lib/media";
import { stepLabel } from "@/lib/tools";
import type { Agent, Artifact, ImageInfo, Message, Page, Run, RunSummary, Source, Thread } from "@/lib/types";
import { Approvals, type Decision } from "./approval";
import { Composer, type Draft } from "./composer";
import { PastTrace, Trace } from "./trace";
import { Button, Dialog, Failure, IconButton, Notice, Select, Skeleton, TextArea } from "./ui";

const EXAMPLES = ["What is my balance?", "What did I spend my money on this month?", "Show my last ten transactions", "Freeze one of my cards"];

const ENDED: Record<string, string> = {
  cancelled: "The answer was stopped. An action that had started is completed; you can ask about its result.",
  expired: "The time to approve is over. What you did not approve was not done.",
  failed: "The answer failed. If you asked for an action, ask about its result before you send it again.",
};

/** `tried`: staff try this assistant and see how it gets to its answers. */
export function Chat({ threadId, name, tried }: { threadId?: string; name?: string; tried?: Pick<Agent, "id" | "name"> }) {
  const area: Area = tried ? "staff" : "user";
  const Main = tried ? "div" : "main"; // the administration has its own
  const home = tried ? `/admin/assistants/${tried.id}/try` : "/chat";
  const debug = useDebug(area).on;
  const steps = !!tried || debug;
  const router = useRouter();
  const client = useQueryClient();
  const [live, setLive] = useState<Live | null>(null);
  const [asked, setAsked] = useState<Draft | null>(null);
  const [problem, setProblem] = useState<unknown>(null);
  const [deciding, setDeciding] = useState(false);
  const [agent, setAgent] = useState("");
  const watching = useRef<AbortController | null>(null);

  const agents = useQuery({ queryKey: ["agents"], queryFn: () => api<Page<Agent>>("user", "agents?limit=50"), enabled: !threadId && !tried, staleTime: 300_000 });
  const messages = useQuery({ queryKey: ["messages", threadId], enabled: !!threadId, queryFn: () => api<{ data: Message[] }>(area, `threads/${threadId}/messages`) });
  const runs = useQuery({ queryKey: ["runs", threadId], enabled: !!threadId, queryFn: () => api<Page<RunSummary>>(area, `runs?thread_id=${threadId}&limit=100`) });

  const watch = useCallback(async (start: Live) => {
    watching.current?.abort();
    const control = (watching.current = new AbortController());
    setLive(start);
    try {
      const end = await follow(area, start, (l) => { if (!control.signal.aborted) setLive(l); }, control.signal);
      if (control.signal.aborted || !isFinal(end.status)) return;
      await Promise.all([client.invalidateQueries({ queryKey: ["messages", threadId] }), client.invalidateQueries({ queryKey: ["runs", threadId] })]);
      void client.invalidateQueries({ queryKey: ["threads"] });
      if (!control.signal.aborted) { setLive(null); setAsked(null); }
    } catch (error) {
      if (!control.signal.aborted) setProblem(error);
    }
  }, [client, threadId, area]);

  // A conversation can be opened while its run is still going, here or on another device.
  const latest = runs.data?.data[0];
  const followed = useRef<string | null>(null);
  useEffect(() => {
    if (!latest || isFinal(latest.status) || followed.current === latest.id) return;
    followed.current = latest.id;
    void watch(startLive(latest.id, latest.status));
  }, [latest, watch]);
  useEffect(() => () => { watching.current?.abort(); followed.current = null; }, []);

  // The question may be answered in another tab, or expire: this card must never outlive it.
  const waitingFor = live?.status === "interrupted" ? live.runId : null;
  useEffect(() => {
    if (!waitingFor) return;
    let over = false;
    const look = async () => {
      const run = await api<Run>(area, `runs/${waitingFor}`).catch(() => null);
      if (!over && run && run.status !== "interrupted") { over = true; void watch(startLive(run.id, run.status)); }
    };
    const timer = setInterval(look, 3000);
    window.addEventListener("focus", look);
    return () => { over = true; clearInterval(timer); window.removeEventListener("focus", look); };
  }, [waitingFor, watch, area]);

  const sending = useRef(false);
  const attempt = useRef({ input: "", key: "" });

  const send = async (draft: Draft): Promise<boolean> => {
    const input = draft.images.length ? [{ role: "user", content: draft.text, images: draft.images.map((i) => i.id) }] : draft.text;
    const same = JSON.stringify(input);
    if (sending.current) return false;
    sending.current = true;
    // The same text sent again after a lost reply is the same request, not a second one.
    if (attempt.current.input !== same) attempt.current = { input: same, key: crypto.randomUUID() };
    setProblem(null);
    if (threadId) setAsked(draft);
    try {
      const target = tried ? tried.id : threadId ? (runs.data?.data[0]?.agent_id ?? "assistant") : agent || agents.data?.data.find((a) => a.slug === "assistant")?.slug || agents.data?.data[0]?.slug || "assistant";
      const run = await api<Run>(area, `agents/${target}/runs`, {
        method: "POST", body: { input, ...(threadId ? { thread_id: threadId } : {}) }, headers: { "Idempotency-Key": attempt.current.key },
      });
      attempt.current = { input: "", key: "" };
      const mine: Message = { id: run.id, role: "user", content: draft.text, run_id: run.id, images: draft.images };
      if (threadId) {
        followed.current = run.id;
        client.setQueryData<Page<RunSummary>>(["runs", threadId], (old) => ({ next_cursor: null, ...old, data: [run, ...(old?.data.filter((r) => r.id !== run.id) ?? [])] }));
        client.setQueryData<{ data: Message[] }>(["messages", threadId], (old) => ({ data: [...(old?.data.filter((m) => m.run_id !== run.id) ?? []), mine] }));
        void watch(startLive(run.id, run.status));
      } else {
        client.setQueryData(["messages", run.thread_id], { data: [mine] });
        client.setQueryData(["runs", run.thread_id], { data: [run], next_cursor: null });
        void client.invalidateQueries({ queryKey: ["threads"] });
        router.push(`${home}/${run.thread_id}`);
      }
      return true;
    } catch (error) {
      setProblem(error);
      setAsked(null);
      // It may have arrived all the same; then the conversation shows it.
      if (threadId) void client.invalidateQueries({ queryKey: ["runs", threadId] });
      return false;
    } finally {
      sending.current = false;
    }
  };
  const decide = async (decisions: Decision[]) => {
    if (!live) return;
    setDeciding(true);
    setProblem(null);
    try {
      await api(area, `runs/${live.runId}/resume`, { method: "POST", body: { decisions, mode: "async" } });
      void watch({ ...live, status: "queued", approvals: [], steps: [] });
    } catch (error) {
      setProblem(error);
      // Answered elsewhere or expired meanwhile: show what is true now.
      if (error instanceof ApiError && error.status < 500 && error.status > 0) void watch(startLive(live.runId));
    } finally {
      setDeciding(false);
    }
  };
  const stop = () => live && api(area, `runs/${live.runId}/cancel`, { method: "POST" }).catch(setProblem);

  const all = messages.data?.data ?? [];
  const shown = all.filter((m) => (m.content || m.images?.length) && (!live || m.run_id !== live.runId));
  const first = live ? all.find((m) => m.run_id === live.runId && m.role === "user") : undefined;
  const question = asked ?? (first ? { text: first.content, images: first.images ?? [] } : null);
  const byRun = new Map(runs.data?.data.map((r) => [r.id, r]));
  const working = live ? isWorking(live.status) : !!asked;
  const ended = !live && latest && ENDED[latest.status];
  const scroller = useStickyScroll(live?.text, live?.steps.length, live?.approvals.length, all.length, asked, live?.trace);

  if (!threadId)
    return (
      <Main className="flex min-h-0 flex-1 flex-col overflow-y-auto">
        <div className="mx-auto flex w-full max-w-3xl flex-1 flex-col justify-center gap-6 px-4 py-8">
          <h1 className="text-3xl font-bold tracking-tight">{tried ? `Try ${tried.name}` : name ? `Hello ${name}, what would you like to know?` : "What would you like to know?"}</h1>
          {tried ? <p className="max-w-[65ch] text-muted">You talk to it as a user would, and also see its reasoning, tool calls and results. It does what you approve.</p> : null}
          {problem ? <Failure error={problem} /> : null}
          <Composer area={area} onSend={send} autoFocus />
          <ul className="flex flex-wrap gap-2">
            {EXAMPLES.map((e) => <li key={e}><Button className="font-medium" onClick={() => send({ text: e, images: [] })}>{e}</Button></li>)}
          </ul>
          {(agents.data?.data.length ?? 0) > 1 ? (
            <div className="max-w-xs"><Select label="Assistant" value={agent || "assistant"} onChange={(e) => setAgent(e.target.value)}>{agents.data?.data.map((a) => <option key={a.id} value={a.slug}>{a.name}</option>)}</Select></div>
          ) : null}
        </div>
      </Main>
    );

  return (
    <Main className="flex min-h-0 flex-1 flex-col">
      <h1 className="sr-only">Chat</h1>
      <div ref={scroller} className="relative min-h-0 flex-1 overflow-y-auto" tabIndex={0} aria-label="Conversation" role="region">
        <div className="mx-auto w-full max-w-3xl space-y-6 px-4 py-6">
          {messages.isPending ? <Skeleton rows={6} /> : null}
          {messages.isError ? <Failure error={messages.error} retry={() => messages.refetch()} /> : null}
          {runs.isError ? <Failure error={runs.error} retry={() => runs.refetch()} /> : null}
          {shown.map((m, i) => {
            const last = m.role !== "user" && shown[i + 1]?.run_id !== m.run_id;
            const run = m.run_id ? byRun.get(m.run_id) : undefined;
            return m.role === "user" ? (
              <div key={m.id ?? i}>
                <Mine area={area} text={m.content} images={m.images ?? []} />
                {!tried && m.run_id && threadId && m.content && run ? <AskAgain threadId={threadId} runId={m.run_id} agent={run.agent_id} text={m.content} images={m.images ?? []} /> : null}
              </div>
            ) : (
              <article key={m.id ?? i} aria-label="Assistant">
                <Answer text={m.content} />
                {last && run?.sources.length ? <Sources sources={run.sources} /> : null}
                {last && run && steps ? <PastTrace area={area} runId={run.id} open={debug && run.id === latest?.id} /> : null}
                {last ? <div className="mt-2 -ml-2 flex flex-wrap items-center empty:hidden"><ReadAloud area={area} text={m.content} />{run?.status === "succeeded" && !tried ? <><Rate runId={run.id} />{threadId ? <GoOnFrom threadId={threadId} runId={run.id} /> : null}</> : null}</div> : null}
              </article>
            );
          })}
          {question && (live || asked) ? <Mine area={area} {...question} /> : null}
          {live || asked ? (
            <article aria-label="Assistant" aria-busy={working} className="space-y-4">
              {live && steps ? (live.trace.length ? <Trace steps={live.trace} /> : <Steps live={live} />) : null}
              {live?.text ? <Answer text={live.text} /> : null}
              {working ? (live?.text ? <p role="status"><span className="animate-caret inline-block h-4 w-2 rounded-sm bg-brand" aria-hidden /><span className="sr-only">Writing the answer</span></p> : <Thinking />) : null}
              {live?.approvals.length ? <Approvals key={live.approvals.map((a) => a.id).join()} approvals={live.approvals} onDecide={decide} busy={deciding} /> : null}
            </article>
          ) : null}
          {ended && steps ? <PastTrace area={area} runId={latest.id} open={debug} /> : null}
          {ended ? <Notice tone={latest.status === "failed" ? "bad" : "warn"}>{ended}</Notice> : null}
          {!live && !tried && threadId ? <Files threadId={threadId} /> : null}
          {problem ? <Failure error={problem} retry={live && isWorking(live.status) ? () => { setProblem(null); void watch(live); } : undefined} /> : null}
        </div>
      </div>
      <div className="mx-auto w-full max-w-3xl px-4 pb-3">
        <Composer area={area} onSend={send} onStop={live && isWorking(live.status) ? stop : undefined} busy={working} blocked={!runs.data ? (runs.isError ? "The conversation could not be loaded" : "Loading the conversation") : live?.status !== "interrupted" ? undefined : live.approvals.every((a) => a.tool === "ask_user") ? "First answer or skip the question above" : "First approve or reject the action above"} />
        <p className="mt-2 text-center text-sm text-muted">The assistant can be wrong. Check important information.</p>
      </div>
    </Main>
  );
}

/** Keeps the end in view, unless the reader has scrolled up. */
function useStickyScroll(...changes: unknown[]) {
  const ref = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  useEffect(() => {
    const el = ref.current;
    const onScroll = () => { if (el) stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80; };
    el?.addEventListener("scroll", onScroll, { passive: true });
    return () => el?.removeEventListener("scroll", onScroll);
  }, []);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useLayoutEffect(() => { if (stick.current && ref.current) ref.current.scrollTop = ref.current.scrollHeight; }, changes);
  return ref;
}

const Mine = ({ area, text, images }: Draft & { area: Area }) => (
  <div className="flex flex-col items-end gap-2">
    <span className="sr-only">You: </span>
    {images.length ? (
      <ul className="flex max-w-[85%] flex-wrap justify-end gap-2">
        {images.map((image: ImageInfo, i) => (
          <li key={image.id}><a href={imageUrl(area, image.id)} target="_blank" rel="noopener" className="block">
            {/* eslint-disable-next-line @next/next/no-img-element -- private: no optimiser may fetch it */}
            <img src={imageUrl(area, image.id)} alt={`Image ${i + 1} of this message`} loading="lazy" className="max-h-56 max-w-full rounded-xl border object-contain" />
          </a></li>
        ))}
      </ul>
    ) : null}
    {text ? <p className="max-w-[85%] rounded-2xl rounded-br-md bg-tint px-4 py-2.5 wrap-anywhere whitespace-pre-wrap">{text}</p> : null}
  </div>
);

let speaking: (() => void) | null = null; // only one answer is read at a time

function ReadAloud({ area, text }: { area: Area; text: string }) {
  const can = useCapabilities(area);
  const [state, setState] = useState<"loading" | "playing" | null>(null);
  const [error, setError] = useState<unknown>(null);
  const mine = useRef<(() => void) | null>(null);
  useEffect(() => () => mine.current?.(), []);
  if (!can?.speech) return null;

  const play = async () => {
    speaking?.();
    const control = new AbortController();
    const player = new Audio();
    const stop = () => {
      control.abort();
      player.pause();
      URL.revokeObjectURL(player.src);
      setState(null);
      if (speaking === stop) speaking = null;
    };
    speaking = mine.current = stop;
    setError(null);
    setState("loading");
    try {
      const sound = await raw(area, "audio/speech", { method: "POST", body: { input: spoken(text) }, signal: control.signal });
      const data = await sound.blob();
      if (control.signal.aborted) return;
      player.src = URL.createObjectURL(data);
      player.onended = stop;
      await player.play();
      setState("playing");
    } catch (e) {
      if (control.signal.aborted) return;
      stop();
      setError(e);
    }
  };
  return (
    <>
      {state ? <IconButton label={state === "loading" ? "Preparing the voice; press to stop" : "Stop reading"} onClick={() => speaking?.()}><Square className={state === "loading" ? "animate-caret" : undefined} /></IconButton> : <IconButton label="Read aloud" onClick={play}><Volume2 /></IconButton>}
      {error ? <Failure error={error} /> : null}
    </>
  );
}

/** The text comes from a model. Images are not loaded, because an address could carry data out, and links show where they lead. */
const Answer = memo(function Answer({ text }: { text: string }) {
  return (
    <div className="prose-chat">
      <Markdown remarkPlugins={[remarkGfm]} disallowedElements={["img"]} components={{
        a: ({ href, children }) => {
          if (!href?.startsWith("https://") || !URL.canParse(href)) return <>{children}</>;
          const host = new URL(href).host;
          return <><a href={href} target="_blank" rel="noopener noreferrer nofollow">{children}</a>{String(children).includes(host) ? null : <span className="text-muted"> ({host})</span>}</>;
        },
      }}>{text}</Markdown>
    </div>
  );
});

function Thinking() {
  return (
    <p role="status" className="inline-flex items-center gap-2.5 rounded-2xl rounded-bl-md bg-panel px-4 py-2.5 text-muted">
      Thinking
      <span className="flex gap-1" aria-hidden>{[0, 1, 2].map((i) => <span key={i} className="animate-bob size-1.5 rounded-full bg-current" style={{ animationDelay: `${i * 160}ms` }} />)}</span>
    </p>
  );
}

function Steps({ live }: { live: Live }) {
  // An operation that waits for approval has not begun, whatever the model announced.
  const begun = live.status === "interrupted" ? live.steps.filter((s) => s.state !== "running") : live.steps;
  const steps = begun.flatMap((s) => { const label = stepLabel(s.tool); return label ? [{ ...s, label }] : []; });
  if (!steps.length) return null;
  return (
    <ul className="space-y-1 text-muted">
      {steps.map((s) => (
        <li key={s.id} className="flex items-center gap-2">
          {s.state === "done" ? <Check className="size-4 text-good" aria-label="done" /> : s.state === "failed" ? <X className="size-4 text-bad" aria-label="failed" /> : <span className="animate-caret mx-1 size-2 rounded-full bg-brand" aria-hidden />}
          {s.label}
        </li>
      ))}
    </ul>
  );
}

function Sources({ sources }: { sources: Source[] }) {
  return (
    <details className="mt-3 max-w-[68ch] rounded-lg border">
      <summary className="flex min-h-10 items-center gap-2 rounded-lg px-3 font-medium hover:bg-hover"><FileText className="size-4 text-muted" aria-hidden />Sources ({sources.length})</summary>
      <ol className="divide-y border-t">
        {sources.map((s, i) => <li key={i} className="px-3 py-2.5"><p className="font-semibold">{s.source}</p><p className="mt-0.5 line-clamp-4 text-sm whitespace-pre-line text-muted">{s.text}</p></li>)}
      </ol>
    </details>
  );
}

/** Files that the assistant left in this conversation. */
function Files({ threadId }: { threadId: string }) {
  const can = useCapabilities("user");
  const files = useQuery({ queryKey: ["artifacts", threadId], enabled: !!can?.artifacts, queryFn: () => api<Page<Artifact>>("user", `artifacts?thread_id=${threadId}&limit=100`) });
  if (!files.data?.data.length) return null;
  return (
    <section aria-label="Files" className="max-w-[68ch] rounded-lg border">
      <h2 className="px-3 py-2 font-medium">Files</h2>
      <ul className="divide-y border-t">
        {files.data.data.map((f) => (
          <li key={f.id}><a href={`${BASE.user}artifacts/${f.id}/content`} download className="flex min-h-10 items-center gap-2 px-3 py-2 hover:bg-hover"><Download className="size-4 text-muted" aria-hidden /><span className="wrap-anywhere">{f.path.slice(1)}</span></a></li>
        ))}
      </ul>
    </section>
  );
}

function GoOnFrom({ threadId, runId }: { threadId: string; runId: string }) {
  const router = useRouter();
  const client = useQueryClient();
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const branch = async () => {
    setBusy(true);
    try {
      const made = await api<Thread>("user", `threads/${threadId}/branch`, { method: "POST", body: { run_id: runId } });
      void client.invalidateQueries({ queryKey: ["threads"] });
      router.push(`/chat/${made.id}`);
    } catch (e) { setError(e); setBusy(false); }
  };
  return <><IconButton label="Continue from here in a new conversation" disabled={busy} onClick={branch}><GitBranch /></IconButton>{error ? <Failure error={error} /> : null}</>;
}

/** The question in other words, in a new conversation that knows what came before it. */
function AskAgain({ threadId, runId, agent, text, images }: { threadId: string; runId: string; agent: string; text: string; images: ImageInfo[] }) {
  const router = useRouter();
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const ask = async (words: string) => {
    if (!words || busy) return;
    setBusy(true);
    setError(null);
    try {
      const made = await api<Thread>("user", `threads/${threadId}/branch`, { method: "POST", body: { run_id: runId, before: true } });
      await api<Run>("user", `agents/${agent}/runs`, { method: "POST", body: { input: words, thread_id: made.id } });
      void client.invalidateQueries({ queryKey: ["threads"] });
      router.push(`/chat/${made.id}`);
    } catch (e) { setError(e); setBusy(false); }
  };
  return (
    <div className="flex justify-end">
      <IconButton label="Edit and ask again" onClick={() => setOpen(true)}><Pencil /></IconButton>
      <Dialog open={open} onClose={() => setOpen(false)} title="Ask again">
        <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); void ask(String(new FormData(e.currentTarget).get("text")).trim()); }}>
          <TextArea label="Your question" name="text" rows={5} maxLength={16000} defaultValue={text} hint={`This starts a new conversation; this one stays as it is.${images.length ? " Images are not taken along." : ""}`} />
          {error ? <Failure error={error} /> : null}
          <div className="flex justify-end"><Button type="submit" look="primary" disabled={busy}>Ask</Button></div>
        </form>
      </Dialog>
    </div>
  );
}

function Rate({ runId }: { runId: string }) {
  const [given, setGiven] = useState<1 | -1 | null>(null);
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const rate = async (score: 1 | -1, comment?: string) => {
    setError(null);
    try {
      await api("user", `runs/${runId}/feedback`, { method: "POST", body: { score, ...(comment ? { comment } : {}) } });
      setGiven(score);
      setAsking(false);
    } catch (e) { setError(e); }
  };
  if (given) return <p role="status" className="px-2 text-sm text-muted">Thank you for the feedback.</p>;
  return (
    <div className="flex flex-wrap items-center">
      <IconButton label="Helpful" onClick={() => rate(1)}><ThumbsUp /></IconButton>
      <IconButton label="Not helpful" onClick={() => setAsking(true)}><ThumbsDown /></IconButton>
      {error && !asking ? <Failure error={error} /> : null}
      <Dialog open={asking} onClose={() => setAsking(false)} title="What was wrong?">
        <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); void rate(-1, String(new FormData(e.currentTarget).get("comment")).trim()); }}>
          <TextArea label="Comment (optional)" name="comment" rows={4} maxLength={2000} hint="Do not write personal information." />
          {error ? <Failure error={error} /> : null}
          <div className="flex justify-end"><Button type="submit" look="primary">Send feedback</Button></div>
        </form>
      </Dialog>
    </div>
  );
}
