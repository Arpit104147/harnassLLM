import { expect, test } from "@playwright/test";

const QUESTION = "Tell me about balanced search trees and their use in practice";
const DATABASES = "Which trees do databases and file systems use today?";

test("a research can be watched, stopped, continued, checked and asked about", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (err) => errors.push(err.message));

  await page.goto("/");
  await page.getByRole("tab", { name: "Research" }).click();
  await page.getByRole("button", { name: "New research" }).click();
  await expect(page.getByRole("heading", { name: "What should I look into?" })).toBeVisible();
  await expect(page.getByText("Only search words leave this computer.")).toBeVisible();
  const box = page.getByRole("textbox", { name: "Message", exact: true });
  await box.fill(QUESTION);
  await box.press("Enter");

  const research = page.getByRole("article", { name: "Research" });
  await expect(research.getByRole("heading", { name: QUESTION })).toBeVisible();
  const parts = research.getByRole("list", { name: "Parts of the question" }).getByRole("listitem");
  await expect(parts).toHaveCount(4);
  await expect(page.getByRole("heading", { level: 1 })).toContainText("Tell me about balanced");
  await expect(parts.first()).toContainText("Model knows it, and a search says the same");
  await expect(parts.nth(2)).toContainText("This can change");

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
