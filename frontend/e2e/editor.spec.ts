import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, join } from "node:path";
import { type APIRequestContext, type Page, expect, test as base } from "@playwright/test";

const BACKEND = "http://127.0.0.1:18765";
const HEADERS = { Authorization: "Bearer e2e-secret-token" };

const APP = "VERSION = 1\n\n\ndef greet(name: str) -> str:\n    return f'hello {name}'\n";

/** A project of its own for each test, which the app learns by a session in it. */
async function makeProject(request: APIRequestContext) {
  const root = mkdtempSync(join(tmpdir(), "harnass-editor-"));
  mkdirSync(join(root, "src"));
  writeFileSync(join(root, "src", "app.py"), APP);
  writeFileSync(join(root, "notes.txt"), "first\r\nsecond\r\n");
  const made = await request.post(`${BACKEND}/sessions`, {
    headers: HEADERS,
    data: { workspace_root: root, title: "Editor test", active_model_id: "gemma-4-26b" },
  });
  expect(made.ok()).toBe(true);
  return root;
}

const test = base.extend<{ project: string }>({
  project: async ({ page, request }, use) => {
    const errors: string[] = [];
    page.on("pageerror", (err) => errors.push(err.message));
    page.on("console", (msg) => {
      if (msg.type() === "error" && !msg.text().startsWith("Failed to load resource")) errors.push(msg.text());
    });
    page.on("dialog", (dialog) => void dialog.accept()); // the browser's question before leaving
    const root = await makeProject(request);
    await use(root);
    expect(errors).toEqual([]);
    const query = new URLSearchParams({ workspace_root: root });
    await request.delete(`${BACKEND}/workspaces?${query}`, { headers: HEADERS });
    rmSync(root, { recursive: true, force: true });
  },
});

const fieldOf = (page: Page, path: string) => page.getByRole("textbox", { name: `Text of ${path}` });
const tree = (page: Page) => page.getByRole("navigation", { name: "Files" });
const entry = (page: Page, name: string) => tree(page).getByRole("button", { name, exact: true });

async function openEditor(page: Page, project: string) {
  await page.goto("/");
  await page.getByRole("tab", { name: "Editor" }).click();
  await page.getByRole("combobox", { name: "Project" }).click();
  await page.getByRole("option", { name: basename(project) }).click();
}

async function openApp(page: Page, project: string) {
  await openEditor(page, project);
  await entry(page, "src").click();
  await entry(page, "app.py").click();
  const field = fieldOf(page, "src/app.py");
  await expect(field).toHaveValue(APP);
  return field;
}

test("a file is opened, changed, saved and kept over a reload", async ({ page, project }) => {
  const field = await openApp(page, project);
  const save = page.getByRole("button", { name: "Save", exact: true });
  await expect(save).toBeDisabled();
  await field.press("Control+End");
  await field.pressSequentially("# mine");
  await expect(page.getByRole("tab", { name: /app\.py/ }).getByRole("img", { name: "Not saved" })).toBeVisible();

  // Another mode and a reload keep what is not saved
  await page.getByRole("tab", { name: "Code", exact: true }).click();
  await page.getByRole("tab", { name: "Editor" }).click();
  await expect(field).toHaveValue(`${APP}# mine`);
  await page.waitForTimeout(600);
  await page.reload();
  await expect(fieldOf(page, "src/app.py")).toHaveValue(`${APP}# mine`);
  expect(readFileSync(join(project, "src", "app.py"), "utf8")).toBe(APP);

  await fieldOf(page, "src/app.py").press("Control+s");
  await expect(save).toBeDisabled();
  expect(readFileSync(join(project, "src", "app.py"), "utf8")).toBe(`${APP}# mine`);

  // Windows line endings stay
  await entry(page, "notes.txt").click();
  await expect(page.getByText("Windows line endings")).toBeVisible();
  await fieldOf(page, "notes.txt").press("Control+End");
  await fieldOf(page, "notes.txt").pressSequentially("third\n");
  await fieldOf(page, "notes.txt").press("Control+s");
  await expect.poll(() => readFileSync(join(project, "notes.txt"), "utf8")).toBe("first\r\nsecond\r\nthird\r\n");
});

test("new, renamed and deleted files, with the keyboard too", async ({ page, project }) => {
  await openEditor(page, project);
  await page.getByRole("button", { name: "New file", exact: true }).click();
  await page.getByRole("textbox", { name: "Name" }).fill("todo.md");
  await page.getByRole("button", { name: "Create" }).click();
  await expect(fieldOf(page, "todo.md")).toHaveValue("");
  expect(existsSync(join(project, "todo.md"))).toBe(true);

  await entry(page, "todo.md").press("F2");
  await page.getByRole("textbox", { name: "Name" }).fill("done.md");
  await page.getByRole("button", { name: "Rename", exact: true }).click();
  await expect(fieldOf(page, "done.md")).toBeVisible();
  expect(existsSync(join(project, "done.md"))).toBe(true);

  await page.getByRole("button", { name: "Actions for src" }).click();
  await page.getByRole("menuitem", { name: "New folder…" }).click();
  await page.getByRole("textbox", { name: "Name" }).fill("lib");
  await page.getByRole("button", { name: "Create" }).click();
  await expect(entry(page, "lib")).toBeVisible();

  await entry(page, "src").press("Delete");
  const question = page.getByRole("dialog", { name: "Delete src?" });
  await expect(question).toContainText("holds 1 file.");
  await question.getByRole("button", { name: "Delete", exact: true }).click();
  // Without a trash for temporary folders it asks once more
  const forGood = question.getByRole("button", { name: "Delete for good" });
  await expect(forGood.or(entry(page, "notes.txt")).first()).toBeVisible();
  await page.waitForTimeout(300);
  if (await forGood.isVisible()) await forGood.click();
  await expect(entry(page, "src")).toHaveCount(0);
  expect(existsSync(join(project, "src"))).toBe(false);
});

test("a file that changes on disk, and the question before closing", async ({ page, project }) => {
  const field = await openApp(page, project);
  const file = join(project, "src", "app.py");

  // Without unsaved text it is read again quietly
  writeFileSync(file, "one\n");
  await expect(field).toHaveValue("one\n", { timeout: 10_000 });

  await field.press("Control+End");
  await field.pressSequentially("mine\n");
  writeFileSync(file, "theirs\n");
  const line = page.getByRole("alert").filter({ hasText: "changed on disk" });
  await expect(line).toBeVisible({ timeout: 10_000 });
  await line.getByRole("button", { name: "Keep mine" }).click();
  await expect(line).toHaveCount(0);
  await field.press("Control+s");
  await expect.poll(() => readFileSync(file, "utf8")).toBe("one\nmine\n");

  await field.press("Control+End");
  await field.pressSequentially("more");
  writeFileSync(file, "theirs again\n");
  await line.getByRole("button", { name: "Load the new one" }).click({ timeout: 10_000 });
  await expect(field).toHaveValue("theirs again\n");

  const close = page.getByRole("button", { name: "Close app.py" });
  const question = page.getByRole("dialog", { name: "Save your changes?" });
  await field.press("Control+End");
  await field.pressSequentially("x");
  await close.click();
  await question.getByRole("button", { name: "Cancel" }).click();
  await expect(field).toHaveValue("theirs again\nx");
  await close.click();
  await question.getByRole("button", { name: "Do not save" }).click();
  await expect(field).toHaveCount(0);
  expect(readFileSync(file, "utf8")).toBe("theirs again\n");

  await entry(page, "app.py").click();
  await field.press("Control+End");
  await field.pressSequentially("y");
  await close.click();
  await question.getByRole("button", { name: "Save", exact: true }).click();
  await expect(field).toHaveCount(0);
  expect(readFileSync(file, "utf8")).toBe("theirs again\ny");
});

test("indenting, comments, search and replace can all be undone", async ({ page, project }) => {
  const field = await openApp(page, project);
  const caret = () => field.evaluate((el: HTMLTextAreaElement) => [el.selectionStart, el.selectionEnd]);

  await field.press("Control+a");
  await field.press("Tab");
  await expect(field).toHaveValue(APP.replace(/^(?=.)/gm, "    "));
  await field.press("Control+z");
  await expect(field).toHaveValue(APP);

  await field.press("Control+a");
  await field.press("Control+/");
  await expect(field).toHaveValue(APP.replace(/^( {0})(?=.)/gm, "# "));
  await field.press("Control+z");
  await expect(field).toHaveValue(APP);

  await field.press("Control+Home");
  await field.press("Control+h");
  await page.getByRole("textbox", { name: "Find" }).fill("name");
  await expect(page.getByRole("search").getByRole("status")).toHaveText("1 of 2");
  await page.getByRole("textbox", { name: "Replace with" }).fill("who");
  await page.getByRole("button", { name: "Replace all" }).click();
  await expect(field).toHaveValue(APP.replaceAll("name", "who"));
  await page.getByRole("textbox", { name: "Replace with" }).press("Escape");
  await expect(page.getByRole("search")).toHaveCount(0);
  await expect(field).toBeFocused();
  await field.press("Control+z");
  await expect(field).toHaveValue(APP);

  await field.press("Control+g");
  await page.getByRole("textbox", { name: "Go to line" }).fill("4");
  await page.keyboard.press("Enter");
  await expect.poll(caret).toEqual([APP.indexOf("def"), APP.indexOf("def")]);
  await expect(page.getByText("Line 4, column 1")).toBeVisible();

  // A new line keeps the indentation; after Escape, Tab leaves the text
  await field.press("Control+End");
  await field.press("ArrowUp");
  await field.press("End");
  await field.press("Enter");
  await field.pressSequentially("pass");
  await expect(field).toHaveValue(`${APP.slice(0, -1)}\n    pass\n`);
  await field.press("Escape");
  await field.press("Tab");
  await expect(field).not.toBeFocused();

  await page.getByRole("tab", { name: /app\.py/ }).click();
  await page.keyboard.press("Control+p");
  await page.getByRole("textbox", { name: "Name of the file" }).fill("notes");
  await expect(page.getByRole("option", { name: "notes.txt" })).toBeVisible();
  await page.keyboard.press("Enter");
  await expect(fieldOf(page, "notes.txt")).toBeFocused();
});

test("saving twice in a row is no conflict", async ({ page, project }) => {
  // A slow disk: the second Ctrl+S comes while the first one still writes
  await page.route("**/files/save", async (route) => {
    await new Promise((done) => setTimeout(done, 400));
    await route.continue();
  });
  const field = await openApp(page, project);
  await field.press("Control+End");
  await field.pressSequentially("# one");
  await field.press("Control+s");
  await field.pressSequentially(" two");
  await field.press("Control+s");
  await expect.poll(() => readFileSync(join(project, "src", "app.py"), "utf8")).toBe(`${APP}# one two`);
  await expect(page.getByRole("button", { name: "Save", exact: true })).toBeDisabled();
  await expect(page.getByText(/changed on disk/)).toHaveCount(0);
});

test("typing in a file with 5,000 lines does not wait", async ({ page, project }) => {
  const lines = Array.from({ length: 5_000 }, (_, i) =>
    i % 5 ? `    total_${i} = price * ${i}  # line ${i}` : `def part_${i}(price: int) -> int:`,
  );
  writeFileSync(join(project, "long.py"), lines.join("\n"));
  await openEditor(page, project);
  await entry(page, "long.py").click();
  const field = fieldOf(page, "long.py");
  await expect(page.locator(".code-colours .hljs-keyword").first()).toBeVisible();
  await field.evaluate((el: HTMLTextAreaElement) => {
    const middle = el.value.indexOf("total_2501");
    el.focus();
    el.setSelectionRange(middle, middle);
    const waits: number[] = ((window as never as { waits: number[] }).waits = []);
    el.addEventListener("keydown", (e) => {
      // From the key to the first moment after the screen was drawn
      requestAnimationFrame(() => setTimeout(() => waits.push(performance.now() - e.timeStamp)));
    });
  });
  await page.locator(".code-field").evaluate((el) => (el.scrollTop = 2500 * 20 - 200));
  // Other programs take the computer's time too, so one undisturbed round of three is enough
  let sorted: number[] = [];
  for (let round = 0; round < 3; round++) {
    await page.evaluate(() => ((window as never as { waits: number[] }).waits.length = 0));
    for (const key of "value = 'x' + str(price)\n\nif value:") {
      await page.keyboard.press(key === "\n" ? "Enter" : key === " " ? "Space" : key, { delay: 40 });
    }
    await page.waitForTimeout(500);
    const waits = await page.evaluate(() => (window as never as { waits: number[] }).waits);
    sorted = [...waits].sort((a, b) => a - b);
    console.log(
      `typing in 5,000 lines: median ${sorted[waits.length >> 1].toFixed(1)} ms, longest ${sorted.at(-1)!.toFixed(1)} ms`,
    );
    if (sorted[Math.floor(sorted.length * 0.95)] < 80 && sorted[waits.length >> 1] < 35 && sorted.at(-1)! < 150) break;
  }
  expect(sorted.length).toBeGreaterThan(20);
  // Steady-state median must stay snappy; allow minor shared-runner spikes in p95
  expect(sorted[sorted.length >> 1]).toBeLessThan(35);
  expect(sorted[Math.floor(sorted.length * 0.95)]).toBeLessThan(80);
  expect(sorted.at(-1)).toBeLessThan(150);
  await expect(field).toHaveValue(/value = 'x' \+ str\(price\)/);
});

test("names with letters below the line are not cut off", async ({ page, project }) => {
  writeFileSync(join(project, "src", "__typing_pg__.py"), "");
  await openEditor(page, project);
  await entry(page, "src").click();
  await entry(page, "__typing_pg__.py").click();
  // A name that hides what overflows needs a line with room for the tails and the _ under it
  const roomy = (selector: string) =>
    page.locator(selector).evaluateAll((all) =>
      all.every((el) => {
        const style = getComputedStyle(el);
        return parseFloat(style.lineHeight) >= 1.4 * parseFloat(style.fontSize) && el.scrollHeight <= el.clientHeight;
      }),
    );
  expect(await roomy(".tree-open span")).toBe(true);
  expect(await roomy(".editor-nav .select-button span")).toBe(true);
  await page.getByRole("button", { name: "Find a file" }).click();
  await expect(page.getByRole("option", { name: "src/__typing_pg__.py" })).toBeVisible();
  expect(await roomy(".find-file .menu-label")).toBe(true);
});
