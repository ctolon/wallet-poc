import "server-only";
import { config } from "./config";
import demoUsers from "./demo-users.json";
import { passedOn } from "./headers";
import { allowed, sameOrigin, type Role } from "./routes";
import { userSession, isOpen, renew, staffSession } from "./session";

const FORWARD = ["accept", "content-type", "idempotency-key", "if-match", "last-event-id"];
const OWNED = /^(runs|threads|images)(\/|$)|^agents\/[^/]+\/runs$/;
const RETURN = ["content-type", "content-disposition", "x-content-type-options", "etag", "retry-after", "x-run-id"];

export function problem(status: number, title: string): Response {
  return Response.json({ title, status }, { status, headers: { "Cache-Control": "no-store" } });
}

async function credentials(role: Role, path: string): Promise<Record<string, string> | null> {
  if (role === "user") {
    const session = await userSession();
    if (!session.userId || !isOpen(session)) return null;
    await renew(session);
    const groups: Record<string, string> = session.groups ? { "X-User-Groups": session.groups.join(",") } : {};
    // The assistant passes X-Wallet-User (name.surname) on to wallet-mcp, which shows the wallet of that person.
    return { "X-API-Key": config.apiKey, "X-User-Id": session.userId, "X-Wallet-User": session.userId, ...groups };
  }
  const session = await staffSession();
  if (!session.apiKey || !isOpen(session)) return null;
  await renew(session);
  // Trying an assistant needs somebody to own the conversation: every key has its own. The wallet is that of the first demo user.
  const owner: Record<string, string> = OWNED.test(path) ? { "X-User-Id": `staff-${session.apiKey.split("_")[1] ?? "key"}`, "X-Wallet-User": demoUsers[0]!.id } : {};
  return { "X-API-Key": session.apiKey, ...owner };
}

/** Passes a request on with the session's identity. The browser never sees a key and cannot name a user. */
export async function relay(role: Role, request: Request, segments: string[]): Promise<Response> {
  const path = segments.join("/");
  if (!allowed(role, request.method, path)) return problem(404, "not_found");
  if (request.method !== "GET" && !sameOrigin(request.headers, config.siteUrl)) return problem(403, "forbidden");
  const identity = await credentials(role, path);
  if (!identity) return problem(401, "unauthorized");

  const headers = new Headers(identity);
  for (const name of FORWARD) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }
  for (const [name, value] of passedOn(request.headers, config.forwardHeaders)) headers.set(name, value);
  let answer: Response;
  try {
    answer = await fetch(`${config.apiUrl}/v1/${path}${new URL(request.url).search}`, {
      method: request.method,
      headers,
      body: request.method === "GET" ? undefined : request.body,
      cache: "no-store",
      redirect: "error",
      signal: request.signal,
      duplex: "half",
    } as RequestInit);
  } catch {
    if (request.signal.aborted) return new Response(null, { status: 499 });
    return problem(503, "unavailable");
  }
  if (answer.status === 401) {
    // The user did nothing wrong when this server's own key is refused, and logging in again would not help.
    if (role === "user") {
      console.error("the API refused this server's key");
      return problem(503, "unavailable");
    }
    (await staffSession()).destroy(); // revoked or expired
    return problem(401, "unauthorized");
  }
  const out = new Headers({ "Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no" });
  for (const name of RETURN) {
    const value = answer.headers.get(name);
    if (value) out.set(name, value);
  }
  return new Response(answer.body, { status: answer.status, headers: out });
}
