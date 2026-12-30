import "server-only";
import * as client from "openid-client";
import { config } from "./config";

let cached: Promise<client.Configuration> | undefined;

/** The provider's addresses and keys, fetched once per process. A failure is not remembered. */
export function provider(): Promise<client.Configuration> {
  const { issuer, clientId, clientSecret } = config.oidc;
  const local = ["localhost", "127.0.0.1"].includes(new URL(issuer).hostname);
  cached ??= client
    .discovery(new URL(issuer), clientId, clientSecret, clientSecret ? undefined : client.None(), {
      execute: local ? [client.allowInsecureRequests] : [],
      timeout: 10,
    })
    .catch((error: unknown) => {
      cached = undefined;
      throw error;
    });
  return cached;
}

export function siteUrl(): string {
  if (!config.siteUrl) throw new Error("SITE_URL is required with AUTH_MODE=oidc");
  return config.siteUrl;
}

export async function logoutUrl(): Promise<string> {
  try {
    return client.buildEndSessionUrl(await provider(), { post_logout_redirect_uri: `${siteUrl()}/login` }).href;
  } catch {
    return "/login"; // the provider has no logout page
  }
}
