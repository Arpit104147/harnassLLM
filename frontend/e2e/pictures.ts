// Takes the pictures in docs/pictures from invented demo data. Run with `npm run pictures`.
// To look at all pages in one design: LOOK=terminal THEME=dark PICTURES=/tmp/terminal npm run pictures
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { type Page, expect, test } from "@playwright/test";

const FOLDER = resolve(process.env.PICTURES ?? "../docs/pictures");
const { LOOK, THEME } = process.env;

/** The demo backend answers at once, so the speed under an answer would be nonsense. */
const HIDE = ".answer-stats { visibility: hidden !important; }";

test.beforeEach(async ({ page }) => {
  await page.addInitScript(
    ([look, theme]) => {
      if (look) localStorage.setItem("harnass_look", look);
      if (theme) localStorage.setItem("harnass_theme", theme);
    },
    [LOOK, THEME],
  );
});

/** Changes to the other theme, unless all pages are looked at in the same one. */
async function wear(page: Page, theme: "light" | "dark") {
  if (!THEME) await page.getByRole("button", { name: `Switch to ${theme} theme` }).click();
}

async function open(page: Page, mode: "Chat" | "Research" | "Code" | "Models") {
  await page.goto("/");
  await page.getByRole("tab", { name: mode }).click();
}

async function picture(page: Page, name: string) {
  // The pointer would leave a hover colour or a tooltip behind
  await page.mouse.move(0, 0);
  await page.waitForTimeout(500);
  await page.screenshot({ path: `${FOLDER}/${name}.png`, style: HIDE, animations: "disabled" });
}

async function ask(page: Page, button: string, text: string) {
  await page.getByRole("button", { name: button, exact: true }).click();
  await expect(page.getByRole("button", { name: /^Model:/ })).toHaveAccessibleName(/Gemma 4 26B/);
  const box = page.getByRole("textbox", { name: "Message", exact: true });
  await box.fill(text);
  await box.press("Enter");
}

test("chat", async ({ page }) => {
  await open(page, "Chat");
  await ask(page, "New chat", "List or tuple in Python: when do I use which?");
  await expect(page.getByRole("table")).toBeVisible();
  await picture(page, "chat");
});

test("a picture that moves", async ({ page }) => {
  await open(page, "Chat");
  await ask(page, "New chat", "Show me how a search tree works");
  await expect(page.getByRole("img", { name: /^Binary search tree/ })).toBeVisible();
  await page.getByRole("button", { name: "Next" }).click();
  await expect(page.getByText("45 is smaller than 50, so go left.")).toBeVisible();
  await picture(page, "show-it");
});

test("a page beside the chat", async ({ page }) => {
  await open(page, "Chat");
  await ask(page, "New chat", "Make a small web page that works out a tip");
  await page.getByRole("button", { name: "Preview html artifact" }).click();
  const inside = page.locator("iframe").contentFrame();
  await inside.getByRole("button", { name: "Work it out" }).click();
  await expect(inside.getByText("55.00")).toBeVisible();
  await picture(page, "preview");
});

test("a finished research", async ({ page }) => {
  const question = "Tell me about balanced search trees and their use in practice";
  await open(page, "Research");
  await ask(page, "New research", question);
  const research = page.getByRole("article", { name: "Research" });
  await expect(research.getByRole("region", { name: "Short answer" })).toBeVisible({ timeout: 40_000 });
  await research.getByRole("heading", { name: question }).scrollIntoViewIfNeeded();
  await picture(page, "research");
});

test("code asks before it changes a file", async ({ page }) => {
  await open(page, "Code");
  await ask(page, "New session in workspace", "edit app: raise the version number");
  await expect(page.getByRole("dialog", { name: "Permission Required" })).toBeVisible();
  await picture(page, "code");
  await wear(page, "dark");
  await page.getByRole("button", { name: "Allow once" }).click();
  await page.getByRole("tab", { name: "Changes" }).click();
  await expect(page.getByRole("button", { name: "Undo" })).toBeVisible();
  await picture(page, "code-dark");
  await wear(page, "light");
});

test("a long job waits after a task that did not work", async ({ page }) => {
  await open(page, "Code");
  const details = page.getByRole("complementary", { name: "Details" });
  // The demo server has a project of its own for this
  const workspace = (await page.locator(".topbar .chip").getAttribute("title")) ?? "";
  await page.getByRole("button", { name: "Open a project" }).click();
  await page.getByLabel("Folder").fill(workspace.replace(/workspace$/, "notes"));
  await page.getByRole("button", { name: "Open", exact: true }).click();
  await page.getByRole("button", { name: "Long job" }).click();
  const box = page.getByRole("textbox", { name: "Message", exact: true });
  await box.fill("Make the notes program useful. It should keep the notes in a file, find a word in all of them, tick off a note, and have a help text.");
  await box.press("Enter");
  await details.getByRole("button", { name: "Accept edits" }).click();
  await details.getByRole("button", { name: "Start" }).click();
  // The second task takes long in the demo, until it was paused once
  await expect(page.getByText(/Still looking/)).toBeVisible();
  await details.getByRole("button", { name: "Pause" }).click();
  await details.getByRole("button", { name: "Continue" }).click();
  await expect(details.getByRole("button", { name: "Try again" })).toBeVisible({ timeout: 20_000 });
  await picture(page, "long-job");
});

test("models", async ({ page }) => {
  await open(page, "Models");
  await page.getByRole("button", { name: "Tiny Talker 3B", exact: true }).click();
  await expect(page.getByText("Memory needed")).toBeVisible();
  await picture(page, "models");

  await page.getByRole("button", { name: "Load model" }).click();
  const load = page.getByRole("dialog", { name: "Load Tiny Talker 3B" });
  await expect(load.getByRole("textbox", { name: "Context Length" })).toHaveValue("16384");
  await expect(load.getByTestId("memory-total")).toContainText("GB");
  await picture(page, "load-window");
  await load.getByRole("button", { name: "Cancel" }).click();

  await page.getByRole("button", { name: "Find models" }).click();
  await page.getByRole("list", { name: "Models" }).getByRole("button", { name: /^Pocket Helper/ }).click();
  await expect(page.getByRole("heading", { name: "Highlights" })).toBeVisible();
  await picture(page, "find-models");
});

test("skills", async ({ page }) => {
  await open(page, "Code");
  await page.getByRole("button", { name: "Skills", exact: true }).click();
  await page.getByLabel("Message to try").fill("plz fix teh login bug");
  await page.getByRole("button", { name: /^Fix an error/ }).last().click();
  await picture(page, "skills");
});

test("designs", async ({ page }) => {
  await open(page, "Chat");
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.getByRole("dialog", { name: "Settings" }).getByRole("tab", { name: "Design" }).click();
  await picture(page, "designs");
});

test("cloud services", async ({ page, request }) => {
  const headers = { Authorization: "Bearer e2e-secret-token" };
  for (const [service, key] of [["sarvam", "sk_demo1234567890"], ["groq", "gsk_demo1234567890"]]) {
    await request.put(`http://127.0.0.1:18765/cloud/${service}`, { headers, data: { key } });
  }
  await open(page, "Chat");
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await page.getByRole("button", { name: /^Model:/ }).click();
  await page.getByRole("menuitem", { name: /^Models from/ }).click();
  await page.getByRole("menuitemradio", { name: "Cloud services" }).click();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  const settings = page.getByRole("dialog", { name: "Settings" });
  await settings.getByRole("tab", { name: "Model source" }).click();
  await expect(settings.getByRole("region", { name: "Connected services" }).getByText("Groq")).toBeVisible();
  await picture(page, "model-source");
});

test("profile", async ({ page }) => {
  await open(page, "Chat");
  await wear(page, "dark");
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  const settings = page.getByRole("dialog", { name: "Settings" });
  await settings.getByRole("tab", { name: "Profile" }).click();
  await settings.getByLabel("Full name").fill("Sam Rivera");
  await settings.getByLabel("What should the model call you?").fill("Sam");
  await settings.getByLabel("What do you do?").fill("Student");
  await settings.getByLabel(/^How do you like your answers/).fill("Short answers in simple English, with one example.");
  await settings.getByRole("button", { name: "Save" }).click();
  await expect(settings.getByText(/adds about \d+ tokens/)).toBeVisible();
  await picture(page, "profile-dark");
});

const CART = `"""The shopping cart of a small shop."""

from dataclasses import dataclass, field

from shop.prices import PRICES, with_tax


@dataclass
class Cart:
    """What was chosen, and how often."""

    lines: dict[str, int] = field(default_factory=dict)

    def add(self, name: str, count: int = 1) -> None:
        if name not in PRICES:
            raise KeyError(f"We do not sell {name!r}")
        self.lines[name] = self.lines.get(name, 0) + count

    def total(self) -> int:
        """The price of everything, in cents."""
        net = sum(PRICES[name] * count for name, count in self.lines.items())
        return with_tax(net)  # one rounding, at the end
`;

test("editor", async ({ page, request }) => {
  const around = mkdtempSync(join(tmpdir(), "harnass-pictures-"));
  const root = join(around, "shop");
  for (const folder of ["shop", "tests"]) mkdirSync(join(root, folder), { recursive: true });
  writeFileSync(join(root, "shop", "__init__.py"), "");
  writeFileSync(join(root, "shop", "cart.py"), CART);
  writeFileSync(join(root, "shop", "prices.py"), 'PRICES = {"apple": 40, "bread": 320}\n');
  writeFileSync(join(root, "tests", "test_cart.py"), "from shop.cart import Cart\n");
  writeFileSync(join(root, "README.md"), "# Shop\n");
  const headers = { Authorization: "Bearer e2e-secret-token" };
  await request.post("http://127.0.0.1:18765/sessions", {
    headers,
    data: { workspace_root: root, title: "Add a cart", active_model_id: "gemma-4-26b" },
  });

  await page.goto("/");
  await page.getByRole("tab", { name: "Editor" }).click();
  await page.getByRole("combobox", { name: "Project" }).click();
  await page.getByRole("option", { name: "shop" }).click();
  const files = page.getByRole("navigation", { name: "Files" });
  for (const name of ["shop", "tests", "prices.py", "cart.py"]) {
    await files.getByRole("button", { name, exact: true }).click();
  }
  await expect(page.locator(".code-field:not([hidden]) .hljs-keyword").first()).toBeVisible();
  await picture(page, "editor");

  await request.delete(`http://127.0.0.1:18765/workspaces?${new URLSearchParams({ workspace_root: root })}`, { headers });
  rmSync(around, { recursive: true, force: true });
});
