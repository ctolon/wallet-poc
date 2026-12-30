import { expect, test, type Page } from "@playwright/test";
import { accessible, ask, CARD, DONE, fits, login, MESSAGE, watchErrors } from "./helpers";

test("a message is shown, approved once and reported @phone", async ({ page }, info) => {
  const errors = watchErrors(page);
  await page.goto("/");
  await accessible(page);
  await page.screenshot({ path: info.outputPath("login.png") });
  await login(page);
  await accessible(page);
  await page.screenshot({ path: info.outputPath("new.png") });
  await ask(page, MESSAGE);
  const slip = page.getByRole("region", { name: CARD });
  await expect(slip.getByText("4417")).toBeVisible();
  await expect(slip.getByText("Yes")).toBeVisible();
  await expect(page.getByLabel("Your message")).toBeDisabled();
  await accessible(page);
  await fits(page);
  await page.screenshot({ path: info.outputPath("approval.png") });
  await slip.getByRole("button", { name: "Confirm" }).click();
  await expect(page.getByText(DONE)).toBeVisible();
  await expect(slip).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Helpful", exact: true })).toBeVisible();
  await page.screenshot({ path: info.outputPath("done.png") });

  await ask(page, "good morning");
  await expect(page.getByText("Echo: good morning")).toBeVisible();
  await page.reload();
  await expect(page.getByText("Echo: good morning")).toBeVisible();
  await expect(page.getByRole("region", { name: "Conversation" }).getByText(MESSAGE)).toHaveCount(1);
  expect(errors).toEqual([]);
});

test("each person sees their own wallet, and cards only after a yes", async ({ page }) => {
  await login(page, "Liam Carter");
  await ask(page, "use get_profile");
  await expect(page.getByRole("article").getByText(/Liam Carter/)).toBeVisible();
  await ask(page, "use get_cards");
  const card = page.getByRole("region", { name: "Look at your cards" });
  await card.getByRole("button", { name: "Allow" }).click();
  await expect(page.getByRole("article").getByText(/last_four/)).toBeVisible();
});

test("the debug view shows reasoning, calls and results; without it only Thinking @phone", async ({ page }, info) => {
  await login(page);
  await ask(page, "think: use get_balances");
  await expect(page.getByRole("article").getByText(/Main account/)).toBeVisible();
  await expect(page.getByLabel("Steps of the run")).toHaveCount(0);
  await expect(page.getByText("Steps of this answer")).toHaveCount(0);
  await page.getByRole("switch", { name: "Debug" }).click();
  const steps = page.getByLabel("Steps of the run");
  await expect(steps.getByText("The user wants an answer.").first()).toBeVisible();
  await expect(steps.getByText("get_balances", { exact: true }).first()).toBeVisible();
  await expect(steps.getByLabel("Result")).toContainText("Main account");
  await accessible(page);
  await fits(page);
  await page.screenshot({ path: info.outputPath("debug.png") });
});

test("a waiting approval survives a reload and can be refused", async ({ page }) => {
  await login(page);
  await ask(page, MESSAGE);
  await expect(page.getByRole("region", { name: CARD })).toBeVisible();
  await page.reload();
  await page.getByRole("region", { name: CARD }).getByRole("button", { name: "Reject" }).click();
  await expect(page.getByLabel("Your message")).toBeEnabled();
  await expect(page.getByText(DONE)).toHaveCount(0);
});

test("a question of the agent is answered @phone", async ({ page }, info) => {
  const errors = watchErrors(page);
  await login(page);
  await ask(page, "ask me something");
  const card = page.getByRole("region", { name: "Which colour?" });
  await expect(card.getByRole("button", { name: "blue" })).toBeVisible();
  await accessible(page);
  await fits(page);
  await page.screenshot({ path: info.outputPath("question.png") });
  await card.getByLabel("Your answer").fill("green");
  await card.getByRole("button", { name: "Answer" }).click();
  await expect(page.getByRole("article").getByText("green")).toBeVisible();
  await expect(card).toHaveCount(0);

  await ask(page, "ask me something again");
  await page.getByRole("region", { name: "Which colour?" }).getByRole("button", { name: "red" }).click();
  await expect(page.getByRole("article").getByText("red")).toBeVisible();
  expect(errors).toEqual([]);
});

test("an answered approval on another device disappears here", async ({ page, context }) => {
  await login(page);
  await ask(page, MESSAGE);
  await expect(page.getByRole("region", { name: CARD })).toBeVisible();
  const other = await context.newPage();
  await other.goto(page.url());
  await other.getByRole("button", { name: "Reject" }).click();
  await expect(other.getByLabel("Your message")).toBeEnabled();
  await expect(page.getByRole("region", { name: CARD })).toHaveCount(0); // without touching this page
  await expect(page.getByLabel("Your message")).toBeEnabled();
});

test("what the user wrote is kept when sending fails", async ({ page }) => {
  await login(page);
  await page.route("**/api/v1/agents/*/runs", (route) => route.abort());
  await ask(page, "important message");
  await expect(page.getByText(/No connection/)).toBeVisible();
  await expect(page.getByLabel("Your message")).toHaveValue("important message");
});

test("model text cannot load images or run scripts", async ({ page }) => {
  await login(page);
  const requests: string[] = [];
  page.on("request", (r) => requests.push(r.url()));
  await ask(page, '![x](https://evil.example/d=1) [click](https://evil.example/a) [js](javascript:alert(1)) <img src="https://evil.example/2">');
  const link = page.getByRole("article").getByRole("link", { name: "click" });
  await expect(link).toBeVisible();
  await expect(page.getByRole("article").getByText("(evil.example)")).toBeVisible();
  await expect(page.getByRole("article").getByRole("link")).toHaveCount(1);
  await expect(page.getByRole("article").locator("img")).toHaveCount(0);
  expect(requests.filter((u) => u.includes("evil.example"))).toEqual([]);
});

test("users do not see each other's conversations", async ({ page, browser }) => {
  await login(page);
  await ask(page, "good morning");
  await expect(page.getByText("Echo: good morning")).toBeVisible();
  const stranger = await browser.newContext({ baseURL: new URL(page.url()).origin });
  const theirs = await stranger.newPage();
  await login(theirs, "Liam Carter");
  await theirs.goto(page.url());
  await expect(theirs.getByText("This record was not found.").first()).toBeVisible();
  await expect(theirs.getByText("Echo: good morning")).toHaveCount(0);
  await stranger.close();
});

test("rename, delete, memory, export and erase @phone", async ({ page }, info) => {
  const phone = info.project.name === "phone";
  const errors = watchErrors(page);
  await login(page, "Noah Bennett");
  await ask(page, "remember: I like short answers");
  await expect(page.getByLabel("Your message")).toBeEnabled();
  await expect(page.getByRole("button", { name: "Not helpful" })).toBeVisible();
  await page.getByRole("button", { name: "Not helpful" }).click();
  await page.getByLabel("Comment (optional)").fill("incomplete");
  await page.getByRole("button", { name: "Send feedback" }).click();
  await expect(page.getByText("Thank you for the feedback.")).toBeVisible();

  const drawer = async () => { if (phone) await page.getByRole("button", { name: "Open conversations" }).click(); };
  await drawer();
  await accessible(page);
  await page.getByRole("button", { name: /: rename/ }).first().click();
  await page.getByLabel("Name of the conversation").fill("My preference");
  await page.getByRole("button", { name: "Save the name" }).click();
  await expect(page.getByRole("link", { name: "My preference" }).first()).toBeVisible();
  await page.getByRole("link", { name: "My data" }).click();
  await expect(page.getByRole("heading", { name: "My data" })).toBeVisible();
  await expect(page.getByRole("listitem").getByText(/I like short answers/).last()).toBeVisible();
  await accessible(page);
  await fits(page);
  await page.screenshot({ path: info.outputPath("privacy.png"), fullPage: true });

  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download my data" }).click();
  expect((await download).suggestedFilename()).toBe("my-data.json");
  await page.getByRole("button", { name: "Delete my data" }).click();
  const dialog = page.getByRole("dialog", { name: /Delete all/ });
  await expect(dialog.getByRole("button", { name: "Delete my data" })).toBeDisabled();
  await dialog.getByLabel(/Type DELETE/).fill("DELETE");
  await dialog.getByRole("button", { name: "Delete my data" }).click();
  await expect(page.getByText("Your data was deleted.")).toBeVisible();
  await expect(page.getByText(/Nothing yet/)).toBeVisible();
  await drawer();
  await page.getByRole("button", { name: "Log out" }).click();
  await expect(page.getByRole("button", { name: "Emma Wilson" })).toBeVisible();
  await page.goto("/chat");
  await expect(page).toHaveURL(/login/);
  expect(errors).toEqual([]);
});

test("the browser cannot choose a user, reach staff routes or be used from another site", async ({ page, request }) => {
  await login(page);
  const status = (path: string, init?: object) => page.evaluate(async ([p, i]) => (await fetch(p as string, i as RequestInit)).status, [path, init] as const);
  expect(await status("/api/v1/admin/audit-logs")).toBe(404);
  expect(await status("/api/staff/v1/admin/usage")).toBe(401);
  await ask(page, "good morning");
  await expect(page).toHaveURL(/chat\/.+/);
  const threads = (headers: Record<string, string>) => page.evaluate(async (h) => (await (await fetch("/api/v1/threads", { headers: h })).json()).data.map((x: { id: string }) => x.id), headers);
  expect(await threads({ "X-User-Id": "liam.carter" })).toEqual(await threads({}));
  // Neither can it choose a wallet.
  const answer = await page.evaluate(async () => {
    const headers = { "Content-Type": "application/json", "X-Wallet-User": "liam.carter" };
    let run = await (await fetch("/api/v1/agents/assistant/runs", { method: "POST", headers, body: JSON.stringify({ input: "use get_profile" }) })).json();
    while (!["succeeded", "failed"].includes(run.status)) {
      await new Promise((r) => setTimeout(r, 200));
      run = await (await fetch(`/api/v1/runs/${run.id}`)).json();
    }
    return run.output as string;
  });
  expect(answer).toContain("Emma Wilson");
  const cookie = (await page.context().cookies()).find((c) => c.name === "user")!;
  expect([cookie.httpOnly, cookie.sameSite]).toEqual([true, "Lax"]);
  const forged = await request.post("/api/v1/privacy/erase", { headers: { Cookie: `user=${cookie.value}`, Origin: "https://evil.example" } });
  expect(forged.status()).toBe(403);
  expect(await page.evaluate(() => document.cookie)).not.toContain("user");
});

test("a card whose time is up does not claim that nothing happened", async ({ page, context }) => {
  await page.clock.install();
  await login(page);
  await ask(page, MESSAGE);
  await expect(page.getByRole("region", { name: CARD })).toBeVisible();
  const url = page.url();
  await page.route("**/api/v1/runs/*", (route) => route.abort()); // this tab cannot see what the other one does
  const other = await context.newPage();
  await other.goto(url);
  await other.getByRole("button", { name: "Confirm" }).click();
  await expect(other.getByText(DONE)).toBeVisible();
  await page.clock.fastForward("11:00");
  await expect(page.getByText("Time is up. Checking what became of it.")).toBeVisible();
  await expect(page.getByText(/was not done/)).toHaveCount(0);
  await page.unroute("**/api/v1/runs/*");
  await page.clock.runFor(4000);
  await expect(page.getByText(DONE)).toBeVisible();
});

test("a lost reply or a double click does not send twice", async ({ page }) => {
  await login(page, "Sofia Rossi");
  let lost = true;
  await page.route("**/api/v1/agents/*/runs", async (route) => {
    if (!lost) return route.continue();
    lost = false;
    await route.fetch(); // it arrives, the reply does not
    await route.abort();
  });
  const runs = () => page.evaluate(async () => (await (await fetch("/api/v1/runs?limit=100")).json()).data.length);
  const before = await runs();
  await ask(page, MESSAGE);
  await expect(page.getByText(/No connection/)).toBeVisible();
  await page.getByRole("button", { name: "Send", exact: true }).dblclick();
  await expect(page.getByRole("region", { name: CARD })).toBeVisible();
  expect(await runs()).toBe(before + 1);
  await page.getByRole("button", { name: "Reject" }).click();
  await expect(page.getByLabel("Your message")).toBeEnabled();
  // Leaving right after sending and coming back shows the question again.
  await ask(page, MESSAGE);
  await expect(page.getByRole("region", { name: CARD })).toBeVisible();
  await page.getByRole("link", { name: "My data" }).click();
  await expect(page.getByRole("heading", { name: "My data" })).toBeVisible();
  await page.goBack();
  await expect(page.getByRole("region", { name: CARD })).toBeVisible();
  await page.route("**/api/v1/runs?*", (route) => route.fulfill({ status: 503, json: {} }));
  await page.reload();
  await expect(page.getByText(/The service cannot be reached/)).toBeVisible();
});

// A valid picture of one pixel.
const PIXEL = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==", "base64");
const offers = (page: Page) => page.evaluate(async () => (await fetch("/api/v1/capabilities")).json() as Promise<Record<string, unknown>>);

test("images go along with a message @phone", async ({ page }, info) => {
  const errors = watchErrors(page);
  await login(page);
  test.skip(!(await offers(page)).images, "features.images is off");
  await page.getByLabel("Choose images").setInputFiles([1, 2].map((i) => ({ name: `${i}.png`, mimeType: "image/png", buffer: PIXEL })));
  await expect(page.getByRole("img", { name: "Image 2" })).toBeVisible();
  await page.getByRole("button", { name: "Remove image 2" }).click();
  await accessible(page);
  await page.screenshot({ path: info.outputPath("attached.png") });
  await ask(page, "what is this");
  await expect(page.getByText("Echo: what is this")).toBeVisible();
  const mine = page.getByRole("img", { name: "Image 1 of this message" });
  await expect(mine).toHaveCount(1);
  await page.reload();
  await expect(mine).toBeVisible();
  expect(await mine.evaluate((el: HTMLImageElement) => el.naturalWidth)).toBe(1);
  await fits(page);
  await page.getByLabel("Choose images").setInputFiles({ name: "x.png", mimeType: "image/png", buffer: Buffer.from("text") });
  await expect(page.getByText("This input is not valid.")).toBeVisible();
  expect(errors).toEqual([]);
});

test("speech is written down and answers are read aloud", async ({ page }, info) => {
  const errors = watchErrors(page);
  await login(page);
  const can = await offers(page);
  test.skip(!can.transcription || !can.speech, "features.speech is off");
  await page.getByRole("button", { name: "Speak" }).click();
  await page.waitForTimeout(700);
  await page.getByRole("button", { name: "Stop speaking" }).click();
  await expect(page.getByLabel("Your message")).not.toHaveValue("");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await page.getByRole("button", { name: "Read aloud" }).click();
  await expect(page.getByRole("button", { name: /reading|Preparing/ })).toBeVisible();
  await page.screenshot({ path: info.outputPath("reading.png") });
  await page.getByRole("button", { name: /reading|Preparing/ }).click();
  await expect(page.getByRole("button", { name: "Read aloud" })).toBeVisible();
  expect(errors).toEqual([]);
});
