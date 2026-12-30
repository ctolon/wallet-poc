import { config } from "@/lib/config";

export const dynamic = "force-dynamic";
/** Fails when a secret is missing, so a misconfigured container never becomes healthy. */
export function GET() {
  return Response.json({ status: config.apiKey && config.sessionSecret ? "ok" : "error" });
}
