"use client";

import { AlertTriangle, CheckCircle2, Copy, Info, Moon, Sun, X, XCircle } from "lucide-react";
import { useEffect, useId, useRef, useState, type ComponentProps, type ReactNode } from "react";
import { ApiError } from "@/lib/api";

const cx = (...parts: (string | false | undefined)[]) => parts.filter(Boolean).join(" ");

const LOOK = {
  primary: "bg-brand text-on-brand hover:bg-brand-hover",
  secondary: "border border-control/60 bg-raised hover:bg-hover",
  quiet: "hover:bg-hover",
  danger: "border border-bad/50 bg-raised text-bad hover:bg-bad-bg",
};
export function Button({ look = "secondary", busy, className, children, disabled, ...rest }: ComponentProps<"button"> & { look?: keyof typeof LOOK; busy?: boolean }) {
  return (
    <button
      type="button"
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      className={cx("inline-flex min-h-10 items-center justify-center gap-2 rounded-lg px-4 font-semibold transition-colors duration-150 disabled:cursor-not-allowed disabled:opacity-55", LOOK[look], className)}
      {...rest}
    >
      {busy ? <span className="inline-flex gap-1" aria-hidden><Dot /><Dot /><Dot /></span> : null}
      {children}
    </button>
  );
}
const Dot = () => <span className="animate-caret size-1.5 rounded-full bg-current" />;

/** A square button with only an icon; the label is for screen readers and the tooltip. */
export function IconButton({ label, className, children, ...rest }: ComponentProps<"button"> & { label: string }) {
  return (
    <button type="button" aria-label={label} title={label} className={cx("inline-grid size-10 shrink-0 place-items-center rounded-lg text-muted transition-colors duration-150 hover:bg-hover hover:text-ink disabled:cursor-not-allowed disabled:opacity-50 [&_svg]:size-[18px]", className)} {...rest}>
      {children}
    </button>
  );
}

const CONTROL = "w-full rounded-lg border border-control bg-raised px-3 py-2 text-ink disabled:opacity-60 aria-invalid:border-bad";
type FieldProps = { label: string; hint?: string; error?: string };
export function Input({ label, hint, error, className, ...rest }: ComponentProps<"input"> & FieldProps) {
  const id = useId();
  return (
    <Field id={id} label={label} hint={hint} error={error}>
      <input id={id} aria-invalid={!!error} aria-describedby={hint || error ? `${id}-h` : undefined} className={cx(CONTROL, "min-h-10", className)} {...rest} />
    </Field>
  );
}
export function TextArea({ label, hint, error, className, ...rest }: ComponentProps<"textarea"> & FieldProps) {
  const id = useId();
  return (
    <Field id={id} label={label} hint={hint} error={error}>
      <textarea id={id} aria-invalid={!!error} aria-describedby={hint || error ? `${id}-h` : undefined} className={cx(CONTROL, className)} {...rest} />
    </Field>
  );
}
export function Select({ label, className, children, ...rest }: ComponentProps<"select"> & { label: string }) {
  const id = useId();
  return (
    <Field id={id} label={label}>
      <select id={id} className={cx(CONTROL, "min-h-10", className)} {...rest}>{children}</select>
    </Field>
  );
}
function Field({ id, label, hint, error, children }: FieldProps & { id: string; children: ReactNode }) {
  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className="block font-semibold">{label}</label>
      {children}
      {error || hint ? <p id={`${id}-h`} className={cx("text-sm", error ? "text-bad" : "text-muted")}>{error ?? hint}</p> : null}
    </div>
  );
}
export function Check({ label, hint, ...rest }: ComponentProps<"input"> & { label: string; hint?: string }) {
  return (
    <label className="flex cursor-pointer items-start gap-2.5 py-1">
      <input type="checkbox" className="mt-1 size-4" {...rest} />
      <span><span className="font-medium">{label}</span>{hint ? <span className="block text-sm text-muted">{hint}</span> : null}</span>
    </label>
  );
}

const TONE = {
  neutral: ["bg-panel text-ink", Info],
  good: ["bg-good-bg text-good", CheckCircle2],
  warn: ["bg-warn-bg text-warn", AlertTriangle],
  bad: ["bg-bad-bg text-bad", XCircle],
} as const;
export type Tone = keyof typeof TONE;
export function Badge({ tone = "neutral", children }: { tone?: Tone; children: ReactNode }) {
  const [color, Icon] = TONE[tone];
  return <span className={cx("inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-sm font-medium whitespace-nowrap", color)}>{tone === "neutral" ? null : <Icon className="size-3.5" aria-hidden />}{children}</span>;
}
export function Notice({ tone = "neutral", action, children }: { tone?: Tone; action?: ReactNode; children: ReactNode }) {
  const [color, Icon] = TONE[tone];
  return (
    <div role={tone === "bad" ? "alert" : "status"} className={cx("flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg px-4 py-3", color)}>
      <Icon className="size-[18px] shrink-0" aria-hidden />
      <div className="min-w-0 flex-1 basis-52 text-ink">{children}</div>
      {action}
    </div>
  );
}
export function Failure({ error, retry }: { error: unknown; retry?: () => void }) {
  const known = error instanceof ApiError;
  return (
    <Notice tone="bad" action={retry ? <Button onClick={retry}>Try again</Button> : null}>
      {known ? error.message : "Something unexpected went wrong."}
      {known && error.detail ? <span className="block text-sm text-muted" lang="en">{error.detail}</span> : null}
    </Notice>
  );
}
export function Skeleton({ rows = 4 }: { rows?: number }) {
  return (
    <div role="status" aria-label="Loading" className="space-y-3">
      {Array.from({ length: rows }, (_, i) => <div key={i} className={cx("animate-pulse rounded-md bg-hover h-5", i % 3 === 2 ? "w-2/3" : "w-full")} />)}
    </div>
  );
}
export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="rounded-xl border border-dashed px-6 py-10 text-center">
      <p className="font-semibold">{title}</p>
      {children ? <div className="mx-auto mt-1 max-w-[52ch] text-muted">{children}</div> : null}
    </div>
  );
}

export function Dialog({ open, onClose, title, children, side }: { open: boolean; onClose: () => void; title: string; children: ReactNode; side?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null);
  const id = useId();
  useEffect(() => {
    const d = ref.current;
    if (open && !d?.open) d?.showModal();
    if (!open && d?.open) d.close();
  }, [open]);
  return (
    <dialog
      ref={ref}
      aria-labelledby={id}
      // React lets `close` bubble, so an inner dialog would close this one. And when the page itself closed it, nobody has to be told.
      onClose={(e) => { if (open && e.target === e.currentTarget) onClose(); }}
      onClick={(e) => e.target === ref.current && ref.current.close()}
      className={cx("bg-raised text-ink", side ? "m-0 h-dvh max-h-none w-[min(20rem,88vw)]" : "m-auto max-h-[90dvh] w-[min(36rem,calc(100vw-2rem))] rounded-2xl shadow-card")}
    >
      {open ? (
        <div className={side ? "flex h-full flex-col" : "p-6"}>
          <div className={cx("flex items-center justify-between gap-4", side ? "px-4 pt-3" : "mb-4")}>
            <h2 id={id} className="text-lg font-bold">{title}</h2>
            <IconButton label="Close" onClick={() => ref.current?.close()}><X /></IconButton>
          </div>
          {children}
        </div>
      ) : null}
    </dialog>
  );
}

/** Asks before something that cannot be undone. With `word`, the person has to type it. */
export function Confirm({ open, onClose, title, action, onConfirm, busy, error, word, children }: {
  open: boolean; onClose: () => void; title: string; action: string; onConfirm: () => void; busy?: boolean; error?: unknown; word?: string; children: ReactNode;
}) {
  const [typed, setTyped] = useState("");
  return (
    <Dialog open={open} onClose={() => { setTyped(""); onClose(); }} title={title}>
      <div className="space-y-4">
        <div className="text-muted">{children}</div>
        {word ? <Input label={`Type ${word} to confirm`} value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" /> : null}
        {error ? <Failure error={error} /> : null}
        <div className="flex flex-wrap justify-end gap-2">
          <Button look="quiet" onClick={() => { setTyped(""); onClose(); }}>Cancel</Button>
          <Button look="danger" busy={busy} disabled={!!word && typed.trim() !== word} onClick={onConfirm}>{action}</Button>
        </div>
      </div>
    </Dialog>
  );
}

/** Something that is shown once, such as a new key. */
export function OneTimeSecret({ label, value }: { label: string; value: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <Notice tone="warn" action={<Button onClick={() => navigator.clipboard.writeText(value).then(() => setCopied(true), () => {})}><Copy className="size-4" aria-hidden />{copied ? "Copied" : "Copy"}</Button>}>
      <span className="font-semibold">{label}</span> is shown only now. Keep it in a safe place.
      <code className="mt-1 block font-mono text-sm break-all select-all">{value}</code>
    </Notice>
  );
}

export const Avatar = ({ name }: { name: string }) => (
  <span aria-hidden className="grid size-9 shrink-0 place-items-center rounded-full bg-tint text-sm font-semibold text-brand">{name.split(/[ .]/).map((x) => x[0]?.toUpperCase()).join("").slice(0, 2)}</span>
);

/** On or off, at once. */
export function Switch({ label, on, onChange }: { label: string; on: boolean; onChange: (on: boolean) => void }) {
  return (
    <button type="button" role="switch" aria-checked={on} onClick={() => onChange(!on)} className="flex min-h-10 items-center gap-2 rounded-lg px-2 text-sm font-medium hover:bg-hover">
      {label}
      <span aria-hidden className={cx("relative h-5 w-9 rounded-full transition-colors duration-150", on ? "bg-brand" : "bg-control")}><span className={cx("absolute top-0.5 left-0.5 size-4 rounded-full bg-bg transition-transform duration-150", on && "translate-x-4")} /></span>
    </button>
  );
}

export function ThemeButton() {
  const flip = () => {
    const root = document.documentElement;
    const next = root.dataset.theme === "dark" ? "light" : "dark";
    root.dataset.theme = next;
    document.cookie = `theme=${next}; path=/; max-age=31536000; samesite=lax`;
  };
  return (
    <IconButton label="Light/dark" onClick={flip}>
      <Moon className="[[data-theme=dark]_&]:hidden" /><Sun className="hidden [[data-theme=dark]_&]:block" />
    </IconButton>
  );
}

export function PageTitle({ title, action, children }: { title: string; action?: ReactNode; children?: ReactNode }) {
  return (
    <header className="mb-6 flex flex-wrap items-end justify-between gap-4">
      <div><h1 className="text-2xl font-bold tracking-tight">{title}</h1>{children ? <p className="mt-1 max-w-[65ch] text-muted">{children}</p> : null}</div>
      {action}
    </header>
  );
}
