import { expect, test } from "@playwright/test";

const PAGE = "https://github.com/Arpit104147/harnassLLM/releases/tag/v99.0.0";

test("a newer version is told about quietly, until it is waved away", async ({ page }) => {
  // Only this page hears of a newer version, the other tests run beside it
  await page.route("**/app/update*", async (route) => {
    const real = await route.fetch();
    const { current } = await real.json();
    await route.fulfill({ response: real, json: { current, latest: "99.0.0", newer: true, url: PAGE, problem: "" } });
  });
  await page.goto("/");
  const line = page.getByText("Version 99.0.0 is available");
  await expect(line).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole("link", { name: "See what's new" })).toHaveAttribute("href", PAGE);
  await page.getByRole("tab", { name: "Editor" }).click();
  await expect(line).toBeVisible();

  await page.getByRole("button", { name: "Not now" }).click();
  await expect(line).toBeHidden();
  const answered = page.waitForResponse("**/app/update*", { timeout: 20_000 });
  await page.reload();
  await answered;
  await expect(line).toBeHidden();

  await page.getByRole("button", { name: "Settings", exact: true }).click();
  const settings = page.getByRole("dialog", { name: "Settings" });
  await settings.getByRole("tab", { name: "General" }).click();
  await expect(settings.getByText(/^This is version \d+\.\d+\.\d+\.$/)).toBeVisible();
  await expect(settings.getByRole("switch", { name: "Look for new versions once a day" })).toBeChecked();
});
