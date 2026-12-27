import { expect, type Page, test } from "@playwright/test";

async function chat(page: Page) {
  const errors: string[] = [];
  page.on("pageerror", (err) => errors.push(err.message));
  await page.goto("/");
  await page.getByRole("tab", { name: "Chat" }).click();
  await page.getByRole("button", { name: /^New chat/ }).first().click();
  return { errors, box: page.getByRole("textbox", { name: "Message", exact: true }) };
}

test("a known method is drawn with the numbers of the message, and played", async ({ page }) => {
  const { errors, box } = await chat(page);
  await box.fill("animate binary search for 23 in 2 5 8 12 16 23 38 56 72 91");
  await box.press("Enter");
  const player = page.getByRole("figure", { name: "Animation: Binary search" });
  await expect(player).toBeVisible();
  // It is new, so it plays by itself
  await expect(player.getByRole("button", { name: "Pause" })).toBeVisible();
  await player.getByRole("button", { name: "Next" }).click();
  await expect(player.locator("p")).toHaveText("The middle one is 16. 23 is bigger, so it can only be on the right.");
  await expect(player.locator(".board .tone-active .face").first()).toBeVisible();
  await player.getByRole("button", { name: "Step 4: Look 3" }).click();
  await expect(player.locator("p")).toContainText("That is the number we want, at place 5.");
  await player.getByRole("button", { name: "Speed 1" }).click();
  await expect(player.getByRole("button", { name: "Speed 1.5" })).toHaveText("1.5×");
  await player.press("ArrowRight");
  await expect(player.locator("p")).toContainText("Only 3 looks for 10 numbers");
  await expect(player.getByRole("button", { name: "Next" })).toBeDisabled();
  await player.getByRole("button", { name: "Larger" }).click();
  await expect(player).toHaveClass(/large/);
  await page.keyboard.press("Escape");
  await expect(player).not.toHaveClass(/large/);

  // It is still there after a reload, and waits for the reader
  await page.reload();
  await expect(player.getByRole("button", { name: "Play" })).toBeVisible();
  expect(errors).toEqual([]);
});

test("two methods are shown one after the other, and compared", async ({ page }) => {
  const { errors, box } = await chat(page);
  await page.getByRole("button", { name: "Animation", exact: true }).click();
  await box.fill("bubble sort vs merge sort");
  await box.press("Enter");
  const player = page.getByRole("figure", { name: "Animation: Bubble sort and Merge sort" });
  await expect(player).toBeVisible();
  // Too many steps for a button each: a slider goes through them
  const slider = player.getByRole("slider", { name: "Step" });
  await slider.focus();
  await page.keyboard.press("End");
  await expect(player.getByRole("strong")).toHaveText("Side by side");
  await expect(player.locator(".board")).toContainText("Comparisons here");
  expect(errors).toEqual([]);
});

test("a model fills the picture that fits the question", async ({ page }) => {
  const { errors, box } = await chat(page);
  await box.fill("/animate the history of the internet");
  await box.press("Enter");
  const timeline = page.getByRole("figure", { name: "Animation: How the internet began" });
  await expect(timeline.getByRole("strong")).toHaveText("1969: Four computers");
  await timeline.getByRole("button", { name: "Step 4: 1989: The World Wide Web" }).click();
  await expect(timeline.locator("p")).toHaveText("Tim Berners-Lee has the idea of pages with links.");

  await box.fill("/animate virtual memory");
  await box.press("Enter");
  const memory = page.getByRole("figure", { name: "Animation: Virtual memory and swap" });
  await memory.getByRole("button", { name: "Step 4: Out to the disk" }).click({ timeout: 30_000 });
  await expect(memory.locator("p")).toContainText("It moves the mail app to swap");
  await expect(memory.locator(".mover:not(.away)")).toHaveCount(3);
  expect(errors).toEqual([]);
});

test("a program is shown line by line, with its real values", async ({ page }) => {
  const { errors, box } = await chat(page);
  await box.fill("animate this code:\ntotal = 0\nfor i in range(1, 4):\n    total += i\nprint(total)");
  await box.press("Enter");
  const player = page.getByRole("figure", { name: "Animation: Line by line" });
  await expect(player.getByRole("strong")).toHaveText("Line 1");
  await player.press("End");
  for (let i = 0; i < 12; i++) await player.press("ArrowRight");
  await expect(player.locator("p")).toHaveText("It prints 6.");
  await expect(player.locator(".board")).toContainText("total = 6");
  expect(errors).toEqual([]);
});

test("the tasks of a message are ticked off while the app works", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (err) => errors.push(err.message));
  await page.goto("/");
  await page.getByRole("tab", { name: "Code" }).click();
  await page.getByRole("button", { name: /^New session/ }).first().click();
  const box = page.getByRole("textbox", { name: "Message", exact: true });
  await box.fill("clean up the cart, write tests for it, update the readme and deploy it to vercel");
  await box.press("Enter");
  const list = page.locator("section.task-list");
  await expect(list.getByRole("listitem")).toHaveCount(4);
  // Each edit waits for a yes, and then the task is done
  const allow = page.getByRole("button", { name: /^(Allow|Yes|Accept)/ }).first();
  await expect(async () => {
    if (await allow.isVisible()) await allow.click({ timeout: 500 });
    await expect(list.getByRole("img", { name: "Done", exact: true })).toHaveCount(3, { timeout: 200 });
    await expect(list).not.toHaveClass(/live/, { timeout: 200 });
  }).toPass({ timeout: 25_000 });
  await expect(list.locator("li").last()).not.toHaveClass("done");
  expect(errors).toEqual([]);
});
