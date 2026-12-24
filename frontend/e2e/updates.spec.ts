import { type Page, expect, test } from "@playwright/test";

const PAGE = "https://github.com/Arpit104147/harnassLLM/releases/tag/v99.0.0";

/** Only this page hears of a newer version, the other tests run beside it. */
async function newerVersion(page: Page, canInstall: boolean) {
  await page.route("**/app/update*", async (route) => {
    const real = await route.fetch();
    const news = { latest: "99.0.0", newer: true, url: PAGE, problem: "", can_install: canInstall };
    await route.fulfill({ response: real, json: { ...(await real.json()), ...news } });
  });
}

test("a newer version is told about quietly, until it is waved away", async ({ page }) => {
  await newerVersion(page, false);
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

test("one click gets the new version and keeps what was typed", async ({ page }) => {
  await newerVersion(page, true);
  const install = { state: "", version: "", received: 0, size: 0, asks_password: true, problem: "", command: "" };
  await page.route("**/app/install", async (route) => {
    if (route.request().method() === "POST") install.state = "installing";
    else if (install.state === "downloading") {
      install.received += 20_000_000;
      if (install.received === install.size) install.state = "ready";
    } else if (install.state === "installing") install.state = "installed";
    await route.fulfill({ json: install });
  });
  await page.route("**/app/install/download", async (route) => {
    Object.assign(install, { state: "downloading", version: "99.0.0", received: 0, size: 60_000_000 });
    await route.fulfill({ json: install });
  });
  await page.goto("/");
  await page.getByRole("textbox", { name: "Message", exact: true }).fill("Not sent yet");
  await page.getByRole("button", { name: "Update now" }).click();
  await expect(page.getByRole("progressbar", { name: "Download of the new version" })).toBeVisible();
  await expect(page.getByText("20 MB of 60 MB")).toBeVisible();
  const cover = page.getByRole("dialog", { name: "Update" });
  await expect(cover).toContainText("Type your password in the window that opens");
  await page.keyboard.press("Escape");
  await expect(cover).toContainText("Version 99.0.0 is installed");
  await expect(cover).toContainText("Please close the app and open it again"); // a browser cannot do that itself
  await page.reload();
  await expect(page.getByRole("textbox", { name: "Message", exact: true })).toHaveValue("Not sent yet");
  await page.reload();
  await expect(page.getByRole("textbox", { name: "Message", exact: true })).toHaveValue("");
});
