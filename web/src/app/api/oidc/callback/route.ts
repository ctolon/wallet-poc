import * as client from "openid-client";
import { config } from "@/lib/config";
import { groupsOf } from "@/lib/groups";
import { provider, siteUrl } from "@/lib/oidc";
import { begin, userSession, loginAttempt } from "@/lib/session";

export async function GET(request: Request) {
  if (config.authMode !== "oidc") return new Response(null, { status: 404 });
  let target = "/chat";
  try {
    const attempt = await loginAttempt();
    const { verifier, state, nonce } = attempt;
    attempt.destroy(); // one use only
    if (!verifier || !state || !nonce) throw new Error("no login was started in this browser");
    const answer = new URL(`${siteUrl()}/api/oidc/callback${new URL(request.url).search}`);
    const tokens = await client.authorizationCodeGrant(await provider(), answer, {
      pkceCodeVerifier: verifier,
      expectedState: state,
      expectedNonce: nonce,
      idTokenExpected: true,
    });
    const claims = tokens.claims();
    const userId = claims?.[config.oidc.userClaim];
    if (typeof userId !== "string" || !userId) throw new Error("the token names no user");
    const name = typeof claims?.name === "string" ? claims.name.slice(0, 80) : undefined;
    await begin(await userSession(), { userId, name, groups: groupsOf(claims, config.oidc.groupsClaim, config.oidc.groupsMatch) });
  } catch (error) {
    console.error("login failed:", error instanceof Error ? error.message : "unknown");
    target = "/login?error=login";
  }
  return new Response(null, { status: 303, headers: { Location: target } });
}
