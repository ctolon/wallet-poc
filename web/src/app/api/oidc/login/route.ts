import * as client from "openid-client";
import { config } from "@/lib/config";
import { provider, siteUrl } from "@/lib/oidc";
import { loginAttempt } from "@/lib/session";

export async function GET() {
  if (config.authMode !== "oidc") return new Response(null, { status: 404 });
  let target: string;
  try {
    const attempt = await loginAttempt();
    attempt.verifier = client.randomPKCECodeVerifier();
    attempt.state = client.randomState();
    attempt.nonce = client.randomNonce();
    await attempt.save();
    target = client.buildAuthorizationUrl(await provider(), {
      redirect_uri: `${siteUrl()}/api/oidc/callback`,
      scope: config.oidc.scope,
      code_challenge: await client.calculatePKCECodeChallenge(attempt.verifier),
      code_challenge_method: "S256",
      state: attempt.state,
      nonce: attempt.nonce,
    }).href;
  } catch (error) {
    console.error("login could not start:", error instanceof Error ? error.message : "unknown");
    target = "/login?error=connection";
  }
  return new Response(null, { status: 303, headers: { Location: target } });
}
