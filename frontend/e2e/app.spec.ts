import { resolve } from "node:path";
import { type Page, expect, test as base } from "@playwright/test";

const PIXEL = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==",
  "base64",
);

/** A script error in the page fails the test, even if everything looks fine. */
const test = base.extend<{ noScriptErrors: void }>({
  noScriptErrors: [
    async ({ page }, use) => {
      const errors: string[] = [];
      page.on("pageerror", (err) => errors.push(err.message));
      page.on("console", (msg) => {
        if (msg.type() === "error" && !msg.text().startsWith("Failed to load resource")) {
          errors.push(msg.text());
        }
      });
      await use();
      expect(errors).toEqual([]);
    },
    { auto: true },
  ],
});

function parts(page: Page) {
  return {
    box: page.getByRole("textbox", { name: "Message", exact: true }),
    chat: page.locator(".chat-scroll"),
    row: (title: string) => page.locator(".session-open", { hasText: title }),
    modelButton: page.getByRole("button", { name: /^Model:/ }),
    details: page.getByRole("complementary", { name: "Details" }),
  };
}

async function start(page: Page, mode: "Chat" | "Code") {
  await page.goto("/");
  await page.getByRole("tab", { name: mode }).click();
  // Tests share one server, so another one may have changed the current project
  const button = mode === "Chat" ? "New chat" : "New session in workspace";
  await page.getByRole("button", { name: button, exact: true }).click();
  await expect(parts(page).modelButton).toHaveAccessibleName(/Gemma 4 26B/);
}

/** Ask in a new conversation. */
async function ask(page: Page, text: string) {
  const { box, chat } = parts(page);
  await page.getByRole("button", { name: /^New (chat|session)$/ }).click();
  await box.fill(text);
  await box.press("Enter");
  await expect(chat.getByText(text, { exact: true })).toBeVisible();
}

test("chat shows reading progress, and a question can be edited and retried", async ({ page }) => {
  const { box, chat, row } = parts(page);
  await start(page, "Chat");
  await expect(page.getByRole("button", { name: /^Permissions/ })).toHaveCount(0);

  await ask(page, "read this slowly please");
  await expect(page.getByRole("progressbar", { name: "Reading your message" })).toHaveAttribute(
    "aria-valuenow",
    /^[1-9]\d$/,
  );
  await expect(page.getByRole("status")).toContainText(/\d+% · about \d+ s left/);
  await expect(chat.getByText("All read.")).toBeVisible();
  await expect(page.getByRole("status")).toHaveCount(0);

  await chat.getByRole("button", { name: "Edit message" }).click();
  await chat.getByRole("textbox", { name: "Edit message" }).fill("hello edited question");
  await chat.getByRole("button", { name: "Send" }).click();
  await expect(chat.getByRole("heading", { name: "Summary" })).toBeVisible();
  // The old answer stays visible for a moment, so wait until the new one has arrived in full
  const answered = page.waitForResponse((r) => r.url().endsWith("/chat")).then((r) => r.finished());
  await chat.getByRole("button", { name: "Try again" }).click();
  await answered;
  await expect(chat.getByRole("button", { name: "Try again" })).toBeVisible();
  const speed = chat.getByLabel("Speed of this answer");
  await expect(speed).toContainText(/tok\/s28 tokens.*to first token.*total/);
  await page.reload();
  await expect(speed).toContainText(/tok\/s28 tokens.*to first token.*total/);
  await expect(chat.getByRole("heading", { name: "Summary" })).toHaveCount(1);
  await expect(chat.getByText("hello edited question", { exact: true })).toHaveCount(1);
  await expect(chat.getByText("read this slowly please")).toHaveCount(0);

  // Search looks inside the messages too
  await page.getByRole("searchbox").fill("edited quest");
  await expect(row("hello edited question").first()).toBeVisible();
  await page.getByRole("searchbox").fill("nobody wrote this");
  await expect(page.getByText("Nothing found.")).toBeVisible();
  await page.getByRole("button", { name: "Clear search" }).click();
  await expect(box).toBeVisible();
});

test("chat takes files, and the menu offers what each model can do", async ({ page }) => {
  const { box, chat, modelButton } = parts(page);
  await start(page, "Chat");

  await page.getByLabel("Add files").setInputFiles([
    { name: "cat.png", mimeType: "image/png", buffer: PIXEL },
    { name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("buy milk") },
  ]);
  await box.fill("what is in the picture");
  await box.press("Enter");
  await expect(chat.getByText("I can see 1 picture.")).toBeVisible();
  await expect(chat.getByRole("img", { name: "cat.png" })).toBeVisible();
  await page.reload();
  await expect(chat.getByRole("img", { name: "cat.png" })).toBeVisible();
  await expect(chat.getByText("notes.txt")).toBeVisible();

  // Gemma only knows on and off; Inkling has named levels and cannot see pictures
  await modelButton.click();
  await page.getByRole("menuitem", { name: /Thinking/ }).click();
  await page.getByRole("menuitemradio", { name: "On", exact: true }).click();
  await expect(modelButton).toHaveText("Gemma 4 26BThinking");
  await modelButton.click();
  await page.getByRole("menuitemradio", { name: /Inkling 2 Mini/ }).click();
  await expect(chat.getByText("Model changed to Inkling 2 Mini")).toBeVisible();
  await modelButton.click();
  await page.getByRole("menuitem", { name: /Effort/ }).click();
  await page.getByRole("menuitemradio", { name: "Max" }).click();
  await page.reload();
  await expect(modelButton).toHaveText("Inkling 2 MiniMax");
  await page.getByLabel("Add files").setInputFiles({ name: "dog.png", mimeType: "image/png", buffer: PIXEL });
  await expect(page.getByText("This model cannot see pictures.")).toBeVisible();
});

test("code asks before an edit, can undo it, and every panel opens", async ({ page }) => {
  const { box, chat, details } = parts(page);
  await start(page, "Code");
  await page.getByRole("button", { name: "Explain this project" }).click();
  await expect(box).toHaveValue("Explain how this project is organised");
  await box.fill("@app");
  await page.getByRole("button", { name: "@src/app.py" }).click();
  await expect(box).toHaveValue("@src/app.py ");

  await box.fill("edit app");
  await box.press("Enter");
  const approval = page.getByRole("dialog", { name: "Permission Required" });
  await expect(approval.getByText("Edit src/app.py?")).toBeVisible();
  await expect(approval.getByText("VERSION = 2")).toBeVisible();
  await approval.getByRole("button", { name: "Allow once" }).click();
  await expect(chat.getByText(/^Updated/)).toBeVisible();
  await expect(chat.getByText("Read 1 file, edited 1 file")).toBeVisible();

  await page.getByRole("button", { name: "1 changed file" }).click();
  await details.getByRole("button", { name: "Undo" }).click();
  await expect(chat.getByText("Put back app.py as it was before the edit")).toBeVisible();

  await box.fill("/checkpoint done with the edit");
  await box.press("Enter");
  await expect(chat.getByText(/^Older messages archived/)).toBeVisible();
  await details.getByRole("tab", { name: "Archive" }).click();
  await details.getByRole("button", { name: /edit app.* \d+ messages?$/ }).click();
  await expect(details.getByRole("heading", { name: "Message 1" })).toBeVisible();
  await expect(details.getByText(/edit app/).first()).toBeVisible();

  await details.getByRole("tab", { name: "Context" }).click();
  await expect(details.getByText("Context used")).toBeVisible();
  await details.getByRole("tab", { name: "Notes" }).click();
  await expect(details.getByText("What was done")).toBeVisible();
  await details.getByRole("tab", { name: "Terminal" }).click();
  await details.getByRole("textbox", { name: "Command" }).fill("ls");
  await details.getByRole("button", { name: "Run" }).click();
  await expect(details.getByText("README.md")).toBeVisible();

  await page.keyboard.press("Control+k");
  await page.getByRole("textbox", { name: "Find a command" }).fill("project map");
  await page.keyboard.press("Enter");
  await details.getByRole("button", { name: "Rebuild" }).click();
  // Reading the code takes a while on a busy computer
  await expect(details.getByText(/\d+ parts of the code found/)).toBeVisible({ timeout: 30_000 });
});

test("accepted edits need no question, and the project's own notes are shown", async ({ page }) => {
  const { box, chat } = parts(page);
  const permissions = page.getByRole("button", { name: /^Permissions/ });
  await start(page, "Code");
  await expect(permissions).toHaveText("Ask before edits");

  // With the keyboard: the menu opens on the current choice
  await permissions.press("Enter");
  await expect(page.getByRole("menuitemradio", { name: /^Ask before edits/ })).toBeFocused();
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  await expect(permissions).toHaveText("Accept edits");
  await expect(permissions).toBeFocused();

  await box.fill("edit third");
  await box.press("Enter");
  await expect(chat.getByText(/^Updated/)).toBeVisible();
  await expect(page.getByRole("dialog", { name: "Permission Required" })).toHaveCount(0);
  await chat.getByRole("button", { name: /Read 1 file, edited 1 file/ }).click();
  await chat.getByRole("button", { name: "Edit src/third.py" }).click();
  await expect(chat.getByText("VERSION = 1", { exact: true })).toBeVisible();
  await page.reload(); // the choice and the change belong to the session
  await expect(permissions).toHaveText("Accept edits");
  await chat.getByRole("button", { name: /Read 1 file, edited 1 file/ }).click();
  await chat.getByRole("button", { name: "Edit src/third.py" }).click();
  await expect(chat.getByText("VERSION = 1", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "New session in workspace", exact: true }).click();
  await expect(permissions).toHaveText("Ask before edits");
  await page.getByRole("button", { name: "AGENTS.md" }).click();
  const settings = page.getByRole("dialog", { name: "Settings" });
  await expect(settings.getByText("Prices are in cents.")).toBeVisible();
  await settings.getByRole("switch", { name: "Let the model read AGENTS.md" }).click();
  await settings.getByRole("button", { name: "Save" }).click();
  await expect(settings.getByText("Saved", { exact: true })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByText("The model starts with this project's")).toHaveCount(0);
});

test("an engine failure is explained in the chat", async ({ page }) => {
  const { chat } = parts(page);
  await start(page, "Chat");
  await ask(page, "vulkan device lost test");
  await expect(chat.getByRole("alert")).toContainText(/ErrorDeviceLost/);
  await expect(page.getByRole("button", { name: "Send" })).toBeVisible();
  await page.reload();
  await expect(chat.getByRole("alert")).toContainText(/ErrorDeviceLost/);
});

test("the app says why it ended an answer, and the model can go on", async ({ page }) => {
  const { chat } = parts(page);
  const settings = page.getByRole("dialog", { name: "Settings" });
  await start(page, "Code");
  await page.getByRole("button", { name: "Settings" }).click();
  await settings.getByRole("tab", { name: "General" }).click();
  await settings.getByLabel("Most steps for one message").fill("10");
  await settings.getByRole("button", { name: "Save" }).click();
  await expect(settings.getByText("Saved", { exact: true })).toBeVisible();
  await page.keyboard.press("Escape");

  // The skill that was added to a question is only shown while this window watched
  const words = async () => (await chat.innerText()).replace(/^Skill:.*$/m, "").split(/\s+/).join(" ");
  for (const [question, reason] of [
    ["read line after line", "Stopped after 10 steps."],
    ["read it again and again", "Stopped, because it was going in circles."],
    ["read a file that is gone", "Stopped, because the same error kept coming back."],
  ]) {
    await ask(page, question);
    const row = chat.locator(".cut-off-row");
    await expect(row).toHaveText(`${reason}Continue`);
    const shown = await words();
    await page.reload();
    await expect(row).toHaveText(`${reason}Continue`);
    expect(await words()).toBe(shown);
    await row.getByRole("button", { name: "Continue" }).press("Enter");
    await expect(chat.getByRole("heading", { name: "Summary" })).toBeVisible();
    await expect(row).toHaveText(reason);
  }
});

test("projects keep their own sessions, rules and settings", async ({ page }) => {
  const { chat } = parts(page);
  await start(page, "Code");
  const first = (await page.locator(".topbar .chip").getAttribute("title")) ?? "";
  const settings = page.getByRole("dialog", { name: "Settings" });

  await page.getByRole("button", { name: "Open a project" }).click();
  await page.getByLabel("Folder").fill("/does/not/exist");
  await page.getByRole("button", { name: "Open", exact: true }).click();
  await expect(page.getByText(/Workspace directory not found/)).toBeVisible();
  await page.getByLabel("Folder").fill(`${first}_two`);
  await page.getByRole("button", { name: "Open", exact: true }).click();
  await expect(page.getByRole("heading", { name: "What should we do in workspace_two?" })).toBeVisible();

  await page.getByRole("button", { name: "Settings" }).click();
  await settings.getByRole("tab", { name: "This project" }).click();
  await settings.getByLabel("Rules the model must follow").fill("Always run the tests.");
  await settings.getByRole("button", { name: "Save" }).click();
  await expect(settings.getByText("Saved", { exact: true })).toBeVisible();
  await page.keyboard.press("Escape");

  await ask(page, "hello from the second project");
  await expect(chat.getByRole("heading", { name: "Summary" })).toBeVisible();
  const second = page.getByRole("region", { name: "Project workspace_two" });
  await expect(second.getByRole("button", { name: "hello from the second project", exact: true })).toBeVisible();

  await page.getByRole("button", { name: "New session in workspace", exact: true }).click();
  await page.getByRole("button", { name: "Settings" }).click();
  await settings.getByRole("tab", { name: "This project" }).click();
  await expect(settings.getByLabel("Rules the model must follow")).toHaveValue("");
  await page.keyboard.press("Escape");

  await page.getByRole("button", { name: "Delete project workspace_two from this list" }).click();
  await page.getByRole("button", { name: "Confirm delete project workspace_two from this list" }).click();
  await expect(second).toHaveCount(0);

  await page.getByRole("button", { name: "Switch to dark theme" }).click();
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
});

test("a skill can be made, chosen, left out and deleted", async ({ page }) => {
  const { box, chat } = parts(page);
  await start(page, "Code"); // without a session of its own it would write into one of another test
  await page.getByRole("button", { name: "Skills" }).click();
  await page.getByLabel("Message to try").fill("plz fix teh crash");
  await expect(page.getByTitle(/^Would be used/)).toHaveText("Fix an error /debug-verify");
  // What is typed but not sent yet is still there after a look at another page
  await page.getByRole("tab", { name: "Code" }).click();
  await box.fill("half a message");
  await page.getByRole("button", { name: "Skills" }).click();
  await page.getByRole("tab", { name: "Code" }).click();
  await expect(box).toHaveValue("half a message");
  await page.getByRole("button", { name: "Skills" }).click();

  await page.getByRole("button", { name: "New skill" }).click();
  await page.getByLabel("Name", { exact: true }).fill("ledger-rules");
  await page.getByLabel("Words that call it").fill("ledger!, booking");
  await page.getByLabel("What to tell the model").fill("1. Amounts are in cents.");
  await page.getByRole("button", { name: "Save" }).click();
  const own = page.getByRole("region", { name: "Your own" });
  await expect(own.getByRole("button", { name: /^Ledger rules/ })).toBeVisible();

  await page.getByRole("tab", { name: "Code" }).click();
  await box.fill("add a ledger page");
  const remove = page.getByRole("button", { name: "Send without the skill Ledger rules" });
  await expect(remove).toBeVisible();
  const sent = page.waitForRequest((r) => r.url().endsWith("/chat") && r.method() === "POST");
  await remove.click();
  await box.press("Enter");
  expect((await sent).postDataJSON().skill).toBe("none");
  await expect(chat.getByRole("heading", { name: "Summary" })).toBeVisible();

  await page.getByRole("button", { name: "Skills" }).click();
  await own.getByRole("button", { name: /^Ledger rules/ }).click();
  const bin = page.getByRole("button", { name: "Delete Ledger rules" });
  await expect(bin).toHaveCSS("opacity", "1"); // seen without the mouse being on it
  await bin.click();
  await page.getByRole("button", { name: "Confirm delete Ledger rules" }).click();
  await expect(own).toHaveCount(0);
});

test("a model can be set up, loaded, used in a chat and unloaded", async ({ page }) => {
  const { box, chat, modelButton } = parts(page);
  const card = page.locator(".engine-card");
  await page.goto("/");
  await page.getByRole("tab", { name: "Models" }).click();
  await page.getByRole("button", { name: "Text embedding" }).click();
  await expect(page.getByRole("button", { name: "Word Finder", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Tiny Talker 3B", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "All models" }).click();
  await page.getByRole("button", { name: "Tiny Talker 3B", exact: true }).click();
  await expect(page.getByText("Memory needed")).toBeVisible();

  await page.getByRole("button", { name: "Load model" }).click();
  const dialog = page.getByRole("dialog", { name: "Load Tiny Talker 3B" });
  await dialog.getByRole("textbox", { name: "Context Length" }).fill("8192");
  await dialog.getByRole("textbox", { name: "Context Length" }).press("Control+Enter");
  await expect(dialog).toHaveCount(0);
  await expect(card).toContainText("Loaded · 8k context");
  await expect(page.getByRole("img", { name: "Has its own settings" })).toBeVisible();

  await page.getByRole("button", { name: "Use in new chat" }).click();
  await expect(modelButton).toHaveAccessibleName(/Tiny Talker 3B, Thinking: Off/);
  await box.fill("hello engine");
  await box.press("Enter");
  await expect(chat.getByText(/^Hello from demo\/tiny-talker-3b/)).toBeVisible();
  await expect(chat.getByLabel("Speed of this answer")).toContainText("10.0 tok/s");

  await page.getByRole("button", { name: "Unload the model" }).click();
  await expect(card).toContainText("Loads with your first message");
  await box.fill("and once more");
  await box.press("Enter"); // loads again by itself
  await expect(chat.getByText(/^Hello from demo\/tiny-talker-3b/)).toHaveCount(2);
});

const BACKEND = "http://127.0.0.1:18765";

test("a model is loaded from the chat with settings for this time only", async ({ page, request }) => {
  const { box, modelButton } = parts(page);
  const card = page.locator(".engine-card");
  const headers = { Authorization: "Bearer e2e-secret-token" };
  const settings = async () =>
    (
      await request.get(`${BACKEND}/library/settings?model_id=demo/big-builder-35b-a3b`, { headers })
    ).json();
  await page.goto("/");
  // This chat shall run on the app's own engine
  await page.getByRole("tab", { name: "Models" }).click();
  await page.getByRole("button", { name: "Tiny Talker 3B", exact: true }).click();
  await page.getByRole("button", { name: "Use in new chat" }).click();
  await expect(box).toBeVisible();
  await modelButton.click();
  await page.getByRole("menuitem", { name: /^Load settings of Big Builder/ }).click();
  const dialog = page.getByRole("dialog", { name: /^Load Big Builder/ });
  const context = dialog.getByRole("textbox", { name: "Context Length" });
  await expect(context).toHaveValue("16384");
  await dialog.getByRole("switch", { name: "Show advanced settings" }).click();
  await expect(dialog.getByRole("slider", { name: "Number of Experts slider" })).toBeVisible();

  // Dragging stays smooth: no task may hold up the screen
  const slider = dialog.getByRole("slider", { name: "Context Length slider" });
  const at = (await slider.boundingBox())!;
  await page.evaluate(() => {
    const seen: number[] = [];
    (window as unknown as { longest: number[] }).longest = seen;
    new PerformanceObserver((list) => seen.push(...list.getEntries().map((e) => e.duration))).observe({
      type: "longtask",
    });
  });
  const y = at.y + at.height / 2;
  await page.mouse.move(at.x + 6, y);
  await page.mouse.down();
  for (let step = 0; step <= 120; step++) {
    await page.mouse.move(at.x + 6 + ((at.width - 12) * (step % 61)) / 60, y);
    await page.waitForTimeout(16);
  }
  const tasks = await page.evaluate(() => (window as unknown as { longest: number[] }).longest);
  console.log(`longest task while dragging: ${Math.max(0, ...tasks)} ms`);
  expect(Math.max(0, ...tasks)).toBeLessThan(200);
  await page.mouse.move(at.x + at.width - 2, y);
  await page.mouse.up();
  await expect(context).toHaveValue("32768");

  // The menu lies over the window, and Escape closes only the menu
  await dialog.getByRole("combobox", { name: "Flash Attention" }).click();
  await expect(page.getByRole("option", { name: "On", exact: true })).toBeInViewport();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("listbox")).toHaveCount(0);
  await expect(dialog).toBeVisible();

  await dialog.getByRole("checkbox", { name: /Remember settings/ }).uncheck();
  await dialog.getByRole("button", { name: /^Load (Model|anyway)$/ }).click();
  await expect(card).toContainText("Loaded · 32k context");
  await expect(modelButton).toHaveAccessibleName(/Big Builder/);
  const found = await settings();
  expect(found.in_use.context_length).toBe(32768);
  expect(found.settings.load.context_length).toBeNull();
  await page.getByRole("button", { name: "Unload the model" }).click();
});

test("the recommended engine is downloaded, updated, and swapped for processor only", async ({ page, request }) => {
  await page.goto("/");
  await page.getByRole("tab", { name: "Models" }).click();
  await page.getByRole("button", { name: "Engine", exact: true }).click();
  const vulkan = page.getByRole("listitem", { name: "Vulkan" });
  const cpu = page.getByRole("listitem", { name: "Processor only" });
  const inUse = page.getByRole("button", { name: /^Engine in use:/ });
  await expect(page.getByText("Intel Iris Xe, works with Vulkan")).toBeVisible();
  await expect(vulkan.getByText("Recommended")).toBeVisible();
  await vulkan.getByRole("button", { name: /^Download .* Vulkan$/ }).click();
  await expect(vulkan.getByText("Latest version")).toBeVisible();
  await expect(inUse).toHaveAccessibleName("Engine in use: llama.cpp Vulkan b7");

  await request.post("http://127.0.0.1:18765/e2e/publish?build=b8&version=v1.1.0", {
    headers: { Authorization: "Bearer e2e-secret-token" },
  });
  await page.getByRole("button", { name: "Check for updates" }).click();
  await expect(page.getByRole("img", { name: "Update available" })).toBeVisible();
  await vulkan.getByRole("button", { name: "Update Vulkan to b8" }).click();
  await expect(vulkan.getByText("Latest version")).toBeVisible();
  await expect(inUse).toHaveAccessibleName("Engine in use: llama.cpp Vulkan b8");
  await expect(page.getByRole("img", { name: "Update available" })).toHaveCount(0);

  await cpu.getByRole("button", { name: /^Download .* Processor only$/ }).click();
  await expect(inUse).toHaveAccessibleName("Engine in use: llama.cpp, processor only b8");

  // Back to how it was, for the other tests, with the keyboard
  await inUse.press("Enter");
  await page.getByRole("menuitemradio", { name: /^fakes/ }).press("Enter");
  await expect(inUse).toHaveAccessibleName(/^Engine in use: fakes/);
});

test("a model can be found, read about and downloaded with the keyboard alone", async ({ page }) => {
  const outside: string[] = [];
  page.on("request", (r) => {
    if (!["127.0.0.1", ""].includes(new URL(r.url()).hostname)) outside.push(r.url());
  });
  const { box } = parts(page);
  await start(page, "Chat");
  await page.getByRole("tab", { name: "Models" }).press("Enter");
  await page.getByRole("button", { name: "Find models" }).press("Enter");
  const results = page.getByRole("list", { name: "Models" });
  await expect(results.getByRole("button", { name: /^Pocket Helper 4B/ })).toBeVisible();
  await expect(page.getByText("Quiet Giant 400B")).toHaveCount(0);
  await page.getByRole("checkbox", { name: /^Fits on this computer/ }).press("Space");
  await expect(results.getByRole("button", { name: /^Quiet Giant 400B/ })).toBeVisible();
  await page.getByRole("radio", { name: "Best match" }).press("ArrowDown");
  await expect(results.getByRole("button").first()).toHaveAccessibleName(/^Quiet Giant 400B/);

  const words = page.getByRole("searchbox", { name: "Search models by name or author" });
  await words.fill("demo helper");
  await expect(results.getByRole("button")).toHaveCount(1);
  await words.press("ArrowDown");
  await page.keyboard.press("Enter");
  const model = page.getByRole("article", { name: "demo/Pocket-Helper-4B-GGUF" });
  await expect(model.getByRole("heading", { name: "Highlights" })).toBeVisible();
  await expect(model.locator(".search-summary")).toContainText("Pocket Helper is a small model for chatting");
  await expect(model.locator("img, iframe, script")).toHaveCount(0);
  await expect(model.getByText("2 helper files")).toBeVisible();

  await model.getByRole("button", { name: /^Download Q4_K_M/ }).press("Enter");
  await page.getByRole("button", { name: /^Downloads: \d+%/ }).press("Enter");
  await page.getByRole("button", { name: "Pause: Pocket Helper 4B Q4_K_M" }).press("Enter");
  await expect(page.getByText(/^Paused · /)).toBeVisible();
  await page.getByRole("button", { name: "Continue: Pocket Helper 4B Q4_K_M" }).press("Enter");
  await expect(page.getByText(/ MB\/s · about /)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("region", { name: "Downloads" })).toHaveCount(0);

  // It goes on while another screen is open
  await page.getByRole("tab", { name: "Chat" }).press("Enter");
  await expect(box).toBeVisible();
  await page.getByRole("tab", { name: "Models" }).press("Enter");
  await page.getByRole("button", { name: "Find models" }).press("Enter");
  await expect(words).toHaveValue("demo helper");
  await expect(model.getByText("On this computer")).toBeVisible({ timeout: 20_000 });
  await page.getByRole("button", { name: "Downloads" }).press("Enter");
  await page.getByRole("button", { name: "Show in library" }).press("Enter");
  const panel = page.getByRole("complementary", { name: "Pocket Helper 4B" });
  await expect(panel.getByText("Memory needed")).toBeVisible();
  await expect(panel.getByRole("button", { name: "Load model" })).toBeEnabled();
  expect(outside).toEqual([]);
});

test("the model search works in a small window", async ({ page }) => {
  await page.setViewportSize({ width: 560, height: 780 });
  await page.goto("/");
  await page.getByRole("button", { name: "Show the sidebar" }).click();
  await page.getByRole("tab", { name: "Models" }).click();
  await page.getByRole("button", { name: "Find models" }).click();
  const result = page.getByRole("button", { name: /^Bright Coder 9B/ });
  await result.click();
  await expect(result).toBeHidden(); // one side at a time
  const back = page.getByRole("button", { name: "Back to the list" });
  await expect(back).toBeFocused();
  await expect(page.getByRole("button", { name: /^Download Q4_K_M/ })).toBeInViewport();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(560);
  await back.press("Enter");
  await expect(result).toBeVisible();
  await page.getByRole("button", { name: "Show the sidebar" }).click();
  await page.getByRole("radio", { name: "Most downloads" }).check();
  await page.getByRole("button", { name: "Hide the sidebar" }).click();
  await expect(page.getByRole("list", { name: "Models" }).getByRole("button").first()).toHaveAccessibleName(/^Pocket/);
});

test("the app notices when a model server starts", async ({ page }) => {
  await page.route("**/models?*", (route) =>
    route.fulfill({ status: 503, contentType: "application/json", body: '{"detail":"No server"}' }),
  );
  await page.goto("/");
  await page.getByRole("tab", { name: "Chat" }).click();
  await page.getByRole("button", { name: "New chat" }).click();
  await expect(page.getByRole("heading", { name: "First, start a model" })).toBeVisible();
  await page.unroute("**/models?*");
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(parts(page).modelButton).toHaveAccessibleName(/Gemma 4 26B/);
  await expect(page.locator(".engine-card")).toContainText("16k context");
});

test("each answer stays in its own chat, survives Stop, and never freezes the app", async ({ page }) => {
  const { chat, row } = parts(page);
  await start(page, "Chat");

  // A label like "c#" used to freeze the tab, and again on every start after that
  await ask(page, "csharp please");
  await expect(chat.getByText("int x = 1;")).toBeVisible();
  await expect(chat.getByRole("heading", { name: "Next steps" })).toBeVisible();
  await page.reload();
  await expect(chat.getByText("int x = 1;")).toBeVisible();

  // An answer that hit the length limit says so and can be continued
  await ask(page, "long answer please");
  await expect(chat.getByText("This answer reached the length limit.")).toBeVisible();
  await page.reload();
  await chat.getByRole("button", { name: "Continue" }).click();
  await expect(chat.getByText("Continue exactly where you stopped.")).toBeVisible();
  await expect(chat.getByRole("heading", { name: "Summary" })).toBeVisible();

  // An answer keeps running in the background without leaking into the open chat
  await ask(page, "slow stream background");
  await expect(chat.getByText(/chunk2/)).toBeVisible();
  await row("csharp please").click();
  await expect(chat.getByText("int x = 1;")).toBeVisible();
  await expect(page.getByRole("img", { name: "Answering" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Send" })).toBeVisible();
  await expect(chat.getByText(/chunk\d/)).toHaveCount(0);

  // Coming back shows the question once and the answer still growing
  await row("slow stream background").click();
  await expect(chat.getByText("slow stream background", { exact: true })).toHaveCount(1);
  await expect(page.getByRole("button", { name: "Stop" })).toBeVisible();
  await row("csharp please").click();
  await expect(page.getByRole("img", { name: "Answering" })).toHaveCount(0);
  await expect(page.locator(".session-row.active")).toContainText("csharp please");
  await expect(chat.getByText(/chunk\d/)).toHaveCount(0);
  await row("slow stream background").click();
  await expect(chat.getByText(/chunk29/)).toBeVisible();

  // Stop keeps what was already written, also after a restart
  await ask(page, "slow stream stopped");
  await expect(chat.getByText(/chunk2/)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(chat.getByText("Stopped", { exact: true })).toBeVisible();
  await page.reload();
  await expect(chat.getByText("slow stream stopped", { exact: true })).toBeVisible();
  await expect(chat.getByText(/chunk2/)).toBeVisible();
  await expect(chat.getByText("Stopped", { exact: true })).toBeVisible();
});

test("an approval waits in its own session, and switching modes keeps your place", async ({ page }) => {
  const { chat, row } = parts(page);
  const approval = page.getByRole("dialog", { name: "Permission Required" });
  await start(page, "Code");
  await ask(page, "edit other in the background");
  await expect(approval).toBeVisible();

  await page.getByRole("tab", { name: "Chat" }).click();
  await expect(approval).toHaveCount(0);
  await ask(page, "hello while it waits");
  await expect(chat.getByRole("heading", { name: "Summary" })).toBeVisible();

  await page.getByRole("tab", { name: "Code" }).click();
  await expect(approval).toBeVisible();
  await page.getByRole("button", { name: "New session", exact: true }).click();
  await expect(approval).toHaveCount(0);
  await expect(page.getByRole("img", { name: "Waiting for your approval" })).toBeVisible();
  await row("edit other in the background").click();
  await approval.getByRole("button", { name: "Deny…" }).click();
  await approval.getByPlaceholder(/instead/).fill("leave it");
  await approval.getByRole("button", { name: "Deny" }).click();
  await expect(chat.getByText(/Edit cancelled as requested/)).toBeVisible();
});

test("an extra tool can be added, used after a question, and removed again", async ({ page }) => {
  const { chat } = parts(page);
  const settings = page.getByRole("dialog", { name: "Settings" });
  const approval = page.getByRole("dialog", { name: "Permission Required" });
  const openTools = async () => {
    await page.getByRole("button", { name: "Settings", exact: true }).click();
    await settings.getByRole("tab", { name: "Extra tools (MCP)" }).click();
  };
  await start(page, "Chat");
  await openTools();
  await expect(settings.getByText(/MCP servers are programs/)).toBeVisible();
  await settings.getByRole("button", { name: "Add a server" }).click();
  const calc = { command: resolve("../.venv/bin/python"), args: [resolve("../tests/fakes/mcp_server.py")] };
  const mcpServers = { calc: { ...calc, env: { TEST_KEY: "<your key>" } }, broken: { command: "no-such-program" } };
  await settings.getByLabel("Text from the guide of the server").fill(JSON.stringify({ mcpServers }));
  await settings.getByRole("button", { name: "Add", exact: true }).click();

  // A server that does not work only says so
  await settings.getByRole("switch", { name: "Use broken" }).click();
  await expect(settings.getByText('The program "no-such-program" was not found.')).toBeVisible();

  await settings.getByRole("button", { name: "calc", exact: true }).click();
  await settings.getByRole("button", { name: "Fill in" }).click();
  await settings.getByLabel("Value 1").fill("key-12345678");
  await settings.getByRole("button", { name: "Save" }).click();
  await settings.getByRole("switch", { name: "Use calc" }).click();
  await settings.getByRole("checkbox", { name: "add", exact: true }).check();
  await expect(settings.getByText(/The ticked tools have about \d+ tokens/)).toBeVisible();
  await page.keyboard.press("Escape");

  await ask(page, "add 2 and 40");
  await expect(approval.getByText("Use add from calc?")).toBeVisible();
  await expect(approval.getByText("40", { exact: true })).toBeVisible();
  await approval.getByRole("button", { name: "Always allow" }).click();
  await expect(chat.getByText("The tool says: 42")).toBeVisible();
  await ask(page, "add 1 and 2");
  await expect(chat.getByText("The tool says: 3")).toBeVisible();

  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await settings.getByRole("tab", { name: "Permissions" }).click();
  await expect(settings.getByText("calc/add")).toBeVisible();
  await settings.getByRole("tab", { name: "Extra tools (MCP)" }).click();
  for (const name of ["calc", "broken"]) {
    await settings.getByRole("button", { name, exact: true }).click();
    await settings.getByRole("button", { name: `Delete ${name}` }).click();
    await settings.getByRole("button", { name: `Confirm delete ${name}` }).click();
    await expect(settings.getByRole("listitem", { name })).toHaveCount(0);
  }
  await settings.getByRole("tab", { name: "Permissions" }).click();
  await expect(settings.getByText("calc/add")).toHaveCount(0);
});

test("a profile is saved with the keyboard, and the app then greets by name", async ({ page }) => {
  await start(page, "Chat");
  const settings = page.getByRole("dialog", { name: "Settings" });
  await page.getByRole("button", { name: "Settings", exact: true }).press("Enter");
  await settings.getByLabel("Full name").fill("Sam Rivera");
  await settings.getByLabel("Full name").press("Enter");
  await expect(settings.getByText(/adds about \d+ tokens to every new chat/)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("heading", { name: "What can I do for you, Sam?" })).toBeVisible();
  await page.getByRole("button", { name: "Sam Rivera" }).press("Enter");
  // Other tests share this server, so the name goes again
  await settings.getByLabel("Full name").fill("");
  await settings.getByLabel("Full name").press("Enter");
  await expect(settings.getByText("An empty profile adds no tokens.")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("heading", { name: "What can I help with?" })).toBeVisible();
});

test("a long job is planned, changed, run, paused, taken back and finished", async ({ page }) => {
  const { box, chat, details } = parts(page);
  const press = (name: string) => details.getByRole("button", { name, exact: true }).click();
  const titles = details.getByRole("textbox", { name: /^Title/ });
  const session = page.locator(".session-row.active");
  await start(page, "Code");
  // In a project of its own, because going back brings back every file in it
  const first = (await page.locator(".topbar .chip").getAttribute("title")) ?? "";
  await page.getByRole("button", { name: "Open a project" }).click();
  await page.getByLabel("Folder").fill(first.replace(/workspace$/, "notes"));
  await page.getByRole("button", { name: "Open", exact: true }).click();
  await expect(page.getByRole("heading", { name: "What should we do in notes?" })).toBeVisible();

  // Everything at the message box stays on one line, also when a skill fits
  await box.fill("the tests are red, make them green");
  await expect(page.locator(".skill-chip")).toBeVisible();
  expect((await page.locator(".composer-row").boundingBox())?.height).toBeLessThan(40);

  await box.fill("/job");
  await box.press("Enter");
  await expect(page.getByRole("button", { name: "Long job" })).toHaveAttribute("aria-pressed", "true");
  await box.fill("Make the notes useful");
  await box.press("Enter");
  await expect(details.getByText("Writing the task list")).toBeVisible();
  await expect(chat.getByText("Make the notes useful", { exact: true })).toBeVisible();
  await expect(chat.getByText("This is my plan:")).toBeVisible();
  await expect(titles).toHaveCount(4);

  // The list is changed with the keyboard, and saves itself
  await details.getByRole("button", { name: "Add a task" }).press("Enter");
  await page.keyboard.type("Sing a song");
  await details.getByRole("button", { name: "Move up Sing a song" }).press("Enter");
  await expect(titles.nth(3)).toHaveValue("Sing a song");
  await expect(details.getByRole("button", { name: "Move up Sing a song" })).toBeFocused();
  await details.getByRole("button", { name: "Delete Sing a song", exact: true }).press("Enter");
  await page.keyboard.press("Enter");
  await expect(titles.nth(3)).toBeFocused();
  const saved = page.waitForResponse((r) => {
    const body = r.request().method() === "PUT" ? (r.request().postData() ?? "") : "";
    return body.includes("a short help text") && body.includes("python3 -m unittest");
  });
  await titles.nth(3).fill("Write a short help text");
  await expect(details.getByLabel("Check after each task with")).toHaveValue(/unittest|pytest/);
  await details.getByLabel("Check after each task with").fill("python3 -m unittest");
  await page.keyboard.press("Tab");
  await saved;
  await page.reload();
  await page.getByRole("button", { name: "Details", exact: true }).click();
  await expect(titles.nth(3)).toHaveValue("Write a short help text");
  await expect(session).toContainText("0 of 4");

  await expect(details.getByText("The job will wait for you at every change.")).toBeVisible();
  await press("Start");
  await expect(details.getByText("Waiting for your approval")).toBeVisible();
  await press("Accept edits");
  await page.getByRole("button", { name: "Allow once" }).click();
  await expect(details.getByText("Added store.py, which keeps the notes as JSON.")).toBeVisible();
  await expect(chat.getByText("Task 2 of 4: Find a word in all notes")).toBeVisible();
  await expect(chat.getByText(/Still looking/)).toBeVisible();
  await expect(box).toHaveAttribute("placeholder", /^The job is running/);
  await page.getByRole("button", { name: "Stop", exact: true }).click();
  await expect(details.getByText("Paused")).toBeVisible();
  await expect(session).toContainText("1 of 4");

  // The third task never works, so the job waits after three tries
  await press("Continue");
  await expect(details.getByRole("button", { name: "Try again" })).toBeVisible({ timeout: 25_000 });
  await expect(chat.getByText(/^Task 3 did not work out after 3 tries/)).toBeVisible();

  await press("Go back to before this: Find a word in all notes");
  const dialog = page.getByRole("dialog", { name: "Go back to before this task?" });
  await expect(dialog.getByRole("listitem")).toHaveText(["done.py", "search.py"]);
  await dialog.getByRole("button", { name: "Go back", exact: true }).click();
  await expect(details.getByText("You went back: 2 files removed.")).toBeVisible();
  await expect(session).toContainText("1 of 4");
  await press("Undo");
  await expect(session).toContainText("2 of 4");
  await press("Skip this task"); // and it goes on by itself
  await expect(details.getByText(/^3 tasks done, 1 skipped, in /)).toBeVisible();

  await page.reload();
  await expect(chat.locator(".divider")).toHaveText([
    "Task 1 of 4: Keep the notes in a file",
    "Task 2 of 4: Find a word in all notes",
    "Task 2 of 4: Find a word in all notes",
    "Task 3 of 4: Tick off a note",
    /^1 test fails: .*test_unknown_number\. Try 2 of 3$/,
    /^1 test fails: .*test_unknown_number\. Try 3 of 3$/,
    "Task 4 of 4: Write a short help text",
  ]);
  await page.getByRole("button", { name: "Details", exact: true }).click();
  await press("Remove the list");
  await press("Remove");
  await expect(details.getByText(/^For a big piece of work/)).toBeVisible();
});
