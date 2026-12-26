import { expect, test } from "@playwright/test";

test("read chats on the disk: the switch, the limit and deleting them all", async ({ page }) => {
  // The stand-in backend has no chats on the disk, so their size is made up until they are deleted
  let deleted = false;
  await page.route("**/engine/read-chats", async (route) => {
    deleted ||= route.request().method() === "DELETE";
    const real = await route.fetch();
    const answer = await real.json();
    await route.fulfill({ response: real, json: { ...answer, used_bytes: deleted ? 0 : 553e6 } });
  });
  await page.goto("/");
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  const settings = page.getByRole("dialog", { name: "Settings" });
  await settings.getByRole("tab", { name: "Long chats" }).click();
  const keep = settings.getByRole("switch", { name: "Keep read chats on the disk" });
  const most = settings.getByLabel("At most, in GB", { exact: true });
  await expect(keep).toBeChecked();
  await expect(most).toHaveValue("4");
  await expect(settings.getByText("In use now: 0.6 GB of at most 4.0 GB")).toBeVisible();

  await most.fill("2");
  await settings.getByRole("button", { name: "Save" }).click();
  await expect(settings.getByText("In use now: 0.6 GB of at most 2.0 GB")).toBeVisible();

  await settings.getByRole("button", { name: "Delete all" }).press("Enter");
  await expect(settings.getByText("In use now: 0 MB of at most 2.0 GB")).toBeVisible();

  await keep.click();
  await settings.getByRole("button", { name: "Save" }).click();
  await expect(settings.getByText("In use now: 0 MB", { exact: true })).toBeVisible();

  // Back to how it was, the other tests use the same backend
  await keep.click();
  await most.fill("4");
  await settings.getByRole("button", { name: "Save" }).click();
  await expect(settings.getByText("Saved")).toBeVisible();
  await expect(settings.getByText("In use now: 0 MB of at most 4.0 GB")).toBeVisible();
  await page.unroute("**/engine/read-chats");
});
