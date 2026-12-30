import AxeBuilder from "@axe-core/playwright";
import { expect, type Page } from "@playwright/test";

/** The scripted model calls the tool it is told to: LLM__MODELS__DEFAULT__PROVIDER=fake. */
export const MESSAGE = 'use freeze_card {"last_four": "4417", "frozen": true}';
export const CARD = "Freeze or unfreeze a card";
export const DONE = /"status":\s*"frozen"/;

/** Collects what the browser complains about, such as content the security policy blocked. */
export function watchErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("console", (m) => { if (m.type() === "error" && !m.text().startsWith("Failed to load resource")) errors.push(m.text()); });
  page.on("pageerror", (e) => errors.push(String(e)));
  return errors;
}

/** One of the people in demo-users.json. The debug view starts switched off, so that a text is on the page once. */
export async function login(page: Page, name = "Emma Wilson") {
  await page.addInitScript(() => { if (localStorage.getItem("debug") === null) localStorage.setItem("debug", "false"); });
  await page.goto("/");
  await page.getByRole("button", { name }).click();
  await expect(page.getByRole("heading", { name: `Hello ${name.split(" ")[0]}, what would you like to know?` })).toBeVisible();
}

export async function ask(page: Page, text: string) {
  await page.getByLabel("Your message").fill(text);
  await page.getByRole("button", { name: "Send", exact: true }).click();
}

export async function accessible(page: Page) {
  await page.waitForTimeout(500); // running transitions have in-between colours
  const { violations } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"]).analyze();
  expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(" | ")}`)).toEqual([]);
}
export async function fits(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
}
