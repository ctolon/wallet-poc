import "server-only";
import { readFileSync } from "node:fs";

/** A value, or the file it is in when `<NAME>_FILE` is set (container secrets). */
function secret(name: string): string {
  const file = process.env[`${name}_FILE`];
  const value = file ? readFileSync(file, "utf8").trim() : process.env[name];
  if (!value) throw new Error(`${name} or ${name}_FILE is not set`);
  return value;
}

/** Read when used, not when built: one image serves every environment. */
export const config = {
  get apiUrl() {
    return (process.env.API_URL ?? "http://127.0.0.1:8000").replace(/\/$/, "");
  },
  get apiKey() {
    return secret("API_KEY");
  },
  get sessionSecret() {
    return secret("SESSION_SECRET");
  },
  get siteUrl() {
    return process.env.SITE_URL?.replace(/\/$/, "") || null;
  },
  /** Names and patterns such as `x-tenant-id, x-corp-*`. Browsers can send any value: let the proxy in front set them. */
  get forwardHeaders() {
    return process.env.FORWARD_HEADERS ?? "";
  },
  get authMode(): "demo" | "oidc" {
    return process.env.AUTH_MODE === "oidc" ? "oidc" : "demo";
  },
  get oidc() {
    return {
      issuer: process.env.OIDC_ISSUER ?? "",
      clientId: process.env.OIDC_CLIENT_ID ?? "",
      clientSecret: process.env.OIDC_CLIENT_SECRET || undefined,
      scope: process.env.OIDC_SCOPE || "openid profile",
      userClaim: process.env.OIDC_USER_CLAIM || "sub",
      groupsClaim: process.env.OIDC_GROUPS_CLAIM || undefined,
      groupsMatch: process.env.OIDC_GROUPS_MATCH || "*",
    };
  },
};
