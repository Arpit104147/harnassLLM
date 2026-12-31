import { type Page, expect, test } from "@playwright/test";

/** What the slider does when the line about the memory comes between looking for the slider and pressing on it. */
async function drag(page: Page, first: "line" | "place") {
  let answer = () => {};
  const held = new Promise<void>((done) => (answer = done));
  await page.route("**/library/estimate", async (route) => {
    await held;
    await route.continue();
  });
  await page.goto("/");
  await page.getByRole("tab", { name: "Models" }).click();
  await page.getByRole("button", { name: "Load settings of Big Builder 35B A3B", exact: true }).or(page.getByRole("button", { name: /^Load settings of Big Builder/ })).first().click();
  await page.getByRole("complementary", { name: /^Big Builder/ }).getByRole("button", { name: "Load model", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: /^Load Big Builder/ });
  const context = dialog.getByRole("textbox", { name: "Context Length" });
  await expect(context).toHaveValue("16384");
  const slider = dialog.getByRole("slider", { name: "Context Length slider" });
  const total = dialog.getByTestId("memory-total");
  if (first === "line") {
    answer();
    await expect(total).not.toHaveText("…");
  } else await expect(total).toHaveText("…");
  const at = (await slider.boundingBox())!;
  answer();
  await expect(total).not.toHaveText("…");
  await page.waitForTimeout(100);
  const now = (await slider.boundingBox())!;
  const y = at.y + at.height / 2;
  await page.mouse.move(at.x + 6, y);
  await page.mouse.down();
  await page.mouse.move(at.x + at.width / 2, y);
  await page.mouse.move(at.x + at.width - 2, y);
  await page.mouse.up();
  await page.waitForTimeout(300);
  console.log(`PROOF ${first} first: the slider moved ${Math.round(now.y - at.y)} px, the field says ${await context.inputValue()}`);
}

test("place first", async ({ page }) => drag(page, "place"));
test("line first", async ({ page }) => drag(page, "line"));
