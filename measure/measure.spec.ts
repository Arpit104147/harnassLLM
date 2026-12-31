declare const process: { env: Record<string, string | undefined> };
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


for (const [name, count] of [["short", 60], ["long", 5_000]] as const) {
  test(`typing speed ${name}`, async ({ page, project }) => {
    const lines = Array.from({ length: count }, (_, i) =>
      i % 5 ? `    total_${i} = price * ${i}  # line ${i}` : `def part_${i}(price: int) -> int:`,
    );
    writeFileSync(join(project, "long.py"), lines.join("\n"));
    await openEditor(page, project);
    await entry(page, "long.py").click();
    const field = fieldOf(page, "long.py");
    await expect(page.locator(".code-colours .hljs-keyword").first()).toBeVisible();
    const half = count / 2 + 1;
    await field.evaluate((el: HTMLTextAreaElement, half) => {
      const middle = el.value.indexOf(`total_${half}`);
      el.focus();
      el.setSelectionRange(middle, middle);
      const waits: number[] = ((window as never as { waits: number[] }).waits = []);
      el.addEventListener("keydown", (e) => {
        requestAnimationFrame(() => setTimeout(() => waits.push(performance.now() - e.timeStamp)));
      });
    }, half);
    await page.locator(".code-field").evaluate((el, half) => (el.scrollTop = half * 20 - 200), half);
    for (let round = 0; round < 4; round++) {
      await page.evaluate(() => ((window as never as { waits: number[] }).waits.length = 0));
      for (const key of "value = 'x' + str(price)\n\nif value:") {
        await page.keyboard.press(key === "\n" ? "Enter" : key === " " ? "Space" : key, { delay: 40 });
      }
      await page.waitForTimeout(400);
      const sorted = (await page.evaluate(() => (window as never as { waits: number[] }).waits)).sort((a, b) => a - b);
      console.log(`MEASURE ${process.env.VERSION} ${name} ${round} ${sorted[sorted.length >> 1].toFixed(1)} ${sorted[Math.floor(sorted.length * 0.95)].toFixed(1)}`);
    }
  });
}
