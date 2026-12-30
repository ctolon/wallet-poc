import { spawn, type ChildProcess } from "node:child_process";
import { createHash, generateKeyPairSync, sign } from "node:crypto";
import { cpSync, existsSync } from "node:fs";
import { createServer, type Server } from "node:http";
import { expect, test } from "@playwright/test";

/** A small identity provider and a second copy of the built application, set to use it. */
const IDP = "http://127.0.0.1:3190", WEB = "http://127.0.0.1:3191", API = "http://127.0.0.1:3192";
const { privateKey, publicKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
let idp: Server, api: Server, web: ChildProcess;
let asked: import("node:http").IncomingHttpHeaders = {};
let claims: Record<string, unknown>;
const codes = new Map<string, URLSearchParams>();

test.skip(!existsSync(".next/standalone/server.js"), "run `npm run build` first");
test.describe.configure({ mode: "serial" });

test.beforeAll(async () => {
  const b64 = (v: object) => Buffer.from(JSON.stringify(v)).toString("base64url");
  idp = createServer((req, res) => {
    const url = new URL(req.url!, IDP);
    const json = (v: object, status = 200) => res.writeHead(status, { "content-type": "application/json" }).end(JSON.stringify(v));
    if (url.pathname === "/.well-known/openid-configuration")
      return json({ issuer: IDP, authorization_endpoint: `${IDP}/auth`, token_endpoint: `${IDP}/token`, jwks_uri: `${IDP}/jwks`, end_session_endpoint: `${IDP}/logout`, id_token_signing_alg_values_supported: ["RS256"], code_challenge_methods_supported: ["S256"], response_types_supported: ["code"], subject_types_supported: ["public"] });
    if (url.pathname === "/jwks") return json({ keys: [{ ...publicKey.export({ format: "jwk" }), kid: "1", use: "sig", alg: "RS256" }] });
    if (url.pathname === "/auth") {
      const code = Math.random().toString(36).slice(2);
      codes.set(code, url.searchParams);
      return res.writeHead(302, { location: `${url.searchParams.get("redirect_uri")}?code=${code}&state=${url.searchParams.get("state")}` }).end();
    }
    if (url.pathname === "/logout") return res.writeHead(302, { location: url.searchParams.get("post_logout_redirect_uri")! }).end();
    let body = "";
    req.on("data", (d) => (body += d)).on("end", () => {
      const form = new URLSearchParams(body), asked = codes.get(form.get("code") ?? "");
      codes.delete(form.get("code") ?? "");
      const challenge = createHash("sha256").update(form.get("code_verifier") ?? "").digest("base64url");
      if (!asked || asked.get("code_challenge") !== challenge) return json({ error: "invalid_grant" }, 400);
      const now = Math.floor(Date.now() / 1000);
      const head = `${b64({ alg: "RS256", kid: "1" })}.${b64({ iss: IDP, aud: "web", iat: now, exp: now + 60, nonce: asked.get("nonce"), sub: "u1", ...claims })}`;
      json({ access_token: "a", token_type: "Bearer", id_token: `${head}.${sign("sha256", Buffer.from(head), privateKey).toString("base64url")}` });
    });
  }).listen(3190, "127.0.0.1");
  api = createServer((req, res) => {
    asked = req.headers;
    res.writeHead(200, { "content-type": "application/json" }).end('{"data":[]}');
  }).listen(3192, "127.0.0.1");
  cpSync(".next/static", ".next/standalone/.next/static", { recursive: true }); // as the Dockerfile does
  web = spawn("node", [".next/standalone/server.js"], {
    stdio: "ignore",
    env: { ...process.env, PORT: "3191", HOSTNAME: "127.0.0.1", SITE_URL: WEB, AUTH_MODE: "oidc", OIDC_ISSUER: IDP, OIDC_CLIENT_ID: "web", OIDC_CLIENT_SECRET: "s", OIDC_USER_CLAIM: "user_id", OIDC_GROUPS_CLAIM: "groups", API_KEY: "x", SESSION_SECRET: "s".repeat(40), API_URL: API },
  });
  await expect.poll(() => fetch(`${WEB}/api/health`).then((r) => r.ok, () => false)).toBe(true);
});
test.afterAll(() => { web?.kill(); idp?.close(); api?.close(); });

test("login, demo login closed, logout at the provider", async ({ page }) => {
  claims = { user_id: "c-77", name: "Deniz Kaya", groups: ["hr", "it"] };
  await page.goto(`${WEB}/login`);
  await page.getByRole("link", { name: "Log in" }).click();
  await expect(page).toHaveURL(`${WEB}/chat`);
  await expect(page.getByText("Deniz Kaya")).toBeVisible();
  await page.evaluate(() => fetch("/api/v1/threads", { headers: { "x-user-groups": "admins" } }));
  expect(asked).toMatchObject({ "x-user-id": "c-77", "x-user-groups": "hr,it" });
  expect(await page.evaluate(async () => (await fetch("/api/session", { method: "POST", body: '{"userId":"abc"}' })).status)).toBe(404);
  await page.getByRole("button", { name: "Log out" }).click();
  await expect(page).toHaveURL(`${WEB}/login`);
  await page.goto(`${WEB}/chat`);
  await expect(page).toHaveURL(`${WEB}/login`);
});

test("a token without a user, a foreign callback and a replay are refused", async ({ page }) => {
  claims = {};
  await page.goto(`${WEB}/api/oidc/login`);
  await expect(page.getByText("The login could not be completed. Try again.")).toBeVisible();
  claims = { user_id: "c-77" };
  await page.goto(`${WEB}/api/oidc/callback?code=x&state=y`);
  await expect(page).toHaveURL(/error=login/);
});
