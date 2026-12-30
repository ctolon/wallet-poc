"use client";

import { useState } from "react";
import { Button } from "./ui";

type Field = {
  type?: string; title?: string; description?: string; default?: unknown; format?: string; minimum?: number; maximum?: number; maxLength?: number;
  enum?: string[]; enumNames?: string[]; oneOf?: { const: string; title: string }[]; items?: Field & { anyOf?: { const: string; title: string }[] };
};
export type Form = { properties?: Record<string, Field>; required?: string[] };

function choices(f: Field): { value: string; label: string }[] {
  const titled = f.oneOf ?? (f as { anyOf?: { const: string; title: string }[] }).anyOf;
  return titled ? titled.map((o) => ({ value: o.const, label: o.title })) : (f.enum ?? []).map((value, i) => ({ value, label: f.enumNames?.[i] ?? value }));
}

const INPUT: Record<string, string> = { email: "email", uri: "url", date: "date", "date-time": "datetime-local" };
const BOX = "w-full rounded-lg border border-control bg-bg px-3 py-2";

/** The fields an MCP server asks for. The answer is JSON; the API checks it against the same form. */
export function FormFields({ form, busy, onSend, onSkip }: { form: Form; busy: boolean; onSend: (json: string) => void; onSkip: () => void }) {
  const fields = Object.entries(form.properties ?? {});
  const [values, setValues] = useState<Record<string, unknown>>(() => Object.fromEntries(fields.map(([name, f]) => [name, f.default ?? (f.type === "boolean" ? false : f.type === "array" ? [] : "")])));
  const set = (name: string, value: unknown) => setValues((v) => ({ ...v, [name]: value }));
  const send = () => {
    const filled = fields.filter(([name]) => values[name] !== "").map(([name, f]) => {
      const v = values[name];
      return [name, f.type === "integer" || f.type === "number" ? Number(v) : f.format === "date-time" ? new Date(String(v)).toISOString() : v];
    });
    onSend(JSON.stringify(Object.fromEntries(filled)));
  };
  return (
    <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); send(); }}>
      {fields.map(([name, f]) => {
        const required = form.required?.includes(name) ?? false;
        const label = <span className="font-medium">{f.title ?? name}{required ? "" : <span className="font-normal text-muted"> (optional)</span>}</span>;
        const about = f.description ? <span className="block text-sm text-muted">{f.description}</span> : null;
        if (f.type === "boolean") {
          return <label key={name} className="flex items-start gap-2"><input type="checkbox" className="mt-1" checked={values[name] === true} disabled={busy} onChange={(e) => set(name, e.target.checked)} /><span>{label}{about}</span></label>;
        }
        if (f.type === "array") {
          const chosen = values[name] as string[];
          return (
            <fieldset key={name} disabled={busy} className="space-y-1"><legend>{label}{about}</legend>
              {choices(f.items ?? {}).map((o) => <label key={o.value} className="flex items-center gap-2"><input type="checkbox" checked={chosen.includes(o.value)} onChange={(e) => set(name, e.target.checked ? [...chosen, o.value] : chosen.filter((x) => x !== o.value))} />{o.label}</label>)}
            </fieldset>
          );
        }
        const options = choices(f);
        return (
          <label key={name} className="block space-y-1">{label}{about}
            {options.length ? (
              <select className={BOX} value={String(values[name])} required={required} disabled={busy} onChange={(e) => set(name, e.target.value)}>
                <option value="">Choose</option>{options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
            ) : (
              <input className={BOX} type={f.type === "integer" || f.type === "number" ? "number" : INPUT[f.format ?? ""] ?? "text"} step={f.type === "number" ? "any" : undefined} min={f.minimum} max={f.maximum} maxLength={f.maxLength ?? 4000}
                value={String(values[name])} required={required} disabled={busy} onChange={(e) => set(name, e.target.value)} />
            )}
          </label>
        );
      })}
      <div className="flex gap-2"><Button look="primary" type="submit" busy={busy}>Send</Button><Button type="button" disabled={busy} onClick={onSkip}>Decline</Button></div>
    </form>
  );
}
