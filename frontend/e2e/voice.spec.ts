import { expect, test } from "@playwright/test";

test("voice mode leads to the voices when there is none yet, and offers what there is", async ({ page }) => {
  const problems: string[] = [];
  page.on("pageerror", (error) => problems.push(error.message));
  await page.goto("/");
  // The window asks the app over a line of its own. Tests without a real window did not notice that it was refused
  await page.getByRole("button", { name: "Voice mode" }).click();
  await expect(page.getByRole("heading", { name: "Voices" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Download 193 MB, Supertonic 3" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Download 60 MB, Moonshine Tiny" })).toBeVisible();
  await expect(page.getByRole("region", { name: "whisper.cpp" })).toBeVisible();
  await page.getByRole("button", { name: "Settings" }).click();
  const settings = page.getByRole("dialog", { name: "Settings" });
  await settings.getByRole("button", { name: "Voice", exact: true }).or(settings.getByRole("tab", { name: "Voice", exact: true })).click();
  await expect(settings.getByRole("button", { name: /^Set it up/ })).toBeVisible();
  await settings.getByRole("button", { name: "Get a model" }).click();
  await expect(settings).toBeHidden();
  await expect(page.getByRole("heading", { name: "Listening" })).toBeVisible();
  expect(problems).toEqual([]);
});
