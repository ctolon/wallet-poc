import { applyEvent, isWorking, type Live } from "./live";
import { readEvents } from "./sse";

export class ApiError extends Error {
  constructor(readonly status: number, readonly code: string, readonly detail: string, readonly retryAfter: number) {
    super(text(status, code));
  }
}

function text(status: number, code: string): string {
  if (code === "demo_login_is_local") return "The demo login only works on this computer. Turn on oidc for a real address.";
  if (code === "invalid_key") return "This key is not valid. Check that it was copied completely.";
  if (code === "microphone") return "The microphone cannot be used. Allow it for this page in the settings of your browser.";
  if (status === 0) return "No connection. Check your internet and try again.";
  if (status === 401) return "Your session has ended. Log in again.";
  if (status === 403) return "You are not allowed to do this.";
  if (status === 404) return "This record was not found.";
  if (status === 409) return "This record is in use at the moment. Try again shortly.";
  if (status === 412) return "The record changed while you were editing. Reload the page and try again.";
  if (status === 413) return "This is too large.";
  if (status === 422 || status === 400) return "This input is not valid.";
  if (status === 429) return "Too many requests, or your daily limit is reached. Wait a little and try again.";
  return "The service cannot be reached at the moment. Try again shortly.";
}

export type Area = "user" | "staff";
export const BASE: Record<Area, string> = { user: "/api/v1/", staff: "/api/staff/v1/" };
const LOGIN: Record<Area, string> = { user: "/login", staff: "/admin/login" };

async function send(url: string, init: RequestInit = {}): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(url, init);
  } catch (error) {
    if (init.signal?.aborted) throw error;
    throw new ApiError(0, "network", "", 0);
  }
  if (response.ok) return response;
  const body = (await response.json().catch(() => ({}))) as { title?: string; detail?: string };
  const wait = Number(response.headers.get("retry-after")) || 0;
  throw new ApiError(response.status, body.title ?? "", body.detail ?? "", wait);
}

type Options = { method?: string; body?: unknown; headers?: Record<string, string>; signal?: AbortSignal };

function ask(url: string, { method = "GET", body, headers, signal }: Options = {}): Promise<Response> {
  const form = body instanceof FormData;
  return send(url, {
    method,
    signal,
    headers: { ...(body === undefined || form ? {} : { "Content-Type": "application/json" }), ...headers },
    body: body === undefined ? undefined : form ? body : JSON.stringify(body),
  });
}

async function read<T>(response: Response): Promise<T> {
  return (response.status === 204 ? undefined : await response.json()) as T;
}

/** For the addresses of this server itself. */
export const call = async <T>(url: string, options?: Options): Promise<T> => read<T>(await ask(url, options));

export const api = async <T>(area: Area, path: string, options?: Options): Promise<T> => read<T>(await raw(area, path, options));

export async function raw(area: Area, path: string, options?: Options): Promise<Response> {
  try {
    return await ask(BASE[area] + path, options);
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) window.location.assign(LOGIN[area]);
    throw error;
  }
}

const pause = (ms: number, signal: AbortSignal) =>
  new Promise<void>((resolve) => {
    const timer = setTimeout(resolve, ms);
    signal.addEventListener("abort", () => (clearTimeout(timer), resolve()), { once: true });
  });

/** Follows a run until it ends or asks for a decision. Dropped connections continue after the last event seen. */
export async function follow(area: Area, start: Live, onChange: (live: Live) => void, signal: AbortSignal): Promise<Live> {
  let live = start;
  let failures = 0;
  let first = true;
  while (!signal.aborted) {
    try {
      const headers: HeadersInit = live.lastEventId ? { "Last-Event-ID": live.lastEventId } : {};
      const response = await send(`${BASE[area]}runs/${live.runId}/events`, { headers, signal });
      for await (const event of readEvents(response.body!)) {
        failures = 0;
        first = false;
        live = applyEvent(live, event);
        onChange(live);
      }
      if (!first && !isWorking(live.status)) return live;
    } catch (error) {
      if (signal.aborted) break;
      if (error instanceof ApiError && [401, 403, 404].includes(error.status)) throw error;
      if (++failures > 8) throw error instanceof ApiError ? error : new ApiError(0, "network", "", 0);
      if (error instanceof ApiError && error.retryAfter) await pause(error.retryAfter * 1000, signal);
    }
    await pause(Math.min(500 * 2 ** failures, 10_000), signal);
  }
  return live;
}
