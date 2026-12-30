"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useCallback, useState } from "react";
import { compact, day, number, STATUS } from "@/lib/format";
import type { Agent, Page, RunStatus, Usage } from "@/lib/types";
import { Empty, Failure, PageTitle, Select, Skeleton } from "../ui";
import { staff, Table } from "./data";

type Day = { day: string; runs: number; failed: number; tokens: number };

/** One entry per day, also for days without traffic, so gaps look like gaps. */
export function perDay(usage: Usage): Day[] {
  const days = new Map<string, Day>();
  const last = Date.parse(usage.until.slice(0, 10));
  for (let t = Date.parse(usage.since.slice(0, 10)); t <= last; t += 86_400_000) {
    const key = new Date(t).toISOString().slice(0, 10);
    days.set(key, { day: key, runs: 0, failed: 0, tokens: 0 });
  }
  for (const row of usage.data) {
    const d = days.get(row.day.slice(0, 10));
    if (!d) continue;
    d.runs += row.runs;
    d.tokens += row.input_tokens + row.output_tokens;
    if (row.status === "failed") d.failed += row.runs;
  }
  return [...days.values()];
}

export function UsageView() {
  const [range, setRange] = useState(30);
  const usage = useQuery({
    queryKey: ["staff", "usage", range],
    placeholderData: keepPreviousData,
    queryFn: () => staff<Usage>(`admin/usage?since=${encodeURIComponent(new Date(Date.now() - (range - 1) * 86_400_000).toISOString().slice(0, 10) + "T00:00:00Z")}`),
  });
  const agents = useQuery({ queryKey: ["staff", "agents", "names"], queryFn: () => staff<Page<Agent>>("agents?limit=100") });
  const rows = usage.data?.data ?? [];
  const sum = (pick: (r: Usage["data"][number]) => number) => rows.reduce((n, r) => n + pick(r), 0);
  const days = usage.data ? perDay(usage.data) : [];
  const groups = new Map<string, { id: string; agent: string; status: RunStatus; runs: number; input: number; output: number }>();
  for (const r of rows) {
    const key = `${r.agent_id} ${r.status}`;
    const g = groups.get(key) ?? { id: key, agent: agents.data?.data.find((a) => a.id === r.agent_id)?.name ?? "Deleted assistant", status: r.status, runs: 0, input: 0, output: 0 };
    groups.set(key, { ...g, runs: g.runs + r.runs, input: g.input + r.input_tokens, output: g.output + r.output_tokens });
  }
  return (
    <>
      <PageTitle title="Usage" action={<div className="w-44"><Select label="Period" value={range} onChange={(e) => setRange(Number(e.target.value))}><option value={7}>Last 7 days</option><option value={30}>Last 30 days</option><option value={90}>Last 90 days</option></Select></div>} />
      {usage.isPending ? <Skeleton rows={8} /> : usage.isError ? <Failure error={usage.error} retry={() => usage.refetch()} /> : !rows.length ? (
        <Empty title="No conversations in this period">Daily answers and tokens appear here once users write.</Empty>
      ) : (
        <div className={`space-y-10 transition-opacity ${usage.isPlaceholderData ? "opacity-50" : ""}`}>
          <p className="max-w-[65ch] text-lg">
            In this period <strong className="tabular-nums">{number(sum((r) => r.runs))}</strong> answers were started, <strong className="tabular-nums">{number(sum((r) => (r.status === "failed" ? r.runs : 0)))}</strong> of them failed, and <strong className="tabular-nums">{number(sum((r) => r.input_tokens + r.output_tokens))}</strong> tokens were used.
          </p>
          <Columns title="Answers per day" days={days} value={(d) => d.runs} detail={(d) => (d.failed ? `${number(d.failed)} failed` : "none failed")} unit="answers" />
          <Columns title="Tokens per day" days={days} value={(d) => d.tokens} detail={(d) => `${number(d.runs)} answers`} unit="tokens" />
          <section className="space-y-3">
            <h2 className="text-lg font-bold">By assistant and result</h2>
            <Table label="Usage by assistant and result" rows={[...groups.values()].sort((a, b) => b.runs - a.runs)} id={(g) => g.id} columns={[
              { head: "Assistant", cell: (g) => g.agent }, { head: "Result", cell: (g) => STATUS[g.status] },
              { head: "Answers", right: true, cell: (g) => number(g.runs) }, { head: "Input tokens", right: true, cell: (g) => number(g.input) }, { head: "Output tokens", right: true, cell: (g) => number(g.output) },
            ]} />
          </section>
        </div>
      )}
    </>
  );
}

const H = 180, LEFT = 60, BOTTOM = 24, TOP = 12;

function Columns({ title, days, value, detail, unit }: { title: string; days: Day[]; value: (d: Day) => number; detail: (d: Day) => string; unit: string }) {
  const [at, setAt] = useState<number | null>(null);
  const [W, setW] = useState(900);
  // Drawn at its real width, so the labels keep their size on a phone.
  const frame = useCallback((el: HTMLElement | null) => {
    if (!el) return;
    const watch = new ResizeObserver(([entry]) => setW(Math.max(260, Math.round(entry!.contentRect.width))));
    watch.observe(el);
    return () => watch.disconnect();
  }, []);
  const top = scaleTop(Math.max(...days.map(value)));
  const band = (W - LEFT) / days.length;
  const width = Math.min(24, Math.max(2, band - 2));
  const y = (v: number) => TOP + (H - TOP - BOTTOM) * (1 - v / top);
  const every = Math.ceil((days.length * 56) / (W - LEFT));
  const chosen = at === null ? null : days[at];
  return (
    <figure ref={frame}>
      <figcaption className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-lg font-bold">{title}</h2>
        <span className="min-h-6 text-sm text-muted" aria-live="polite">
          {chosen ? <><strong className="text-ink tabular-nums">{number(value(chosen))}</strong> {unit} · {detail(chosen)} · {day(chosen.day)}</> : "Point at a day for details"}
        </span>
      </figcaption>
      <svg viewBox={`0 0 ${W} ${H}`} className="block w-full" role="group" aria-label={title} onPointerLeave={() => setAt(null)}>
        {[0, top / 2, top].map((v) => (
          <g key={v}>
            <line x1={LEFT} x2={W} y1={y(v)} y2={y(v)} className="stroke-line" strokeWidth="1" />
            <text x={LEFT - 8} y={y(v) + 4} textAnchor="end" className="fill-muted text-[12px] tabular-nums">{v < 1_000_000 ? number(v) : compact(v)}</text>
          </g>
        ))}
        {days.map((d, i) => {
          const v = value(d), x = LEFT + band * i + (band - width) / 2, h = y(0) - y(v), r = Math.min(4, h, width / 2);
          return (
            <g key={d.day} tabIndex={v ? 0 : undefined} role={v ? "img" : undefined} aria-label={v ? `${day(d.day)}: ${number(v)} ${unit}, ${detail(d)}` : undefined} onPointerEnter={() => setAt(i)} onFocus={() => setAt(i)} onBlur={() => setAt(null)} className="outline-none">
              <rect x={LEFT + band * i} y={TOP} width={band} height={H - TOP - BOTTOM} className={at === i ? "fill-hover" : "fill-transparent"} />
              {v ? <path d={`M${x} ${y(0)}v${-(h - r)}q0 ${-r} ${r} ${-r}h${width - 2 * r}q${r} 0 ${r} ${r}v${h - r}z`} className="fill-brand" /> : null}
              {i % every === 0 ? <text x={LEFT + band * (i + 0.5)} y={H - 6} textAnchor="middle" className="fill-muted text-[12px]">{day(d.day)}</text> : null}
            </g>
          );
        })}
      </svg>
    </figure>
  );
}

/** The next even round number, so the middle line is a whole number too. */
export function scaleTop(max: number): number {
  if (max <= 2) return 2;
  const power = 10 ** Math.floor(Math.log10(max));
  const step = [1, 2, 3, 4, 5, 6, 8, 10].find((s) => s * power >= max && (s * power) % 2 === 0)!;
  return Math.max(2, step * power);
}
