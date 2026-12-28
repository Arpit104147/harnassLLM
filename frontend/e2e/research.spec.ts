import { expect, type Page, test } from "@playwright/test";

/** Light and dark, to look at, when SHOTS names a folder. */
async function picture(page: Page, name: string) {
  if (!process.env.SHOTS) return;
  await page.setViewportSize({ width: 1100, height: 1400 });
  for (const theme of ["light", "dark"] as const) {
    await page.evaluate((t) => document.documentElement.setAttribute("data-theme", t), theme);
    await page.screenshot({ path: `${process.env.SHOTS}/044-R2-${name}-${theme}.png` });
  }
}

const QUESTION = "Tell me about balanced search trees and their use in practice";
const DATABASES = "Which trees do databases and file systems use today?";

test("a research can be watched, stopped, continued, checked and asked about", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (err) => errors.push(err.message));

  await page.goto("/");
  await page.getByRole("tab", { name: "Research" }).click();
  await page.getByRole("button", { name: "New research" }).click();
  await expect(page.getByRole("heading", { name: "What should I look into?" })).toBeVisible();
  await expect(page.getByText("The web only gets short search words")).toBeVisible();
  const box = page.getByRole("textbox", { name: "Message", exact: true });
  await box.fill(QUESTION);
  await box.press("Enter");

  const research = page.getByRole("article", { name: "Research" });
  await expect(research.getByRole("heading", { name: QUESTION })).toBeVisible();
  await expect(research.getByRole("button", { name: "Continue" })).toHaveCount(0, { timeout: 1 }); // it has only just begun
  const parts = research.getByRole("list", { name: "Parts of the question" }).getByRole("listitem");
  await expect(parts).toHaveCount(4);
  await expect(page.getByRole("heading", { level: 1 })).toContainText("Balanced search trees");
  await expect(parts.first()).toContainText("Model knows it, and a search says the same");
  await expect(parts.nth(2)).toContainText(/This can change|Reading/);

  // Stopped while it reads pages: what is done stays, and it goes on from there
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(research.getByRole("button", { name: "Continue" })).toBeVisible();
  await expect(research.getByRole("button", { name: "Finish with what is there" })).toBeVisible();
  await expect(research.getByText("Paused.", { exact: true })).toBeVisible();
  await expect(parts.nth(2)).toContainText("Waiting");
  await research.getByRole("button", { name: "Continue" }).click();

  await expect(research.getByRole("region", { name: "Short answer" })).toBeVisible({ timeout: 25_000 });
  await expect(parts.nth(2)).toContainText("facts kept, 1 dropped");

  const number = research.getByRole("region", { name: DATABASES }).getByRole("button", { name: /^Source/ }).first();
  await number.click();
  const source = page.getByRole("dialog", { name: /^Source \d:/ });
  await expect(source.locator("mark").first()).toContainText(/B-tree/);
  await expect(source.getByRole("link", { name: "Open the page" })).toHaveAttribute("href", /^https:/);
  await page.keyboard.press("Escape");
  await expect(source).toBeHidden();
  await expect(number).toBeFocused();

  // Later messages are questions about it, and the report is shown once
  await box.fill("Which index does PostgreSQL use?");
  await box.press("Enter");
  await expect(page.locator(".chat-scroll")).toContainText("A B-tree, unless you name another kind.");
  await page.reload();
  await expect(page.getByRole("region", { name: "Short answer" })).toHaveCount(1);
  await expect(page.getByRole("heading", { name: "Sources" })).toHaveCount(1);
  await expect(page.locator(".user-message")).toHaveCount(1);
  await page.getByRole("tab", { name: "Chat" }).click();
  await expect(page.getByRole("article", { name: "Research" })).toBeHidden();
  expect(errors).toEqual([]);
});

test("a problem is solved in two ways, and the app does the arithmetic", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (err) => errors.push(err.message));

  await page.goto("/");
  await page.getByRole("tab", { name: "Research" }).click();
  await page.getByRole("button", { name: "New research" }).click();
  await page.getByRole("button", { name: "Aim: Automatic" }).click();
  await page.getByRole("menuitemradio", { name: /^Solve a problem/ }).click();
  const box = page.getByRole("textbox", { name: "Message", exact: true });
  await box.fill("A train travels 150 km in 2.5 hours. How long does it take for 240 km at the same speed?");
  await box.press("Enter");

  const research = page.getByRole("article", { name: "Research" });
  const result = research.getByRole("region", { name: "Result" });
  await expect(result).toContainText("4 hours", { timeout: 25_000 });
  await expect(result).toContainText("Two ways give the same result.");
  await expect(research.getByRole("heading", { name: /^Way 2:/ })).toBeVisible();
  await expect(research).toContainText("240/60 = 4");
  await expect(research.getByRole("list", { name: "Parts of the question" })).toContainText("Worked out");
  await picture(page, "solve");
  expect(errors).toEqual([]);
});

test("new ideas are checked, and a next question starts a new research", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (err) => errors.push(err.message));

  await page.goto("/");
  await page.getByRole("tab", { name: "Research" }).click();
  await page.getByRole("button", { name: "New research" }).click();
  await page.getByRole("button", { name: "Aim: Automatic" }).click();
  await page.getByRole("menuitemradio", { name: /^Find new ideas/ }).click();
  const box = page.getByRole("textbox", { name: "Message", exact: true });
  await box.fill("Find new ideas for a project about balanced search trees");
  await box.press("Enter");

  const research = page.getByRole("article", { name: "Research" });
  const ideas = research.getByRole("region", { name: "Ideas" });
  await expect(ideas).toContainText("Nothing found", { timeout: 40_000 });
  await expect(research.getByRole("region", { name: "Still open" })).toBeVisible();
  const next = research.getByRole("region", { name: "Ask next" }).getByRole("button").first();
  await next.scrollIntoViewIfNeeded();
  await ideas.scrollIntoViewIfNeeded();
  await picture(page, "ideas");
  const question = (await next.textContent()) ?? "";
  await next.click();
  await expect(research.getByRole("heading", { level: 2 })).toHaveText(question);
  expect(errors).toEqual([]);
});
