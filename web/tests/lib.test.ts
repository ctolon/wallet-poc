import { afterEach, describe, expect, it, vi } from "vitest";
import { config } from "@/lib/config";
import { follow } from "@/lib/api";
import { countdown, when } from "@/lib/format";
import { applyEvent, startLive, type Live } from "@/lib/live";
import { groupsOf } from "@/lib/groups";
import { passedOn } from "@/lib/headers";
import { allowed, sameOrigin } from "@/lib/routes";
import { fileName, spoken } from "@/lib/media";
import { readEvents, type ServerEvent } from "@/lib/sse";
import { describe as words, stepLabel } from "@/lib/tools";
import { passages } from "@/lib/trace";

const bytes = (text: string, size: number) => {
  const all = new TextEncoder().encode(text);
  return new ReadableStream<Uint8Array>({
    start(c) {
      for (let i = 0; i < all.length; i += size) c.enqueue(all.slice(i, i + size));
      c.close();
    },
  });
};
const collect = async (body: ReadableStream<Uint8Array>) => {
  const out: ServerEvent[] = [];
  for await (const e of readEvents(body)) out.push(e);
  return out;
};
const frame = (id: string, type: string, data: object) => `id: ${id}\r\nevent: ${type}\r\ndata: ${JSON.stringify(data)}\r\n\r\n`;

describe("length of a session", () => {
  afterEach(() => vi.unstubAllEnvs());
  it("can be set", () => {
    expect([config.sessionIdle, config.sessionLongest]).toEqual([1800, 43200]);
    vi.stubEnv("SESSION_IDLE_MINUTES", "5");
    vi.stubEnv("SESSION_MAX_HOURS", "");
    expect([config.sessionIdle, config.sessionLongest]).toEqual([300, 43200]);
    vi.stubEnv("SESSION_IDLE_MINUTES", "soon");
    expect(() => config.sessionIdle).toThrow("SESSION_IDLE_MINUTES");
  });
});

describe("event stream", () => {
  it.each([1, 2, 3, 7, 1000])("survives being cut into pieces of %i bytes", async (size) => {
    const text = `: ping\r\n\r\n${frame("1-0", "message.delta", { text: "Café – 5 € 🙂" })}${frame("2-0", "run.succeeded", { output: "a\nb" })}`;
    const events = await collect(bytes(text, size));
    expect(events.map((e) => [e.id, e.type])).toEqual([["1-0", "message.delta"], ["2-0", "run.succeeded"]]);
    expect(events[0]?.data.text).toBe("Café – 5 € 🙂");
  });
  it("drops an unfinished event", async () => expect(await collect(bytes('event: x\ndata: {"a":1}\n', 5))).toEqual([]));
});

describe("a followed run", () => {
  const play = (events: [string, object][], live: Live = startLive("r")) =>
    events.reduce((l, [type, data], i) => applyEvent(l, { id: `${i}`, type, data: data as Record<string, unknown> }), live);

  it("starts the text again when the run is taken over or resumed", () => {
    const live = play([["run.started", {}], ["message.delta", { text: "half" }], ["run.started", {}], ["message.delta", { text: "whole" }]]);
    expect(live.text).toBe("whole");
  });
  it("shows and clears the question", () => {
    const asked = play([["run.started", {}], ["run.interrupted", { approvals: [{ id: "a" }] }]]);
    expect([asked.status, asked.approvals.length]).toEqual(["interrupted", 1]);
    expect(play([["run.started", {}]], asked).approvals).toEqual([]);
  });
  it("keeps every step and source once", () => {
    const s = { document_id: "d", source: "a.md", text: "t" };
    const live = play([
      ["tool.started", { call_id: "1", tool: "hello_world" }], ["tool.completed", { call_id: "1", status: "error" }],
      ["sources", { sources: [s] }], ["sources", { sources: [s] }],
    ]);
    expect(live.steps).toEqual([{ id: "1", tool: "hello_world", state: "failed" }]);
    expect(live.sources).toHaveLength(1);
  });
});

describe("what operators see of a run", () => {
  const play = (events: [string, object][]) => events.reduce((l, [type, data]) => applyEvent(l, { id: null, type, data: data as Record<string, unknown> }), startLive("r"));
  it("puts reasoning, calls and results together", () => {
    const { trace } = play([
      ["trace.model.started", { id: "m1", model: "qwen", prompt: [{ role: "user", text: "hi" }] }],
      ["trace.reasoning", { id: "m1", text: "I should " }], ["trace.reasoning", { id: "m1", text: "search." }],
      ["trace.model.completed", { id: "m1", seconds: 0.5, input_tokens: 10, output_tokens: 2 }],
      ["tool.started", { call_id: "c", tool: "search_knowledge" }], ["trace.call", { call_id: "c", tool: "search_knowledge", args: { query: "x" }, at: 5 }],
      ["tool.completed", { call_id: "c", status: "error" }], ["trace.result", { call_id: "c", tool: "search_knowledge", text: "no", at: 7 }],
      ["trace.guardrail", { rule: "injection", text: "refused" }],
    ]);
    expect(trace.map((s) => [s.kind, s.name, s.state, s.seconds])).toEqual([["model", "qwen", "done", 0.5], ["tool", "search_knowledge", "failed", 2], ["guardrail", "Guardrail", "failed", undefined]]);
    expect([trace[0]?.thought, trace[1]?.args, trace[1]?.result, trace[2]?.note]).toEqual(["I should search.", { query: "x" }, "no", "injection: refused"]);
  });
  it("gives the context to the model call it was assembled for", () => {
    const sources = [{ name: "memories", tokens: 5, of: 9 }];
    const { trace } = play([["trace.context", { sources, limit: 100 }], ["trace.model.started", { id: "m1", model: "qwen", prompt: [], tokens: { system: 12, conversation: 3 } }], ["trace.guardrail", { place: "output", rule: "r", text: "1 part was removed" }]]);
    expect(trace.map((s) => [s.name, s.state])).toEqual([["qwen", "running"], ["Guardrail on the answer", "done"]]);
    expect([trace[0]?.context, trace[0]?.sent]).toEqual([sources, { system: 12, conversation: 3 }]);
  });
  it("stays empty for users", () => expect(play([["tool.started", { call_id: "c", tool: "x" }], ["tool.completed", { call_id: "c" }]]).trace).toEqual([]));
  it("recognises passages", () => expect([passages('[{"text":"a","source":"b"}]')?.length, passages("[1]"), passages("[]"), passages("{}"), passages("x")]).toEqual([1, null, null, null, null]));
});

describe("groups of a token", () => {
  const claims = { groups: ["hr", "app-it", "a,b", "*", 7, "hr"], roles: "one two", realm: { roles: ["x"] } };
  it.each([
    [undefined, "*", undefined],
    ["groups", "*", ["hr", "app-it"]],
    ["groups", "app-*", ["app-it"]],
    ["roles", "*", ["one", "two"]],
    ["realm.roles", "*", ["x"]],
    ["missing", "*", []],
  ])("%s, %s", (claim, match, expected) => expect(groupsOf(claims, claim, match)).toEqual(expected));
  it("gives none rather than a cookie that is too large", () =>
    expect(groupsOf({ groups: Array.from({ length: 200 }, (_, i) => `a-long-group-${i}`) }, "groups", "*")).toEqual([]));
});

describe("headers that travel on", () => {
  const sent = new Headers({ "X-Tenant-Id": "7", "X-Corp-Team": "a", "X-Api-Key": "k", "X-User-Id": "u", Cookie: "c", Authorization: "a", "X-Forwarded-For": "1", Accept: "x" });
  const names = (list: string) => passedOn(sent, list).map(([name]) => name).sort();
  it("passes only what is named", () => {
    expect(names("")).toEqual([]);
    expect(names("X-Tenant-Id, x-corp-*")).toEqual(["x-corp-team", "x-tenant-id"]);
    expect(names("x.tenant.id")).toEqual([]);
  });
  it("never passes an identity", () => {
    expect(names("*")).toEqual(["accept", "x-corp-team", "x-tenant-id"]);
    expect(names("cookie authorization x-api-key x-user-id")).toEqual([]);
  });
});

describe("following with a bad connection", () => {
  afterEach(() => vi.unstubAllGlobals());
  it("continues after the last event and shows nothing twice", async () => {
    const seen: (string | undefined)[] = [];
    const answers = [
      () => new Response(bytes(frame("1", "run.started", {}) + frame("2", "message.delta", { text: "Mor" }), 9)),
      () => { throw new TypeError("network"); },
      () => new Response(bytes(frame("3", "message.delta", { text: "ning" }) + frame("4", "run.succeeded", { output: "Morning" }), 9)),
    ];
    vi.stubGlobal("fetch", async (_: string, init: RequestInit) => {
      seen.push((init.headers as Record<string, string>)["Last-Event-ID"]);
      return answers.shift()!();
    });
    const texts: string[] = [];
    const end = await follow("user", startLive("r"), (l) => texts.push(l.text), new AbortController().signal);
    expect(seen).toEqual([undefined, "2", "2"]);
    expect([end.status, end.text]).toEqual(["succeeded", "Morning"]);
    expect(texts).toEqual(["", "Mor", "Morning", "Morning"]);
  });
});

describe("what the browser may reach", () => {
  it.each([
    ["user", "GET", "threads", true], ["user", "POST", "agents/assistant/runs", true],
    ["user", "GET", "runs/01a2c0af-9f58-7b38-87e4-ac7b08799eaa/events", true],
    ["user", "GET", "admin/audit-logs", false], ["user", "GET", "agents/assistant", false],
    ["user", "GET", "threads/x/state", false], ["user", "GET", "threads/../admin/usage", false],
    ["user", "GET", "threads/%2e%2e", false], ["user", "POST", "agents", false], ["user", "GET", "runs/a\n", false],
    ["staff", "GET", "admin/usage", true], ["staff", "POST", "agents/assistant/runs", true], ["staff", "GET", "threads", false], ["staff", "DELETE", "threads/1", false], ["staff", "GET", "threads", false],
    ["staff", "POST", "privacy/erase", false],
    ["staff", "GET", "flows/9f2c/history", true], ["staff", "POST", "flows/9f2c/actions/9f2c.send.2.1/settle", true], ["user", "GET", "flows", false], ["user", "POST", "flows/9f2c/resume", false],
  ] as const)("%s %s %s: %s", (role, method, path, ok) => expect(allowed(role, method, path)).toBe(ok));

  it.each([
    [{ origin: "https://a.example", "sec-fetch-site": "same-origin" }, "https://a.example", true],
    [{ origin: "https://evil.example", "sec-fetch-site": "cross-site" }, "https://a.example", false],
    [{ origin: "https://evil.example" }, "https://a.example", false],
    [{ origin: "https://b.a.example", "sec-fetch-site": "same-site" }, "https://a.example", false],
    [{ origin: "http://localhost:3100", host: "localhost:3100" }, null, true],
    [{ origin: "null", host: "localhost:3100" }, null, false],
    [{}, null, false],
  ])("origin %o", (headers, site, ok) => expect(sameOrigin(new Headers(headers as Record<string, string>), site)).toBe(ok));
});

describe("formats", () => {
  it("writes time as in Istanbul", () => {
    expect(countdown(61_000)).toBe("1:01");
    const now = Date.parse("2026-12-29T21:30:00Z"); // already the 30th in Istanbul
    expect(when("2026-12-29T20:00:00Z", now)).toBe("Yesterday");
  });
});

describe("tools", () => {
  it("shows every argument, known ones first", () => {
    expect(words("send_message", { extra: 1, text: "Morning", to: "a@example.com" })).toEqual({
      title: "Send a message", approve: "Send the message", rows: [["To", "a@example.com"], ["Message", "Morning"], ["Extra", "1"]],
    });
  });
  it("has words for a tool it does not know", () => {
    expect(words("book_room", { room_id: "7", note: null })).toEqual({ title: "Book room", approve: "Approve", rows: [["Room id", "7"]] });
    expect([stepLabel("task"), stepLabel("book_room"), stepLabel("list_directory")]).toEqual([null, "Looking something up", "Looking at files"]);
  });
});

describe("speech", () => {
  it("names a recording as the service expects", () =>
    expect(["audio/webm;codecs=opus", "audio/mp4", "audio/ogg", ""].map(fileName)).toEqual(["speech.webm", "speech.m4a", "speech.ogg", "speech.webm"]));
  it("reads words, not signs", () =>
    expect(spoken("# Prices\n\n- A **pen** is [here](https://x.y/z)\n\n```js\nlet a;\n```\n1 < 2").split(/\s+/).join(" ")).toBe("Prices A pen is here 1 < 2"));
});
