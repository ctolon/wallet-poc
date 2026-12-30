import { problem } from "@/lib/bff";
import { config } from "@/lib/config";
import { sameOrigin } from "@/lib/routes";
import { begin, staffSession } from "@/lib/session";

export async function POST(request: Request) {
  if (!sameOrigin(request.headers, config.siteUrl)) return problem(403, "forbidden");
  const body: unknown = await request.json().catch(() => null);
  const apiKey = (body as { apiKey?: unknown } | null)?.apiKey;
  if (typeof apiKey !== "string" || !/^abk_[\w-]{20,200}$/.test(apiKey)) return problem(401, "invalid_key");
  const check = await fetch(`${config.apiUrl}/v1/admin/features`, { headers: { "X-API-Key": apiKey }, cache: "no-store" }).catch(
    () => null,
  );
  if (check?.status === 403) return problem(403, "forbidden");
  if (check?.status === 401) return problem(401, "invalid_key");
  if (!check?.ok) return problem(check?.status === 429 ? 429 : 503, "unavailable"); // which says nothing about the key
  await begin(await staffSession(), { apiKey });
  return Response.json({ ok: true });
}

export async function DELETE(request: Request) {
  if (!sameOrigin(request.headers, config.siteUrl)) return problem(403, "forbidden");
  (await staffSession()).destroy();
  return Response.json({ next: "/admin/login" });
}
