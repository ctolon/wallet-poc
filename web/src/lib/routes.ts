/** What the browser may ask the API for. Everything else is refused here, whatever the key would allow. */
type Rule = [methods: string, path: RegExp];
const ID = "[A-Za-z0-9-]{1,80}";
const rule = (methods: string, path: string): Rule => [methods, new RegExp(`^${path.replaceAll(":id", ID)}$`)];

const USER: Rule[] = [
  rule("GET", "agents"),
  rule("POST", "agents/:id/runs"),
  rule("GET", "runs(/:id)?"),
  rule("GET", "runs/:id/events"),
  rule("POST", "runs/:id/(cancel|resume|feedback)"),
  rule("GET", "threads"),
  rule("GET PATCH DELETE", "threads/:id"),
  rule("POST", "threads/:id/branch"),
  rule("GET", "artifacts"),
  rule("GET", "artifacts/:id/content"),
  rule("GET", "threads/:id/messages"),
  rule("GET", "capabilities"),
  rule("POST", "images"),
  rule("GET", "images/:id"),
  rule("POST", "audio/(transcriptions|speech)"),
  rule("GET DELETE", "memories"),
  rule("DELETE", "memories/:id"),
  rule("POST", "privacy/(export|erase)"),
  rule("GET", "mcp/servers"),
  rule("POST", "mcp/callback"),
  rule("POST", "mcp/servers/[^/]+/connect"),
  rule("PUT", "mcp/servers/[^/]+/key"),
  rule("DELETE", "mcp/servers/[^/]+/connection"),
];

const STAFF: Rule[] = [
  rule("GET", "admin/(audit-logs|usage|feedback|features|tools)"),
  rule("GET POST", "admin/api-keys"),
  rule("DELETE", "admin/api-keys/:id"),
  rule("POST", "admin/api-keys/:id/rotate"),
  rule("GET POST", "agents"),
  rule("GET PATCH DELETE", "agents/:id"),
  rule("GET", "agents/:id/versions"),
  rule("GET", "flows(/:id(/history)?)?"),
  rule("POST", "flows/:id/(edit|resume|close)"),
  rule("POST", "flows/:id/actions/[^/]+/settle"),
  rule("POST", "flows/proposals/:id/(approve|reject)"),
  // trying an assistant
  rule("POST", "agents/:id/runs"),
  rule("GET", "runs(/:id)?"),
  rule("GET", "runs/:id/events"),
  rule("POST", "runs/:id/(cancel|resume|feedback)"),
  rule("GET", "threads/:id/messages"),
  rule("GET", "capabilities"),
  rule("POST", "images"),
  rule("GET", "images/:id"),
  rule("POST", "audio/(transcriptions|speech)"),
  rule("POST", "agents/:id/rollback"),
  rule("GET POST", "knowledge-bases"),
  rule("GET PATCH DELETE", "knowledge-bases/:id"),
  rule("POST", "knowledge-bases/:id/reindex"),
  rule("GET", "document-sources"),
  rule("POST", "document-sources/[^/]+/sync"),
  rule("GET POST", "knowledge-bases/:id/documents"),
  rule("DELETE", "knowledge-bases/:id/documents/:id"),
  rule("POST", "knowledge-bases/:id/search"),
  rule("POST", "files"),
  rule("DELETE", "files/:id"),
  rule("GET POST", "webhooks"),
  rule("DELETE", "webhooks/:id"),
];

export type Role = "user" | "staff";

export function allowed(role: Role, method: string, path: string): boolean {
  const rules = role === "user" ? USER : STAFF;
  return rules.some(([methods, pattern]) => methods.split(" ").includes(method) && pattern.test(path));
}

/** Requests that change something must come from our own pages. */
export function sameOrigin(headers: Headers, siteUrl: string | null): boolean {
  const site = headers.get("sec-fetch-site");
  if (site && site !== "same-origin") return false;
  const origin = headers.get("origin");
  if (!origin) return site === "same-origin";
  if (siteUrl) return origin === new URL(siteUrl).origin;
  return URL.canParse(origin) && new URL(origin).host === headers.get("host");
}
