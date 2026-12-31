import { expect, test, type Page } from "@playwright/test";
import { accessible, ask, DONE, fits, login, MESSAGE, watchErrors } from "./helpers";

const KEY = process.env.E2E_STAFF_KEY ?? "";
test.skip(!KEY, "E2E_STAFF_KEY is not set");

async function enter(page: Page) {
  await page.addInitScript(() => localStorage.setItem("debug", "false"));
  await page.goto("/admin");
  await page.getByLabel("Administrator key").fill(KEY);
  await page.getByRole("button", { name: "Open the console" }).click();
  await expect(page.getByRole("heading", { name: "Usage", exact: true })).toBeVisible();
}

test("a wrong key is refused", async ({ page }) => {
  await page.goto("/admin/login");
  await page.getByLabel("Administrator key").fill(`abk_${"0".repeat(12)}_${"x".repeat(40)}`);
  await page.getByRole("button", { name: "Open the console" }).click();
  await expect(page.getByText(/This key is not valid/)).toBeVisible();
});

test("every page works in light and dark @phone", async ({ page }, info) => {
  const errors = watchErrors(page);
  await enter(page);
  const system = await page.evaluate(async () => (await fetch("/api/staff/v1/admin/features")).json());
  for (const [i, theme] of ["light", "dark"].entries()) {
    if (i) await page.getByRole("button", { name: "Light/dark" }).click();
    for (const [path, title] of [["", "Usage"], ["/feedback", "Feedback"], ["/assistants", "Assistants"], ["/flows", "Flows"], ["/knowledge", "Knowledge bases"], ["/audit", "Audit log"], ["/keys", "API keys"], ["/webhooks", "Webhooks"], ["/system", "System"]] as const) {
      if (path === "/knowledge" && !system.features.rag) continue;
      if (path === "/flows" && !system.features.graph_flows) continue;
      await page.getByRole("navigation", { name: "Administration" }).getByRole("link", { name: title, exact: true }).click();
      await expect(page.getByRole("heading", { name: title, exact: true })).toBeVisible();
      await expect(page.getByRole("status", { name: "Loading" })).toHaveCount(0);
      await accessible(page);
      await fits(page);
      await page.screenshot({ path: info.outputPath(`${theme}${path.replace("/", "-") || "-usage"}.png`) });
    }
  }
  expect(errors).toEqual([]);
});

test("a document becomes an answer with its source", async ({ page, browser }, info) => {
  test.setTimeout(90_000);
  const errors = watchErrors(page);
  const name = `Prices ${Date.now()}`;
  await enter(page);
  const system = await page.evaluate(async () => (await fetch("/api/staff/v1/admin/features")).json());
  test.skip(!system.features.rag, "this project has no knowledge bases");
  await page.goto("/admin/knowledge");
  await page.getByRole("button", { name: "Create knowledge base" }).click();
  await page.getByRole("dialog").getByLabel("Name").fill(name);
  await page.getByRole("dialog").getByRole("button", { name: "Create knowledge base" }).click();
  await expect(page.getByRole("heading", { name })).toBeVisible();
  const kb = page.url().split("/").pop()!;
  await page.getByLabel("Choose documents").setInputFiles({ name: "prices.md", mimeType: "text/markdown", buffer: Buffer.from("# Delivery\nDelivery costs 8 euros.") });
  await expect(page.getByText("Ready")).toBeVisible({ timeout: 40_000 });
  await page.getByLabel("A user's question").fill("delivery costs");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(page.getByText(/Delivery costs 8 euros/)).toBeVisible();
  await page.screenshot({ path: info.outputPath("kb.png"), fullPage: true });

  await page.goto("/admin/assistants");
  await page.getByRole("button", { name: "Create assistant" }).click();
  const form = page.getByRole("dialog");
  await form.getByLabel("Name", { exact: true }).fill(name);
  await form.getByLabel("Short name").fill(`price-${Date.now()}`);
  await form.getByLabel("Settings (JSON)").fill("{");
  await form.getByRole("button", { name: "Create assistant" }).click();
  await expect(form.getByText("This is not a valid JSON object.")).toBeVisible();
  await form.getByLabel("Settings (JSON)").fill(JSON.stringify({ system_prompt: "x", tools: ["search_knowledge"], knowledge_base_ids: [kb], temperature: 0.2 }));
  await form.getByRole("button", { name: "Create assistant" }).click();
  await expect(page.getByRole("heading", { name })).toBeVisible();
  await page.getByLabel("Settings (JSON)").fill(JSON.stringify({ system_prompt: "y", tools: ["search_knowledge"], knowledge_base_ids: [kb] }));
  await page.getByRole("button", { name: "Save as a new version" }).click();
  await expect(page.getByText("Version 2", { exact: true })).toBeVisible();
  await page.screenshot({ path: info.outputPath("agent.png"), fullPage: true });
  await page.getByRole("button", { name: "Go back to this version" }).click();
  await page.getByRole("button", { name: "Restore version 1" }).click();
  await expect(page.getByText("Version 3", { exact: true })).toBeVisible();

  const context = await browser.newContext({ baseURL: new URL(page.url()).origin, locale: "en-US" });
  const user = await context.newPage();
  await login(user);
  await user.getByLabel("Assistant").selectOption({ label: name });
  await ask(user, "What does delivery cost?");
  await expect(user.getByText("Sources (1)")).toBeVisible();
  await user.getByText("Sources (1)").click();
  await expect(user.getByText("prices.md")).toBeVisible();
  await accessible(user);
  await user.screenshot({ path: info.outputPath("sources.png") });
  await context.close();

  await page.getByRole("button", { name: "Delete assistant" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Delete assistant" }).click();
  await expect(page).toHaveURL(/assistants$/);
  await page.goto(`/admin/knowledge/${kb}`);
  await page.getByRole("button", { name: "Delete knowledge base" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Delete knowledge base" }).click();
  await expect(page).toHaveURL(/knowledge$/);
  expect(errors).toEqual([]);
});

test("a key is shown once, works, and can be revoked", async ({ page, request, browser }) => {
  const name = `test-${Date.now()}`;
  await enter(page);
  await page.goto("/admin/keys");
  await page.getByRole("button", { name: "Create key" }).click();
  await page.getByRole("dialog").getByLabel("Name", { exact: true }).fill(name);
  await page.getByRole("dialog").getByLabel(/Full access/).check();
  await page.getByRole("dialog").getByRole("button", { name: "Create key" }).click();
  const key = await page.locator("code.select-all").innerText();
  const tryKey = async () => (await request.post("/api/staff-session", { data: { apiKey: key }, headers: { "Sec-Fetch-Site": "same-origin" } })).status();
  expect(await tryKey()).toBe(200);
  const colleague = await (await browser.newContext({ baseURL: new URL(page.url()).origin })).newPage();
  await colleague.goto("/admin/login");
  await colleague.getByLabel("Administrator key").fill(key);
  await colleague.getByRole("button", { name: "Open the console" }).click();
  await expect(colleague.getByRole("heading", { name: "Usage", exact: true })).toBeVisible();
  await page.getByRole("row", { name: new RegExp(name) }).getByRole("button", { name: "Revoke" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Revoke the key" }).click();
  await expect(page.getByRole("row", { name: new RegExp(name) }).getByText("Revoked", { exact: true })).toBeVisible();
  expect(await tryKey()).toBe(401);
  await colleague.goto("/admin/audit");
  await expect(colleague.getByLabel("Administrator key")).toBeVisible(); // and stays there
  await colleague.waitForTimeout(1000);
  await expect(colleague).toHaveURL(/login$/);
  await colleague.context().close();
});

test("staff try an assistant and see how it works @phone", async ({ page }, info) => {
  test.setTimeout(90_000);
  const errors = watchErrors(page);
  await enter(page);
  const { features } = await page.evaluate(async () => (await fetch("/api/staff/v1/admin/features")).json());
  await page.goto("/admin/assistants");
  await page.getByRole("row").filter({ has: page.getByText("assistant", { exact: true }) }).getByRole("link").click();
  await page.getByRole("button", { name: "Try it" }).click();
  await expect(page.getByRole("heading", { name: /^Try / })).toBeVisible();
  await accessible(page);
  await ask(page, "think: use get_balances");
  await expect(page.getByLabel("Your message")).toBeEnabled();
  await page.getByText("Steps of this answer").first().click();
  if (features.playground || features.debug) {
    const steps = page.getByRole("list", { name: "Steps of the run" });
    await expect(steps.getByRole("heading", { name: "Reasoning" }).first()).toBeVisible();
    await ask(page, MESSAGE);
    await page.getByRole("button", { name: "Confirm" }).click();
    await expect(page.getByText(DONE).first()).toBeVisible();
    await expect(page.getByText("Steps of this answer")).toHaveCount(2);
    await page.getByText("Steps of this answer").last().click();
    const last = page.getByRole("list", { name: "Steps of the run" }).last();
    await expect(last.getByRole("region", { name: "Arguments" })).toContainText("4417");
    await expect(last.getByRole("region", { name: "Result" })).toContainText("frozen");
  } else await expect(page.getByText(/Nothing was recorded/)).toBeVisible();
  await accessible(page);
  await fits(page);
  await page.screenshot({ path: info.outputPath("try.png") });
  await page.reload();
  await expect(page.getByText("Steps of this answer").first()).toBeVisible();
  expect(errors).toEqual([]);
});
