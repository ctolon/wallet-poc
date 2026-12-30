// The playground: a client of the public API like any other. It adds nothing the API does not offer.
// Text from the API becomes text nodes only, never HTML.

const $ = (id) => document.getElementById(id);
const { api: API, methods } = document.body.dataset;
const PROVIDED = methods.split(" ").filter(Boolean);
const WORKING = ["queued", "running"];
const SHELLS = ["execute", "run_command"];
const PLANS = ["write_todos", "write_plan", "update_plan"]; // shown as the plan itself

const state = { login: null, agents: [], thread: null, runs: new Map(), selected: null, busy: null, harness: null, can: {}, images: [], headers: [], prompts: {} };

// --- building blocks ---

function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return el;
}
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#i-${name}`);
  svg.setAttribute("aria-hidden", "true");
  svg.append(use);
  return svg;
}
const json = (v) => JSON.stringify(v, null, 2);
const seconds = (s) => (s < 1 ? `${Math.round(s * 1000)} ms` : s < 10 ? `${s.toFixed(1)} s` : `${Math.round(s)} s`);
const count = (n) => n.toLocaleString("en");
function parsed(text) {
  try { return JSON.parse(text); } catch { return null; }
}

// A small part of Markdown: what models write in answers.
function inline(text) {
  const out = [];
  const pattern = /`([^`]+)`|\*\*([^*]+)\*\*|\*([^*\s][^*]*)\*|~~([^~]+)~~|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>()]+[^\s<>().,;:!?])/g;
  let at = 0;
  for (const m of text.matchAll(pattern)) {
    out.push(text.slice(at, m.index));
    if (m[1]) out.push(h("code", {}, m[1]));
    else if (m[2]) out.push(h("strong", {}, inline(m[2])));
    else if (m[3]) out.push(h("em", {}, m[3]));
    else if (m[4]) out.push(h("del", {}, m[4]));
    else out.push(h("a", { href: m[6] ?? m[7], target: "_blank", rel: "noreferrer" }, m[5] ?? m[7]));
    at = m.index + m[0].length;
  }
  return [...out, text.slice(at)];
}
const WORDS = /^(?:and|as|async|await|break|case|catch|class|const|continue|def|del|do|elif|else|enum|except|export|extends|false|finally|fn|for|from|func|function|if|import|in|interface|is|lambda|let|match|new|nil|none|not|null|or|pass|private|public|raise|return|self|static|struct|switch|this|throw|true|try|type|var|void|while|with|yield|select|insert|update|delete|where|join|on|group|order|by|limit|create|table|into|values|set)$/i;
/** Enough colour to read code by, for any language. */
function colours(code, language) {
  if (/^(?:|text|txt|plain|output|console)$/.test(language)) return [code];
  const hash = /^(?:py|python|sh|bash|shell|yaml|yml|toml|rb|ruby|dockerfile|make)$/.test(language);
  const pattern = new RegExp(`(${hash ? "#[^\\n]*" : "\\/\\/[^\\n]*|\\/\\*[\\s\\S]*?\\*\\/|--[^\\n]*"})|("(?:[^"\\\\\\n]|\\\\.)*"|'(?:[^'\\\\\\n]|\\\\.)*'|\`(?:[^\`\\\\]|\\\\.)*\`)|(\\b\\d[\\w.]*\\b)|([A-Za-z_]\\w*)`, "g");
  const out = [];
  let at = 0;
  for (const m of code.matchAll(pattern)) {
    const kind = m[1] ? "c-note" : m[2] ? "c-text" : m[3] ? "c-number" : WORDS.test(m[4]) ? "c-word" : null;
    if (!kind) continue;
    out.push(code.slice(at, m.index), h("span", { class: kind }, m[0]));
    at = m.index + m[0].length;
  }
  return [...out, code.slice(at)];
}
function codeBlock(code, language) {
  return h("figure", { class: "code" }, h("figcaption", {}, h("span", {}, language || "text"), h("button", { type: "button", class: "plain", onclick: (e) => copy(e.currentTarget, code) }, "Copy")), h("pre", {}, h("code", {}, colours(code, language))));
}
const ITEM = /^(\s*)([-*+]|\d+[.)]) (.*)$/;
/** Items of one list from line `i` on, with the lists inside them. */
function listOf(lines, i) {
  const [, indent, mark] = ITEM.exec(lines[i]);
  const numbered = /\d/.test(mark), list = h(numbered ? "ol" : "ul", { start: numbered && parseInt(mark) !== 1 ? parseInt(mark) : null });
  let item = null;
  for (; i < lines.length; ) {
    const m = ITEM.exec(lines[i]);
    if (m && m[1].length > indent.length + 1 && item) { const [inner, next] = listOf(lines, i); item.append(inner); i = next; continue; }
    if (m && m[1].length < indent.length) break;
    if (m) { if (/\d/.test(m[2]) !== numbered) break; list.append((item = h("li", {}, inline(m[3])))); }
    else if (item && /^\s+\S/.test(lines[i])) item.append(h("br"), ...inline(lines[i].trim()));
    else if (!lines[i].trim() && ITEM.test(lines[i + 1] ?? "")) { i++; continue; }
    else break;
    i++;
  }
  return [list, i];
}
function markdown(text) {
  const out = [];
  const lines = text.split("\n");
  const cells = (l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
  for (let i = 0; i < lines.length; ) {
    const line = lines[i], fence = /^\s*(```+|~~~+)\s*([\w+#.-]*)/.exec(line);
    if (fence) {
      const end = lines.findIndex((l, n) => n > i && l.trim() === fence[1]);
      out.push(codeBlock(lines.slice(i + 1, end < 0 ? undefined : end).join("\n"), fence[2].toLowerCase()));
      i = end < 0 ? lines.length : end + 1;
    } else if (/^#{1,6} /.test(line)) {
      const level = /^#+/.exec(line)[0].length;
      out.push(h(level < 3 ? "h3" : "h4", {}, inline(line.replace(/^#+ /, ""))));
      i++;
    } else if (/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)) { out.push(h("hr")); i++; }
    else if (/^>/.test(line)) {
      const from = i;
      while (i < lines.length && /^>/.test(lines[i])) i++;
      out.push(h("blockquote", {}, markdown(lines.slice(from, i).map((l) => l.replace(/^> ?/, "")).join("\n"))));
    } else if (ITEM.test(line)) {
      const [list, next] = listOf(lines, i);
      out.push(list);
      i = next;
    } else if (line.includes("|") && /^[\s|:-]+$/.test(lines[i + 1] ?? "") && (lines[i + 1] ?? "").includes("-")) {
      const table = h("table", {}, h("tr", {}, cells(line).map((c) => h("th", {}, inline(c)))));
      for (i += 2; i < lines.length && lines[i].includes("|"); i++) table.append(h("tr", {}, cells(lines[i]).map((c) => h("td", {}, inline(c)))));
      out.push(table);
    } else if (!line.trim()) i++;
    else {
      const from = i;
      while (i < lines.length && lines[i].trim() && (i === from || !/^(\s*(```|~~~)|#{1,6} |>|\s*([-*+]|\d+[.)]) )/.test(lines[i]))) i++;
      out.push(h("p", {}, lines.slice(from, i).flatMap((l, n) => [...(n ? [h("br")] : []), ...inline(l)])));
    }
  }
  return out;
}

// --- the API ---

class Problem extends Error {
  constructor(status, text) { super(text); this.status = status; }
}
function headers(login = state.login) {
  // What the sign-in needs wins over a header of the same name.
  const taken = { api_key: ["x-api-key", "x-user-id"], token: ["authorization"], basic: ["authorization"], none: ["x-user-id"] }[login?.method] ?? [];
  const out = Object.fromEntries(state.headers.filter((x) => x.on && !taken.includes(x.name.toLowerCase())).map((x) => [x.name, x.value]));
  if (login?.method === "api_key") out["X-API-Key"] = login.key;
  if (login?.method === "token") out.Authorization = `Bearer ${login.token}`;
  if (login?.method === "basic") out.Authorization = `Basic ${btoa(String.fromCharCode(...new TextEncoder().encode(`${login.name}:${login.password}`)))}`;
  if (login?.user && ["api_key", "none"].includes(login.method)) out["X-User-Id"] = login.user;
  return out;
}
async function request(path, { login, body, ...options } = {}) {
  let answer;
  const plain = body && !(body instanceof FormData);
  try {
    answer = await fetch(API + path, {
      ...options,
      credentials: "omit",
      headers: { ...headers(login), ...(plain ? { "Content-Type": "application/json" } : {}), ...options.headers },
      body: plain ? JSON.stringify(body) : body,
    });
  } catch (e) {
    if (e.name === "AbortError") throw e;
    throw new Problem(0, "The API cannot be reached.");
  }
  if (answer.ok) return answer;
  const p = parsed(await answer.text());
  if (answer.status === 401 && !login) openLogin("The API no longer accepts this sign-in.");
  throw new Problem(answer.status, p?.detail ?? p?.title ?? `The API answered ${answer.status}.`);
}
const get = async (path, options) => (await request(path, options)).json();

async function* events(answer) {
  const reader = answer.body.pipeThrough(new TextDecoderStream()).getReader();
  let rest = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    rest += value.replaceAll("\r", "");
    const blocks = rest.split("\n\n");
    rest = blocks.pop();
    for (const block of blocks) {
      const e = { type: "message", id: null, data: "" };
      for (const line of block.split("\n")) {
        const [, name, text] = /^(\w+): ?(.*)$/.exec(line) ?? [];
        if (name === "event") e.type = text;
        else if (name === "id") e.id = text;
        else if (name === "data") e.data += text;
      }
      if (e.data) yield { ...e, data: parsed(e.data) ?? {} };
    }
  }
}

// --- a run, from its events ---

const newRun = (id, input, images = []) => ({ id, input, images, status: "queued", text: "", steps: [], parts: [], since: 0, events: [], approvals: [], usage: null, error: null, last: null, live: false, traced: false });

function step(run, id, make) {
  let found = run.steps.find((s) => s.id === id);
  if (!found) {
    run.steps.push((found = { id, open: false, ...make }));
    if (found.kind !== "model") run.parts.push(found); // model calls show in the conversation once they think aloud
  }
  return found;
}
function write(run, text) {
  const last = run.parts.at(-1);
  if (last?.kind === "text") last.text += text;
  else run.parts.push({ kind: "text", text });
}
/** What was streamed can differ from what counts, such as when a guardrail replaced it. */
function settle(run) {
  const said = run.parts.slice(run.since).filter((p) => p.kind === "text");
  if (said.at(-1)?.text.trim() === run.text.trim() || said.map((p) => p.text).join("").trim() === run.text.trim()) return;
  run.parts = [...run.parts.filter((p) => !said.includes(p)), { kind: "text", text: run.text }];
}
function think(run, s, text) {
  if (!s.thought) { run.parts.push(s); s.from = Date.now(); }
  s.thought += text;
}
/** The time of thinking alone: until the model writes, calls or ends. */
function thoughtEnds(run) {
  const s = run.steps.findLast((x) => x.kind === "model");
  if (s?.thought && s.from && s.thinking === undefined) s.thinking = (Date.now() - s.from) / 1000;
}
/** The conversation in the previous request: when the next one is much smaller, it was summarised or cleared. */
const talked = (run) => run.steps.findLast((s) => s.tokens)?.tokens.conversation ?? 0;

function apply(run, e) {
  const d = e.data;
  if (e.id) run.last = e.id;
  run.events.push(e);
  if (e.type.startsWith("trace.")) run.traced = true;
  switch (e.type) {
    case "run.started": // again after a decision, or when another worker takes over: the text starts anew
      if (run.status === "running") run.parts.length = run.since;
      run.since = run.parts.length;
      run.status = "running"; run.text = ""; run.approvals = []; run.from ??= Date.now(); break;
    case "message.delta": thoughtEnds(run); run.text += d.text ?? ""; write(run, d.text ?? ""); break;
    case "trace.model.started":
      step(run, d.id, { kind: "model", name: d.model, prompt: d.prompt, messages: d.messages, tools: d.tools, masked: d.masked, tokens: d.tokens, before: talked(run), context: run.context, thought: "", state: "running" }); break;
    case "trace.reasoning": think(run, step(run, d.id, { kind: "model", name: "model", thought: "" }), d.text); break;
    case "trace.model.completed": thoughtEnds(run); Object.assign(step(run, d.id, { kind: "model", name: "model", thought: "" }), { state: "done", seconds: d.seconds, usage: d }); break;
    case "trace.model.failed": Object.assign(step(run, d.id, { kind: "model", name: "model", thought: "" }), { state: "failed", seconds: d.seconds, error: d.error }); break;
    case "tool.started": thoughtEnds(run); Object.assign(step(run, d.call_id, { kind: "tool", name: d.tool }), { state: "running", sub: d.source === "subagent" }); break;
    case "trace.call": Object.assign(step(run, d.call_id, { kind: "tool", name: d.tool }), { args: d.args, at: d.at }); break;
    case "trace.result": { const s = step(run, d.call_id, { kind: "tool", name: d.tool }); s.result = d.text; if (s.at && d.at) s.seconds = d.at - s.at; break; }
    case "tool.completed": step(run, d.call_id, { kind: "tool", name: d.tool }).state = d.status === "error" ? "failed" : "done"; break;
    case "tool.progress": step(run, d.call_id, { kind: "tool", name: d.tool }).progress = d; break;
    case "trace.context": run.context = d.sources; break;
    case "trace.guardrail": step(run, `g${run.events.length}`, { kind: "guardrail", name: "Guardrail", gist: d.text, rule: d.rule }); break;
    case "plan": Object.assign(step(run, "plan", { kind: "plan", name: "Plan" }), { todos: d.todos }); break;
    case "run.interrupted":
      run.status = "interrupted"; run.approvals = d.approvals;
      for (const a of d.approvals) step(run, `a${a.id}`, { kind: "approval", name: a.tool === "ask_user" ? "Question to the user" : `Approval of ${a.tool}`, state: "running", approval: a });
      break;
    case "run.succeeded": case "run.failed": case "run.cancelled": case "run.expired":
      run.status = e.type.slice(4); run.approvals = []; run.usage = d.usage; run.error = d.error;
      if (typeof d.output === "string" && d.output) { run.text = d.output; settle(run); }
      for (const s of run.steps) if (s.state === "running") s.state = run.status === "succeeded" ? "done" : "failed";
      if (run.live) run.seconds = (Date.now() - run.from) / 1000;
  }
}
async function consume(run, answer) {
  for await (const e of events(answer)) { apply(run, e); draw(); }
}
/** Follows a run to its end or to a question, also over dropped connections. */
async function follow(run, first, control) {
  run.live = true;
  draw();
  try {
    let answer = first;
    for (let tries = 0; ; tries++) {
      const before = run.events.length;
      try {
        answer ??= await request(`/v1/runs/${run.id}/events`, { signal: control.signal, headers: run.last ? { "Last-Event-ID": run.last } : {} });
        await consume(run, answer);
      } catch (e) {
        if (e.name === "AbortError" || (e instanceof Problem && e.status)) throw e;
      }
      if (!WORKING.includes(run.status)) return;
      if (run.events.length > before) tries = 0;
      if (tries === 5) throw new Problem(0, "The connection to the run is lost. Open the conversation again to continue.");
      answer = null;
      await new Promise((r) => setTimeout(r, 500 * 2 ** tries));
    }
  } catch (e) {
    if (e.name !== "AbortError") fail(e);
  } finally {
    if (state.busy === control) state.busy = null;
    draw();
    loadThreads();
  }
}

// --- actions ---

function fail(e) {
  $("problem").textContent = e?.message ?? String(e);
  $("problem").hidden = false;
}
async function send(input, images) {
  $("problem").hidden = true;
  const agent = $("agent").value;
  const control = state.busy = new AbortController();
  try {
    const answer = await request(`/v1/agents/${encodeURIComponent(agent)}/stream`, {
      method: "POST", signal: control.signal, body: { input: message(input, images), ...(state.thread ? { thread_id: state.thread } : {}), ...ownPrompt(agent) }, headers: { "Idempotency-Key": crypto.randomUUID?.() ?? `${Date.now()}-${Math.random()}` },
    });
    const run = newRun(answer.headers.get("x-run-id"), input, images);
    state.runs.set(run.id, run);
    state.selected = run.id;
    stick = true;
    if (!state.thread) state.thread = (await get(`/v1/runs/${run.id}`)).thread_id;
    history.replaceState(null, "", `#${state.thread}`);
    follow(run, answer, control);
    return true;
  } catch (e) {
    if (state.busy === control) state.busy = null;
    if (e.name !== "AbortError") fail(e);
    return false;
  }
}
const message = (text, images) => (images.length ? [{ role: "user", content: text, images: images.map((i) => i.id) }] : text);
async function decide(run, decisions) {
  $("problem").hidden = true;
  const control = state.busy = new AbortController();
  try {
    const answer = await request(`/v1/runs/${run.id}/resume`, { method: "POST", signal: control.signal, body: { decisions, mode: "stream" } });
    for (const d of decisions) Object.assign(step(run, `a${d.approval_id}`, { kind: "approval", name: "Decision" }), { state: d.type === "reject" ? "failed" : "done", decision: d });
    run.status = "queued";
    follow(run, answer, control);
  } catch (e) {
    if (state.busy === control) state.busy = null;
    if (e.name !== "AbortError") fail(e);
    drawChat();
  }
}
const stop = (run) => request(`/v1/runs/${run.id}/cancel`, { method: "POST" }).catch(fail);

function reset() {
  state.busy?.abort();
  state.thread = null; state.selected = null; state.runs = new Map();
  history.replaceState(null, "", location.pathname);
  $("problem").hidden = true;
  stopReading();
}
async function openThread(id) {
  reset();
  try {
    const [thread, messages, runs] = await Promise.all([get(`/v1/threads/${id}`), get(`/v1/threads/${id}/messages`), get(`/v1/runs?thread_id=${id}&limit=100`)]);
    state.thread = id;
    history.replaceState(null, "", `#${id}`);
    const agent = state.agents.find((a) => a.id === thread.agent_id);
    if (agent) { $("agent").value = agent.slug; drawPrompt(); }
    for (const r of runs.data.reverse()) {
      const asked = messages.data.filter((m) => m.run_id === r.id && m.role === "user");
      const run = newRun(r.id, asked.map((m) => m.content).join("\n"), asked.flatMap((m) => m.images ?? []));
      const said = messages.data.filter((m) => m.run_id === r.id && m.role !== "user" && m.content).at(-1)?.content;
      Object.assign(run, { status: r.status, text: said ?? r.output ?? "", usage: r.usage, error: r.error });
      if (run.text) write(run, run.text);
      state.runs.set(r.id, run);
    }
    const last = [...state.runs.values()].at(-1);
    if (last) { select(last); if (!["succeeded", "failed", "cancelled", "expired"].includes(last.status)) { last.text = ""; last.parts = []; follow(last, null, state.busy = new AbortController()); } }
    stick = true;
    draw();
    for (const run of [...state.runs.values()].slice(-10, -1).reverse()) { if (state.thread !== id) return; await recall(run); }
  } catch (e) { fail(e); }
}
/** Shows the steps of a run. Those of an earlier one are read again, as long as the event bus keeps them. */
async function select(run) {
  state.selected = run.id;
  draw();
  try { await recall(run); } catch (e) { fail(e); }
}
async function recall(run) {
  if (run.events.length || run.live || WORKING.includes(run.status) || run.status === "interrupted") return;
  const copy = newRun(run.id, run.input);
  for await (const e of events(await request(`/v1/runs/${run.id}/events`))) apply(copy, e);
  if (run.events.length || run.live) return;
  Object.assign(run, { events: copy.events, steps: copy.steps, traced: copy.traced });
  if (copy.parts.length) { run.parts = copy.parts; run.since = copy.since; if (run.text) settle(run); }
  draw();
}

// --- the conversation ---

let stick = true;
let reading = null; // the answer that is read aloud
$("scroll").addEventListener("scroll", () => { const s = $("scroll"); stick = s.scrollHeight - s.scrollTop - s.clientHeight < 60; });

let drawing = false;
function draw() {
  if (drawing) return;
  drawing = true;
  requestAnimationFrame(() => { drawing = false; drawChat(); drawSide(); });
}
function drawChat() {
  const runs = [...state.runs.values()];
  place($("messages"), runs.length ? runs.map(turn) : [welcome()]);
  $("chat").classList.toggle("fresh", !runs.length);
  if (stick) $("scroll").scrollTop = $("scroll").scrollHeight;
  $("to-end").hidden = stick || !runs.length;
  const run = runs.at(-1), working = !!run && WORKING.includes(run.status);
  const button = $("send"), label = working ? "Stop the run" : "Send";
  if (button.getAttribute("aria-label") !== label) { button.replaceChildren(icon(working ? "stop" : "send")); button.setAttribute("aria-label", label); }
  button.disabled = run?.status === "interrupted";
  $("input").placeholder = run?.status === "interrupted" ? "First answer the question above" : "Write a message";
}
/** Puts the nodes into the box and leaves those alone that are there already: a selection, an open part and a half-written answer survive. */
function place(box, nodes) {
  nodes = nodes.filter(Boolean);
  nodes.forEach((node, i) => { if (box.childNodes[i] !== node) box.insertBefore(node, box.childNodes[i] ?? null); });
  while (box.childNodes.length > nodes.length) box.lastChild.remove();
}
/** Makes a node again only when what it shows has changed. */
function kept(owner, key, shows, make) {
  const cache = (owner.nodes ??= {}), now = JSON.stringify(shows);
  if (cache[key]?.shows !== now) cache[key] = { shows: now, node: make() };
  return cache[key].node;
}
function welcome() {
  const agent = state.agents.find((a) => a.slug === $("agent").value);
  const about = state.harness?.agents?.[agent?.slug], tools = state.harness?.tools ?? {};
  return kept(state, "welcome", [!!state.login, agent, about?.tools], () => {
    if (!state.login) return h("div", { class: "empty" }, h("h2", {}, "Sign in to talk to an agent"), h("p", { class: "quiet" }, "The playground calls the API with your key, as any other client would."), h("div", { class: "row" }, h("button", { class: "primary", onclick: () => openLogin() }, "Sign in")));
    if (!agent) return h("div", { class: "empty" }, h("h2", {}, "There is no agent yet"), h("p", { class: "quiet" }, "Create one with ", h("code", {}, "agentburst-admin seed"), " or POST /v1/agents, then load this page again."));
    return h("div", { class: "empty" }, h("h2", {}, agent.name), agent.description ? h("p", { class: "quiet" }, agent.description) : null,
      about?.tools?.length ? h("details", {}, h("summary", { class: "quiet" }, `${about.tools.length} ${about.tools.length === 1 ? "tool" : "tools"}`), h("dl", {}, about.tools.flatMap((t) => [h("dt", {}, t), h("dd", {}, tools[t] ?? "")]))) : null);
  });
}
function turn(run) {
  const working = WORKING.includes(run.status);
  const box = (run.box ??= h("article", { class: "turn" })), answer = (run.answer ??= h("div", { class: "answer", "aria-label": "Agent" }));
  answer.setAttribute("aria-busy", String(working));
  const last = run.parts.at(-1);
  const busy = working && !(last?.kind === "text" && last.text) && !(last?.state === "running" && last.kind === "tool") && !(last?.kind === "model" && last.thinking === undefined);
  const ended = { failed: `The run failed: ${run.error?.message ?? "no reason was given"}`, cancelled: "The run was stopped.", expired: "The time to decide is over. What was not approved was not done." }[run.status];
  place(answer, [
    ...run.parts.map((p, i) => piece(run, p, working && i === run.parts.length - 1)),
    ...(run.status === "interrupted" ? questions(run) : []),
    busy ? kept(run, "busy", doing(run), () => h("p", { class: "busy", role: "status" }, h("span", { class: "shine" }, doing(run)))) : null,
    ended ? kept(run, "ended", ended, () => h("p", { class: run.status === "failed" ? "bad-text" : "quiet" }, ended)) : null,
    working || run.status === "interrupted" ? null : kept(run, "actions", [run.usage, run.seconds, run.text.length, run.steps.length, run.id === reading?.id, state.can.speech], () => actions(run)),
  ]);
  place(box, [
    run.images.length ? kept(run, "pictures", run.images.length, () => h("ul", { class: "pictures" }, run.images.map((image, i) => h("li", {}, picture(image, `Image ${i + 1} of this message`))))) : null,
    run.input ? kept(run, "mine", run.input, () => h("p", { class: "mine" }, run.input)) : null,
    answer,
  ]);
  return box;
}
function actions(run) {
  const button = (name, label, onclick) => h("button", { type: "button", class: "icon plain", "aria-label": label, title: label, onclick }, icon(name));
  return h("div", { class: "actions" },
    run.text ? button("copy", "Copy the answer", (e) => copy(e.currentTarget, run.text)) : null,
    state.can.speech && run.text ? button(run.id === reading?.id ? "stop" : "sound", run.id === reading?.id ? "Stop reading" : "Read aloud", () => readAloud(run)) : null,
    run.input ? button("again", "Ask this again", () => { if (!state.busy) send(run.input, run.images); }) : null,
    h("button", { type: "button", class: "plain about", onclick: () => { select(run); tab("steps"); details(true); } },
      [run.seconds ? seconds(run.seconds) : null, run.usage?.input_tokens !== undefined ? `${count(run.usage.input_tokens + (run.usage.output_tokens ?? 0))} tokens` : null, "Details"].filter(Boolean).join(" · ")));
}
/** One part of an answer, in the order things happened: thinking, a call, a plan, a check, a decision, text. */
function piece(run, p, last) {
  if (p.kind === "text") return p.text ? kept(p, "chat", [p.text, last], () => h("div", { class: last ? "text writing" : "text" }, markdown(p.text))) : null;
  if (p.kind === "model") return kept(p, "chat", [p.thought.length, p.thinking], () => thinking(run, p));
  if (p.kind === "tool") return p.name === "ask_user" || (PLANS.includes(p.name) && run.steps.some((s) => s.kind === "plan")) ? null : kept(p, "chat", [p.state, p.args, p.result?.length, p.seconds, p.progress], () => call(run, p));
  if (p.kind === "plan") return kept(p, "chat", p.todos, () => h("section", { class: "plan", "aria-label": "Plan" }, h("ul", {}, (p.todos ?? []).map((t) => h("li", { class: t.status }, icon(t.status === "completed" ? "check" : "dot"), h("span", {}, t.content, h("span", { class: "sr" }, ` (${t.status.replace("_", " ")})`)))))));
  if (p.kind === "guardrail") return kept(p, "chat", p.gist, () => h("p", { class: "note warn" }, icon("shield"), h("span", {}, p.gist || p.rule)));
  if (p.kind === "approval" && (p.decision || run.status !== "interrupted")) return kept(p, "chat", [p.decision, p.state], () => decided(p));
  return null;
}
function thinking(run, s) {
  const over = s.thinking !== undefined;
  const title = !over ? "Thinking" : run.live && s.thinking >= 0.1 ? `Thought for ${seconds(s.thinking)}` : "Thought";
  return remember(run, `think${s.id}`, h("details", { class: "part thought" }, h("summary", {}, icon("thought"), h("span", { class: over ? "name" : "name shine" }, title), icon("chevron")), h("div", { class: "text" }, markdown(s.thought))), !over);
}
function call(run, s) {
  const running = s.state === "running", type = SHELLS.includes(s.name) ? "terminal" : /search|knowledge/.test(s.name) ? "search" : "tool";
  const time = s.seconds !== undefined && s.seconds >= 0.05 ? seconds(s.seconds) : "";
  const state = { running: "running", failed: "failed" }[s.state] ?? "done";
  const head = [icon(s.state === "failed" ? "cross" : type), h("span", { class: running ? "name shine" : "name" }, s.name), h("span", { class: "gist" }, running && s.progress?.message ? s.progress.message : gist(s)), h("span", { class: "sr" }, state), time ? h("span", { class: "time" }, time) : null];
  const bar = running && s.progress?.total ? h("progress", { max: s.progress.total, value: s.progress.progress, "aria-label": `Progress of ${s.name}` }) : null;
  const classes = `part call${s.sub ? " sub" : ""}${s.state === "failed" ? " bad" : ""}`, body = inside(s).filter(Boolean);
  if (!body.length) return h("div", { class: classes }, h("div", { class: "head" }, head), bar);
  return h("div", { class: classes }, remember(run, `call${s.id}`, h("details", {}, h("summary", {}, head, icon("chevron")), h("div", { class: "body" }, body)), SHELLS.includes(s.name)), bar);
}
function decided(s) {
  const asked = s.approval, kind = s.decision?.type;
  const text = !kind ? "No decision is known" : { approve: "You approved", reject: asked?.tool === "ask_user" ? "You skipped the question" : "You rejected", answer: "You answered" }[kind];
  return h("p", { class: "note" }, icon(kind === "reject" ? "cross" : kind ? "check" : "hand"), h("span", {}, h("strong", {}, text), `: ${asked?.tool === "ask_user" ? asked.args.question ?? "" : asked?.summary ?? s.name}`));
}
function doing(run) {
  const s = run.steps.findLast((x) => x.state === "running" && x.kind !== "approval");
  return !s ? "Waiting for a worker" : s.kind === "tool" ? `Running ${s.name}` : "Waiting for the model";
}
function questions(run) {
  run.decided ??= {};
  const decided = run.decided;
  const give = (a, d) => {
    decided[a.id] = { approval_id: a.id, ...d };
    if (run.approvals.every((x) => decided[x.id])) { const all = run.approvals.map((x) => decided[x.id]); run.decided = {}; decide(run, all); }
    else drawChat();
  };
  return run.approvals.map((a) => kept(run, `ask${a.id}`, decided[a.id] ?? null, () => {
    const asks = a.allowed_decisions.includes("answer");
    const answer = h("input", { "aria-label": "Your answer", placeholder: "Your answer" });
    const { form, url, connect } = a.args;
    const page = /^https?:\/\//.test(url ?? "") ? url : null;
    if (asks && form?.properties) return serverForm(a, form, give);
    const reply = (text) => text.trim() && give(a, { type: "answer", message: text.trim() });
    const mine = decided[a.id]?.type;
    return h("div", { class: "ask" },
      h("h3", {}, asks ? a.args.question ?? a.summary : a.summary),
      asks ? null : h("pre", {}, json(a.args)),
      asks && page ? h("p", {}, connect ? h("a", { href: page, onclick: () => sessionStorage.setItem("playground-back", location.hash) }, `Sign in at ${new URL(page).host}`) : h("a", { href: page, target: "_blank", rel: "noopener noreferrer" }, page)) : null,
      asks && connect && !page ? keyForm(connect, () => reply("Done")) : null,
      asks && a.args.options?.length ? h("div", { class: "row" }, a.args.options.map((o) => h("button", { type: "button", onclick: () => reply(String(o)) }, String(o)))) : null,
      asks ? h("form", { class: "row", onsubmit: (e) => { e.preventDefault(); answer.blur(); reply(answer.value); } }, answer, h("button", { class: "primary" }, "Answer"), h("button", { type: "button", onclick: () => give(a, { type: "reject" }) }, "Skip"))
        : h("div", { class: "row" },
          a.allowed_decisions.includes("approve") ? h("button", { class: mine ? "" : "primary", "aria-pressed": String(mine === "approve"), onclick: () => give(a, { type: "approve" }) }, "Approve") : null,
          a.allowed_decisions.includes("reject") ? h("button", { "aria-pressed": String(mine === "reject"), onclick: () => give(a, { type: "reject" }) }, "Reject") : null));
  }));
}
/** The fields an MCP server asks for. The API checks the answer against the same form. */
function serverForm(a, form, give) {
  const inputs = Object.entries(form.properties).map(([name, f]) => {
    const options = f.oneOf ?? f.items?.anyOf ?? (f.enum ?? f.items?.enum ?? []).map((x) => ({ const: x, title: x }));
    const required = form.required?.includes(name);
    const input = options.length ? h("select", { multiple: f.type === "array", required }, f.type === "array" ? null : h("option", { value: "" }, "Choose"), options.map((o) => h("option", { value: o.const }, o.title)))
      : f.type === "boolean" ? h("input", { type: "checkbox" })
      : h("input", { type: ["integer", "number"].includes(f.type) ? "number" : "text", step: f.type === "number" ? "any" : "1", required });
    if (f.default !== undefined) { if (f.type === "boolean") input.checked = f.default; else input.value = f.default; }
    const read = () => f.type === "boolean" ? input.checked : f.type === "array" ? [...input.selectedOptions].map((o) => o.value) : input.type === "number" && input.value ? Number(input.value) : input.value;
    if (f.type === "boolean") return { name, read, view: h("label", { class: "check" }, input, f.title ?? name, f.description ? h("small", {}, f.description) : null) };
    return { name, read, view: h("label", {}, f.title ?? name, " ", input, f.description ? h("small", {}, ` ${f.description}`) : null) };
  });
  const send = (e) => { e.preventDefault(); give(a, { type: "answer", message: JSON.stringify(Object.fromEntries(inputs.map((x) => [x.name, x.read()]).filter(([, v]) => v !== ""))) }); };
  return h("div", { class: "ask" }, h("h3", {}, a.args.question),
    h("form", { onsubmit: send }, inputs.map((x) => x.view), h("div", { class: "row" }, h("button", { class: "primary" }, "Send"), h("button", { type: "button", onclick: () => give(a, { type: "reject" }) }, "Decline"))));
}
function keyForm(server, saved) {
  const key = h("input", { type: "password", autocomplete: "off", "aria-label": `Your key for ${server}`, placeholder: `Your key for ${server}` });
  const save = async (e) => {
    e.preventDefault();
    try { await request(`/v1/mcp/servers/${server}/key`, { method: "PUT", body: { key: key.value } }); saved(); } catch (problem) { fail(problem); }
  };
  return h("form", { class: "row", onsubmit: save }, key, h("button", { class: "primary" }, "Save"));
}
/** A <details> that stays as the reader left it. */
function remember(run, key, details, fallback = false) {
  const left = (run.open ??= {});
  details.open = left[key] ?? fallback;
  details.querySelector("summary").addEventListener("click", () => { left[key] = !details.open; });
  return details;
}

// --- details ---

function drawSide() {
  const run = state.runs.get(state.selected);
  if ($("side").hidden) return drawThreads();
  if (!$("p-steps").hidden) keepScroll($("p-steps"), () => steps(run));
  if (!$("p-events").hidden) keepScroll($("p-events"), () => rawEvents(run));
  drawThreads();
}
function drawThreads() {
  for (const b of $("p-threads").querySelectorAll("button[data-id]")) b.setAttribute("aria-current", String(b.dataset.id === state.thread));
}
function keepScroll(box, make) {
  const end = box.scrollHeight - box.scrollTop - box.clientHeight < 40, at = box.scrollTop;
  box.replaceChildren(...[make()].flat().filter(Boolean));
  box.scrollTop = end && state.busy ? box.scrollHeight : at;
}
function steps(run) {
  if (!run) return h("p", { class: "quiet" }, "Every model call, tool, search and check of a run appears here while it happens.");
  const total = run.steps.reduce((sum, s) => sum + (s.kind === "model" ? s.seconds ?? 0 : 0), 0);
  return [
    h("div", { class: "bar" }, h("strong", {}, { queued: "Waiting", running: "Running", interrupted: "Waiting for a decision", succeeded: "Finished", failed: "Failed", cancelled: "Stopped", expired: "Expired" }[run.status]),
      total ? h("span", { class: "quiet" }, `${seconds(total)} in models`) : null,
      h("button", { class: "link", onclick: (e) => copy(e.target, curl(run)) }, "Copy as curl"),
      h("button", { class: "link", onclick: () => download(run) }, "Download")),
    run.steps.length ? h("ol", { class: "steps" }, run.steps.map((s) => h("li", {}, view(run, s))))
      : h("p", { class: "quiet" }, run.events.length ? "This run had no steps to show." : "The steps of this run are no longer stored."),
    run.steps.length && !run.traced ? h("p", { class: "quiet" }, "Arguments, results and reasoning are missing: this sign-in needs the scope agents:write or admin.") : null,
  ];
}
function view(run, s) {
  const type = SHELLS.includes(s.name) ? "terminal" : /search|knowledge/.test(s.name) && s.kind === "tool" ? "search" : { model: "model", tool: "tool", guardrail: "shield", plan: "plan", approval: "hand" }[s.kind];
  const time = s.seconds !== undefined ? seconds(s.seconds) : s.state === "running" ? "running" : s.state === "failed" ? "failed" : "";
  const head = [icon(type), h("span", { class: "name" }, s.name), h("span", { class: "gist" }, gist(s)), time ? h("span", { class: "time" }, time) : null];
  const classes = `step${s.sub ? " sub" : ""}${s.state === "failed" ? " bad" : ""}${s.kind === "guardrail" || (s.kind === "approval" && s.state === "running") ? " warn" : ""}`;
  const body = inside(s).filter(Boolean);
  if (!body.length) return h("div", { class: classes }, h("div", { class: "head" }, head));
  return remember(run, s.id, h("details", { class: classes }, h("summary", {}, head), h("div", { class: "body" }, body)), SHELLS.includes(s.name) || !!s.thought || s.kind === "plan");
}
function gist(s) {
  if (s.kind === "model") return s.error ?? (s.usage ? `${count(s.usage.input_tokens)} tokens in, ${count(s.usage.output_tokens)} out` : "");
  if (s.kind === "tool") return s.args ? Object.values(s.args).map((v) => (typeof v === "string" ? v : JSON.stringify(v))).join(", ") : "";
  if (s.kind === "approval") return s.decision ? { approve: "approved", reject: "rejected", answer: s.decision.message }[s.decision.type] : s.approval?.summary ?? "";
  if (s.kind === "plan") return `${s.todos?.filter((t) => t.status === "completed").length} of ${s.todos?.length} done`;
  return s.gist ?? "";
}
const part = (title, content) => h("div", {}, h("h4", {}, title), content);
function inside(s) {
  if (s.kind === "model") return [
    s.thought ? part("Reasoning", h("p", { class: "thought" }, s.thought)) : null,
    s.tokens ? h("p", { class: "quiet" }, `About ${count(s.tokens.system)} tokens of instructions and ${count(s.tokens.conversation)} of conversation`,
      s.before > 1.3 * s.tokens.conversation ? `, shortened from ${count(s.before)}` : "") : null,
    s.context?.length ? h("p", { class: "quiet" }, `Context: ${s.context.map((c) => `${c.name} ${count(c.tokens)}${c.of > c.tokens ? ` of ${count(c.of)}` : ""}`).join(", ")}`) : null,
    s.prompt ? fold(`What the model received: ${s.messages} ${s.messages === 1 ? "message" : "messages"}${s.masked ? ", personal data masked" : ""}`, s.prompt.map((m) => part(m.role, h("pre", {}, m.text)))) : null,
    s.tools?.length ? fold(`Tools offered: ${s.tools.length}`, h("p", { class: "quiet" }, h("code", {}, s.tools.join(", ")))) : null,
  ];
  if (s.kind === "plan") return [h("ul", {}, (s.todos ?? []).map((t) => h("li", {}, t.content, " ", h("span", { class: "quiet" }, t.status.replace("_", " ")))))];
  if (s.kind === "approval" && s.approval) return [h("pre", {}, json(s.approval.args))];
  if (s.kind !== "tool" || (!s.args && s.result === undefined)) return [];
  if (SHELLS.includes(s.name)) return [h("pre", { class: "terminal" }, h("b", {}, `$ ${s.args?.command ?? ""}`), "\n", s.result ?? "")];
  const data = parsed(s.result ?? ""), found = Array.isArray(data) && data[0]?.text !== undefined ? data : null;
  return [
    s.args && Object.keys(s.args).length ? part("Arguments", h("pre", {}, json(s.args))) : null,
    found ? part(`Found: ${found.length} ${found.length === 1 ? "passage" : "passages"}`, h("div", {}, found.map((p) => h("div", { class: "passage" }, h("strong", {}, p.source ?? p.title ?? p.document_id ?? ""), p.score !== undefined ? h("span", { class: "quiet" }, ` score ${Number(p.score).toFixed(2)}`) : null, h("p", {}, p.text)))))
      : s.result !== undefined ? part("Result", h("pre", {}, data ? json(data) : s.result)) : null,
  ];
}
const fold = (title, content) => h("details", {}, h("summary", { class: "quiet" }, title), content);

function rawEvents(run) {
  if (!run?.events.length) return h("p", { class: "quiet" }, "The events of the selected run, as the API sends them.");
  return run.events.map((e, i) => remember(run, `e${i}`, h("details", { class: "event" }, h("summary", {}, h("code", {}, e.type), h("span", {}, JSON.stringify(e.data).slice(0, 160))), h("pre", {}, json(e.data)))));
}
async function loadThreads() {
  if (!state.login) return;
  try {
    const { data } = await get("/v1/threads?limit=50");
    const day = (t) => { const d = new Date(t.updated_at); d.setHours(0, 0, 0, 0); return Math.round((new Date().setHours(0, 0, 0, 0) - d) / 864e5); };
    const groups = Object.entries(Object.groupBy(data, (t) => { const n = day(t); return n < 1 ? "Today" : n === 1 ? "Yesterday" : n < 8 ? "Last seven days" : "Earlier"; }));
    $("p-threads").replaceChildren(...(data.length ? groups.map(([name, threads]) => h("section", {}, h("h2", {}, name), h("ul", { class: "threads" }, threads.map((t) => h("li", {},
      h("button", { type: "button", class: "plain", "data-id": t.id, "aria-current": String(t.id === state.thread), title: new Date(t.updated_at).toLocaleString("en", { dateStyle: "medium", timeStyle: "short" }), onclick: () => { openThread(t.id); drawer(false); } }, t.title || "Untitled")))))) : [h("p", { class: "quiet" }, "Your conversations appear here.")]));
  } catch (e) { $("p-threads").replaceChildren(h("p", { class: "bad-text" }, e.message)); }
}
async function loadHarness() {
  try {
    state.harness = await get("/v1/admin/harness");
    const value = (v) => (Array.isArray(v) ? v.join(", ") || "none" : v && typeof v === "object" ? h("dl", { class: "rows" }, Object.entries(v).flatMap(([k, x]) => [h("dt", {}, k), h("dd", {}, value(x))])) : String(v ?? "none"));
    $("p-harness").replaceChildren(h("div", { class: "harness" }, Object.entries(state.harness).map(([k, v]) => h("section", {}, h("h3", {}, k.replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase())), h("div", {}, value(v))))));
  } catch (e) {
    state.harness = null;
    $("p-harness").replaceChildren(h("p", { class: "quiet" }, e.status === 403 ? "Only keys with the scope admin may see what this installation consists of." : e.status === 404 ? "features.harness_info is off." : e.message));
  }
}
function curl(run) {
  const quote = (s) => `'${s.replaceAll("'", "'\\''")}'`;
  const login = { api_key: ['-H "X-API-Key: $API_KEY"', `-H ${quote(`X-User-Id: ${state.login?.user}`)}`], token: ['-H "Authorization: Bearer $TOKEN"'], basic: ['-u "$API_USER"'], none: [`-H ${quote(`X-User-Id: ${state.login?.user}`)}`] }[state.login?.method] ?? [];
  const more = state.headers.filter((x) => x.on).map((x) => `-H ${quote(`${x.name}: ${SECRET.includes(x.name.toLowerCase()) ? "..." : x.value}`)}`);
  return [`curl -N ${new URL(API || "/", location.href).href.replace(/\/$/, "")}/v1/agents/${$("agent").value}/stream`, ...login, ...more, "-H 'Content-Type: application/json'", `-d ${quote(JSON.stringify({ input: message(run.input, run.images), ...ownPrompt($("agent").value) }))}`].join(" \\\n  ");
}
async function copy(button, text) {
  const before = [...button.childNodes];
  const drawn = button.classList.contains("icon");
  try { await navigator.clipboard.writeText(text); button.replaceChildren(drawn ? icon("check") : "Copied"); } catch { button.replaceChildren(drawn ? icon("cross") : "Not allowed here"); }
  setTimeout(() => button.replaceChildren(...before), 1500);
}
function download(run) {
  const url = URL.createObjectURL(new Blob([json({ run_id: run.id, status: run.status, input: run.input, output: run.text, usage: run.usage, events: run.events })], { type: "application/json" }));
  h("a", { href: url, download: `run-${run.id}.json` }).click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// --- tabs, views, theme ---

const tabs = [...document.querySelectorAll("[role=tab]")];
function tab(name, focus = false) {
  for (const t of tabs) {
    const on = t.id === `t-${name}`;
    t.setAttribute("aria-selected", String(on));
    t.tabIndex = on ? 0 : -1;
    $(t.getAttribute("aria-controls")).hidden = !on;
    if (on && focus) t.focus();
  }
  draw();
}
tabs.forEach((t, i) => {
  t.addEventListener("click", () => tab(t.id.slice(2)));
  t.addEventListener("keydown", (e) => { const by = { ArrowRight: 1, ArrowLeft: -1 }[e.key]; if (by) tab(tabs.at((i + by) % tabs.length).id.slice(2), true); });
});
const narrow = matchMedia("(max-width: 860px)");
/** The panel on the right. */
function details(open) {
  $("side").hidden = !open;
  document.querySelector("main").classList.toggle("with-side", open);
  $("toggle-side").setAttribute("aria-expanded", String(open));
  if (!narrow.matches) localStorage.setItem("playground-details", open ? "open" : "");
  draw();
}
$("toggle-side").addEventListener("click", () => details($("side").hidden));
$("hide-side").addEventListener("click", () => { details(false); $("toggle-side").focus(); });
/** The conversations on the left: beside the chat, or over it on a narrow screen. */
function drawer(open) {
  if (narrow.matches) { document.querySelector("main").classList.toggle("drawer", open); if (open) $("hide-threads").focus(); }
}
function threadsShown(open) {
  if (narrow.matches) return drawer(open);
  document.querySelector("main").classList.toggle("no-threads", !open);
  localStorage.setItem("playground-threads", open ? "" : "hidden");
}
$("show-threads").addEventListener("click", () => threadsShown(true));
$("hide-threads").addEventListener("click", () => { threadsShown(false); $("show-threads").focus(); });
document.querySelector("main").addEventListener("click", (e) => { if (e.target === e.currentTarget) drawer(false); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !document.querySelector("dialog[open]")) drawer(false); });
if (localStorage.getItem("playground-threads")) document.querySelector("main").classList.add("no-threads");
if (localStorage.getItem("playground-details") && !narrow.matches) details(true);
$("to-end").addEventListener("click", () => { stick = true; draw(); });
function theme(value) { document.documentElement.dataset.theme = value; }
theme(localStorage.getItem("playground-theme") ?? (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"));
$("theme").addEventListener("click", () => { const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark"; localStorage.setItem("playground-theme", next); theme(next); });

// --- headers of the client ---

const SECRET = ["authorization", "cookie", "proxy-authorization", "x-api-key"]; // a pattern such as * does not include them
const REFUSED = /^(?:accept(?:-.*)?|connection|content-.*|cookie|expect|forwarded|host|idempotency-key|keep-alive|last-event-id|origin|proxy-.*|referer|sec-.*|te|trailer|transfer-encoding|upgrade|user-agent|via)$/i; // of the browser or of one connection
const headerDialog = $("header-list");
const fits = (name, pattern) => pattern.toLowerCase() === name || (!SECRET.includes(name) && new RegExp(`^${pattern.toLowerCase().split("*").map((x) => x.replace(/[.+?^${}()|[\]\\]/g, "\\$&")).join(".*")}$`).test(name));
/** Who gets the header from the API, as far as this sign-in may know the configuration. */
function receivers(name) {
  const known = state.harness?.forward_headers;
  if (!known || !name) return null;
  const found = Object.entries(known).filter(([, patterns]) => patterns.some((p) => fits(name, p))).map(([who]) => who);
  return found.length ? `Passed on to ${found.join(", ")}` : `Passed on to nobody. Add it to forward_headers, such as mcp_servers.<name>.forward_headers: [${name}]`;
}
function headerRow({ name = "", value = "", on = true } = {}) {
  const note = h("small", { class: "quiet" });
  const tell = () => { note.textContent = receivers(key.value.trim().toLowerCase()) ?? ""; };
  const key = h("input", { name: "name", "aria-label": "Name", placeholder: "x-tenant-id", spellcheck: "false", autocomplete: "off", oninput: tell });
  const text = h("input", { name: "value", "aria-label": "Value", placeholder: "Value", spellcheck: "false", autocomplete: "off", type: $("show-values").checked ? "text" : "password" });
  const use = h("input", { type: "checkbox", name: "on", "aria-label": "Send this header" });
  key.value = name; text.value = value; use.checked = on;
  tell();
  const row = h("li", {}, use, key, text, h("button", { type: "button", class: "icon plain", "aria-label": "Remove this header", onclick: () => row.remove() }, icon("cross")), note);
  return row;
}
function drawHeaders() {
  const n = state.headers.filter((x) => x.on).length;
  $("headers").querySelector("span").textContent = n ? `${n} ${n === 1 ? "header" : "headers"}` : "Headers";
  $("headers").classList.toggle("on", n > 0);
}
$("headers").addEventListener("click", () => {
  $("headers-problem").hidden = true;
  $("show-values").checked = false;
  $("keep-headers").checked = localStorage.getItem("playground-headers") !== null;
  $("rows").replaceChildren(...(state.headers.length ? state.headers : [{}]).map(headerRow));
  headerDialog.showModal();
});
$("add-header").addEventListener("click", () => { const row = headerRow(); $("rows").append(row); row.querySelector("[name=name]").focus(); });
$("show-values").addEventListener("change", (e) => { for (const x of $("rows").querySelectorAll("[name=value]")) x.type = e.target.checked ? "text" : "password"; });
headerDialog.querySelector("form").addEventListener("submit", (e) => {
  if (e.submitter?.value === "cancel") return;
  const rows = [...$("rows").children].map((row) => ({ name: row.querySelector("[name=name]").value.trim(), value: row.querySelector("[name=value]").value.trim(), on: row.querySelector("[name=on]").checked })).filter((x) => x.name || x.value);
  const names = rows.map((x) => x.name.toLowerCase());
  const wrong = rows.map((x, i) => !/^[!#$%&'*+.^_`|~\w-]+$/.test(x.name) ? `"${x.name}" is not a name for a header.`
    : REFUSED.test(x.name) ? `Browsers and the API keep ${x.name} for themselves. Choose another name.`
    : !/^[\t\x20-\x7e\x80-\xff]*$/.test(x.value) ? `The value of ${x.name} has characters that a header cannot carry.`
    : names.indexOf(names[i]) !== i ? `${x.name} is there twice.` : null).find(Boolean);
  if (wrong) { e.preventDefault(); $("headers-problem").textContent = wrong; $("headers-problem").hidden = false; return; }
  state.headers = rows;
  const keep = $("keep-headers").checked;
  (keep ? localStorage : sessionStorage).setItem("playground-headers", JSON.stringify(rows));
  (keep ? sessionStorage : localStorage).removeItem("playground-headers");
  drawHeaders();
});
state.headers = parsed(sessionStorage.getItem("playground-headers") ?? localStorage.getItem("playground-headers") ?? "") ?? [];
drawHeaders();

// --- another system prompt ---

const promptDialog = $("prompt-editor");
const ownPrompt = (agent) => (state.prompts[agent] ? { system_prompt: state.prompts[agent] } : {});
let original = null; // the agent as the API has it
function drawPrompt() {
  const own = Boolean(state.prompts[$("agent").value]);
  $("prompt").querySelector("span").textContent = own ? "Prompt changed" : "System prompt";
  $("prompt").classList.toggle("on", own);
}
function promptProblem(text) { $("prompt-problem").textContent = text ?? ""; $("prompt-problem").hidden = !text; }
function keepPrompt(agent, text) {
  if (text) state.prompts[agent] = text; else delete state.prompts[agent];
  sessionStorage.setItem("playground-prompts", JSON.stringify(state.prompts));
  drawPrompt();
}
$("prompt").addEventListener("click", async () => {
  const agent = $("agent").value;
  $("problem").hidden = true;
  try {
    const answer = await request(`/v1/agents/${encodeURIComponent(agent)}`);
    original = { ...(await answer.json()), slug: agent };
  } catch (e) { return fail(e.status === 403 ? new Error("Only keys with the scope agents:read may see the system prompt.") : e); }
  $("prompt-note").textContent = `"Try here" uses the text for your next messages in this tab. "Save to the agent" makes version ${original.version + 1} for everybody. Both need the scope agents:write. The ground rules of the installation follow every prompt.`;
  $("prompt-text").value = state.prompts[agent] ?? original.config.system_prompt;
  promptProblem();
  promptDialog.showModal();
});
$("prompt-reset").addEventListener("click", () => { $("prompt-text").value = original.config.system_prompt; promptProblem(); });
promptDialog.querySelector("form").addEventListener("submit", async (e) => {
  if (e.submitter?.value === "cancel") return;
  e.preventDefault();
  const text = $("prompt-text").value.trim(), changed = text !== original.config.system_prompt.trim();
  if (!text) return promptProblem("An agent needs a system prompt.");
  if (e.submitter?.value === "save" && changed) {
    try {
      await request(`/v1/agents/${encodeURIComponent(original.slug)}`, { method: "PATCH", headers: { "If-Match": `"${original.version}"` }, body: { config: { system_prompt: text } } });
    } catch (problem) { return promptProblem(problem.status === 412 ? "Somebody else has changed the agent in the meantime. Copy your text and open this again." : problem.message); }
  }
  keepPrompt(original.slug, e.submitter?.value !== "save" && changed ? text : null);
  promptDialog.close();
});
state.prompts = parsed(sessionStorage.getItem("playground-prompts") ?? "") ?? {};

// --- sign in ---

const dialog = $("login"), form = dialog.querySelector("form");
const WAYS = { api_key: "API key", token: "Access token", basic: "User name and password", none: "Nobody signs in" };
const ways = [...new Set(PROVIDED.map((m) => (["jwt", "oidc", "oauth2"].includes(m) ? "token" : m)))];
$("method").append(...(ways.length ? ways : ["none"]).map((w) => h("option", { value: w }, WAYS[w])));
function fields() { for (const el of form.querySelectorAll("[data-for]")) el.hidden = !el.dataset.for.split(" ").includes($("method").value); }
$("method").addEventListener("change", fields);
function openLogin(problem) {
  fields();
  $("login-problem").textContent = problem ?? "";
  $("login-problem").hidden = !problem;
  if (!dialog.open) dialog.showModal();
}
form.addEventListener("submit", async (e) => {
  if (e.submitter?.value === "cancel") return;
  e.preventDefault();
  const f = Object.fromEntries(new FormData(form));
  const login = { method: f.method, key: f.key.trim(), token: f.token.trim(), name: f.name, password: f.password, user: f.user.trim() };
  try {
    await enter(login);
    sessionStorage.setItem("playground-login", JSON.stringify(login));
    dialog.close();
  } catch (error) { openLogin(error.message); }
});
async function enter(login) {
  const { data } = await get("/v1/agents?limit=100", { login });
  Object.assign(state, { login, agents: data });
  const before = $("agent").value;
  $("agent").replaceChildren(...data.map((a) => h("option", { value: a.slug }, a.name)));
  $("agent").value = data.find((a) => a.slug === before)?.slug ?? data.find((a) => a.slug === "assistant")?.slug ?? data[0]?.slug ?? "";
  drawPrompt();
  $("account").textContent = login.user && ["api_key", "none"].includes(login.method) ? login.user : login.name || "Signed in";
  $("account").title = "Change the sign-in";
  reset();
  await Promise.all([loadHarness(), loadThreads(), loadCapabilities()]);
  draw();
}
$("account").addEventListener("click", () => openLogin());
$("new").addEventListener("click", () => { reset(); drawer(false); draw(); $("input").focus(); });
$("agent").addEventListener("change", () => { reset(); draw(); drawPrompt(); });

// --- writing ---

const input = $("input");
input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("composer").requestSubmit(); } });
$("composer").addEventListener("submit", async (e) => {
  e.preventDefault();
  const run = [...state.runs.values()].at(-1);
  if (run && WORKING.includes(run.status)) return stop(run);
  const text = input.value.trim(), images = state.images;
  if (!state.login) return openLogin();
  if ((!text && !images.length) || run?.status === "interrupted" || uploading) return;
  input.value = "";
  state.images = [];
  drawImages();
  if (await send(text, images)) return;
  input.value = text;
  state.images = images;
  drawImages();
});

// --- images and speech, when the installation has them ---

async function loadCapabilities() {
  state.can = await get("/v1/capabilities").catch(() => ({}));
  $("attach").hidden = !state.can.images;
  $("files").accept = state.can.image_types?.join() ?? "";
  $("mic").hidden = !(state.can.transcription && navigator.mediaDevices && window.MediaRecorder); // offered over https and on localhost only
}
const pictures = new Map(); // the API wants the sign-in, which an <img> does not send
function picture(image, alt) {
  const el = h("img", { alt });
  if (!pictures.has(image.id)) pictures.set(image.id, request(`/v1/images/${image.id}`).then((r) => r.blob()).then((b) => URL.createObjectURL(b)));
  pictures.get(image.id).then((url) => { el.src = url; }, () => { pictures.delete(image.id); el.alt = `${alt} (not available)`; });
  return el;
}
let uploading = 0;
function drawImages() {
  $("images").hidden = !state.images.length;
  $("images").replaceChildren(...state.images.map((image, i) => h("li", {}, h("button", { type: "button", "aria-label": `Remove image ${i + 1}`, title: "Remove", onclick: () => { state.images = state.images.filter((x) => x !== image); drawImages(); } }, picture(image, "")))));
}
async function attach(files) {
  if (!state.can.images) return;
  $("problem").hidden = true;
  for (const file of [...files].filter((f) => f.type.startsWith("image/"))) {
    const body = new FormData();
    body.set("file", file);
    uploading++;
    try { state.images = [...state.images, await get("/v1/images", { method: "POST", body })]; } catch (e) { fail(e); } finally { uploading--; }
  }
  drawImages();
}
$("attach").addEventListener("click", () => $("files").click());
$("files").addEventListener("change", (e) => { attach([...e.target.files]); e.target.value = ""; });
input.addEventListener("paste", (e) => { if (e.clipboardData.files.length) attach(e.clipboardData.files); });
$("chat").addEventListener("dragover", (e) => { if (state.can.images) e.preventDefault(); });
$("chat").addEventListener("drop", (e) => { if (state.can.images) { e.preventDefault(); attach(e.dataTransfer.files); } });

let recorder = null;
$("mic").addEventListener("click", async () => {
  if (recorder) return recorder.stop();
  $("problem").hidden = true;
  let stream;
  try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); } catch { return fail("The microphone cannot be used. Allow it for this page in the settings of your browser."); }
  const pieces = [];
  recorder = new MediaRecorder(stream);
  recorder.addEventListener("dataavailable", (e) => pieces.push(e.data));
  recorder.addEventListener("stop", async () => {
    const type = recorder.mimeType, kind = type.split(";")[0].split("/")[1] || "webm";
    stream.getTracks().forEach((t) => t.stop());
    recorder = null;
    $("mic").setAttribute("aria-pressed", "false");
    $("mic").disabled = true;
    const body = new FormData();
    body.set("file", new File(pieces, `speech.${kind === "mp4" ? "m4a" : kind}`, { type }));
    try {
      const { text } = await get("/v1/audio/transcriptions", { method: "POST", body });
      input.value = [input.value.trim(), text.trim()].filter(Boolean).join(" ");
      input.focus();
    } catch (e) { fail(e); } finally { $("mic").disabled = false; }
  });
  recorder.start();
  $("mic").setAttribute("aria-pressed", "true");
});

function stopReading() {
  reading?.control.abort();
  reading?.player.pause();
  if (reading?.player.src) URL.revokeObjectURL(reading.player.src);
  reading = null;
  draw();
}
async function readAloud(run) {
  const again = reading?.id === run.id;
  stopReading();
  if (again) return;
  const mine = (reading = { id: run.id, player: new Audio(), control: new AbortController() });
  draw();
  try {
    const plain = h("div", {}, markdown(run.text).filter((el) => el.tagName !== "PRE")).textContent;
    const sound = await (await request("/v1/audio/speech", { method: "POST", signal: mine.control.signal, body: { input: plain } })).blob();
    if (reading !== mine) return;
    mine.player.src = URL.createObjectURL(sound);
    mine.player.addEventListener("ended", stopReading);
    await mine.player.play();
  } catch (e) { if (reading === mine) { stopReading(); fail(e); } }
}

const back = new URLSearchParams(location.search).has("state") ? location.href : null; // from a sign-in at an MCP server
if (back) history.replaceState(null, "", location.pathname + (sessionStorage.getItem("playground-back") ?? ""));
const wanted = location.hash.slice(1);
const connected = async () => { if (back) await request("/v1/mcp/callback", { method: "POST", body: { url: back } }).catch(fail); };
const saved = parsed(sessionStorage.getItem("playground-login") ?? "");
draw();
if (saved) enter(saved).then(connected).then(() => wanted && openThread(wanted)).catch((e) => openLogin(e.message));
else if (!ways.length) enter({ method: "none", user: "playground" }).catch(fail);
