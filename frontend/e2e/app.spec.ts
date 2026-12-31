import { resolve } from "node:path";
import { type APIRequestContext, type Locator, type Page, expect, test as base } from "@playwright/test";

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
  // It shows what is saved. A page that reloads at once would take the request with it
  await expect(modelButton).toHaveText("Inkling 2 MiniMax");
  await page.reload();
  await expect(modelButton).toHaveText("Inkling 2 MiniMax");
  await page.getByLabel("Add files").setInputFiles({ name: "dog.png", mimeType: "image/png", buffer: PIXEL });
  await expect(page.getByText("This model cannot see pictures.")).toBeVisible();
});

test("chat shortening fits a narrow window in light and dark", async ({ page }) => {
  // Change only this page's limit. The other tests share the server.
  await page.route("**/settings", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), soft_token_cap: 1_000_000 } });
  });
  const { box, chat, details } = parts(page);
  await start(page, "Code");
  await box.fill("hello from a small window");
  await box.press("Enter");
  await expect(chat.getByRole("heading", { name: "Summary" })).toBeVisible();
  await page.getByRole("button", { name: "Hide the sidebar" }).click();
  await details.getByRole("tab", { name: "Context" }).click();
  await page.setViewportSize({ width: 480, height: 720 });

  async function fits(text: Locator) {
    await expect(text).toBeVisible();
    await text.scrollIntoViewIfNeeded();
    await expect(text).toBeInViewport();
    expect(await text.evaluate((el) => {
      const rect = el.getBoundingClientRect();
      return rect.left >= 0 && rect.right <= innerWidth &&
        el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1;
    }), await text.innerText()).toBe(true);
  }

  for (const colorScheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme });
    await expect(page.locator("html")).toHaveAttribute("data-theme", colorScheme);
    const limit = details.locator(".fact", { hasText: "Your limit for a chat" });
    await expect(limit).toContainText("12,288, because the model holds 16,384");
    await fits(limit);
    for (const action of ["archive", "fast-compress", "compress", "checkpoint"]) {
      await fits(details.locator(`button[aria-describedby="about-${action}"]`));
      await fits(details.locator(`#about-${action}`));
    }
    await fits(details.locator("p", { hasText: "/compress all" }));
    await details.getByRole("button", { name: "Start the next task fresh" }).click();
    const fresh = page.getByRole("dialog", { name: "Start the next task fresh?" });
    await fits(fresh.locator(".confirm-message"));
    await fresh.getByRole("button", { name: "Cancel" }).click();
    await details.getByRole("button", { name: "Change your limit for a chat" }).click();
    const settings = page.getByRole("dialog", { name: "Settings" });
    const warning = settings.getByRole("alert").filter({ hasText: "1,000,000" });
    await expect(warning).toContainText(/16,384.*12,288/);
    await fits(warning);
    await page.keyboard.press("Escape");
    await expect(settings).toBeHidden();
  }
});

test("code asks before an edit, can undo it, and every panel opens", async ({ page }) => {
  const { box, chat, details } = parts(page);
  await start(page, "Code");
  await page.getByRole("button", { name: "Explain this project" }).click();
  await expect(box).toHaveValue("Explain how this project is organised");
  await box.fill("@app");
  await page.getByRole("option", { name: "@src/app.py" }).click();
  await expect(box).toHaveValue("@src/app.py ");

  await box.fill("edit app");
  await box.press("Enter");
  const approval = page.getByRole("dialog", { name: "Permission Required" });
  // The first message of a session also waits for the project map, and other tests build theirs beside it
  await expect(approval.getByText("Edit src/app.py?")).toBeVisible({ timeout: 30_000 });
  await expect(approval.getByText("VERSION = 2")).toBeVisible();
  await approval.getByRole("button", { name: "Allow once" }).click();
  await expect(chat.getByText(/^Updated/)).toBeVisible();
  await expect(chat.getByText("Read 1 file, edited 1 file")).toBeVisible();

  await page.getByRole("button", { name: "1 changed file" }).click();
  await details.getByRole("button", { name: "Undo" }).click();
  await expect(chat.getByText("Put back app.py as it was before the edit")).toBeVisible();

  await box.fill("/checkpoint done with the edit");
  await box.press("Enter");
  const fresh = page.getByRole("dialog", { name: "Start the next task fresh?" });
  await expect(fresh.getByText("The model will no longer see this chat. It stays on your disk.")).toBeVisible();
  await fresh.getByRole("button", { name: "Cancel" }).click();
  await expect(chat.getByText(/^Task archived/)).toHaveCount(0);
  await details.getByRole("tab", { name: "Context" }).click();
  await details.getByRole("button", { name: "Start the next task fresh" }).click();
  await fresh.getByRole("button", { name: "Start fresh" }).click();
  await expect(chat.getByText(/^Task archived/)).toBeVisible();
  await details.getByRole("tab", { name: "Archive" }).click();
  await details.getByRole("button", { name: /edit app.* \d+ messages?$/ }).click();
  await expect(details.getByRole("heading", { name: "Message 1" })).toBeVisible();
  await expect(details.getByText(/edit app/).first()).toBeVisible();

  await details.getByRole("tab", { name: "Context" }).click();
  await expect(details.getByText("Context used")).toBeVisible();
  await details.getByRole("button", { name: "Change your limit for a chat" }).click();
  const settings = page.getByRole("dialog", { name: "Settings" });
  await expect(settings.getByRole("tab", { name: "Long chats" })).toHaveAttribute("aria-selected", "true");
  await page.keyboard.press("Escape");
  await details.getByRole("tab", { name: "Notes" }).click();
  await expect(details.getByText(/^What was done/)).toBeVisible();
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
  await expect(chat.getByText(/^Updated/)).toBeVisible({ timeout: 25_000 });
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
  await page.getByRole("button", { name: "AGENTS.md", exact: true }).click();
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
  await settings.getByRole("radiogroup", { name: "Most steps for one message" }).getByRole("radio", { name: "30" }).click();
  await settings.getByRole("button", { name: "Save" }).click();
  await expect(settings.getByText("Saved", { exact: true })).toBeVisible();
  await page.keyboard.press("Escape");

  // The skill that was added to a question is only shown while this window watched
  const words = async () => (await chat.innerText()).replace(/^Skill:.*$/m, "").split(/\s+/).join(" ");
  const told = "The app told the model what went wrong.";
  const begins = "The model begins again with a report, without its wrong attempts.";
  const again = " It had a fresh start before that.";
  const nothingNew = "The last steps brought nothing new.";
  const sameError = "The same call failed three times with the same error.";
  for (const [question, reason, ...lines] of [
    ["read line after line", "Stopped after 30 steps."],
    ["read it again and again", `Stopped, because it was going in circles.${again}`, `${nothingNew} ${told}`, `${nothingNew} ${begins}`, `${nothingNew} ${told}`],
    ["read a file that is gone", `Stopped, because the same error kept coming back.${again}`, `${sameError} ${told}`, `${sameError} ${begins}`, `${sameError} ${told}`],
  ]) {
    await ask(page, question);
    const row = chat.locator(".cut-off-row");
    await expect(row).toHaveText(`${reason}Continue`);
    await expect(chat.locator(".verify-pill.circle")).toHaveText(lines);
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
  const second = page.getByRole("region", { name: "Project workspace_two" });
  await expect(second.locator("[aria-current=page]")).toHaveText("New session");
  await expect(page.locator(".project-row.here")).toHaveText("workspace_two");

  await page.getByRole("button", { name: "Settings" }).click();
  await settings.getByRole("tab", { name: "This project" }).click();
  await settings.getByLabel("Rules the model must follow").fill("Always run the tests.");
  await settings.getByRole("button", { name: "Save" }).click();
  await expect(settings.getByText("Saved", { exact: true })).toBeVisible();
  await page.keyboard.press("Escape");

  await ask(page, "hello from the second project");
  await expect(chat.getByRole("heading", { name: "Summary" })).toBeVisible();
  await expect(second.getByRole("button", { name: "From the second project", exact: true })).toBeVisible();
  await expect(second.locator("[aria-current=page]")).toHaveText("From the second project");

  // Until its own rules are there, the first project does not show those of the second one
  let answer = () => {};
  const held = new Promise<void>((done) => (answer = done));
  await page.route("**/workspace/prompts*", async (route) => {
    await held;
    await route.continue();
  });
  await page.getByRole("button", { name: "New session in workspace", exact: true }).click();
  await page.getByRole("button", { name: "Settings" }).click();
  await settings.getByRole("tab", { name: "This project" }).click();
  const rules = settings.getByLabel("Rules the model must follow");
  await expect(rules).toBeDisabled();
  await expect(rules).toHaveValue("");
  answer();
  await expect(rules).toBeEnabled();
  await expect(rules).toHaveValue("");
  await page.keyboard.press("Escape");

  await page.getByRole("button", { name: "Delete project workspace_two from this list" }).click();
  await page.getByRole("button", { name: "Confirm delete project workspace_two from this list" }).click();
  await expect(second).toHaveCount(0);

  await page.getByRole("button", { name: "Switch to dark theme" }).click();
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
});

test("the design can be changed, and the app keeps it", async ({ page }) => {
  await start(page, "Chat");
  const html = page.locator("html");
  await expect(html).toHaveAttribute("data-look", "rooms");
  await expect(html).toHaveAttribute("data-room", "chat");
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  const settings = page.getByRole("dialog", { name: "Settings" });
  await settings.getByRole("tab", { name: "Design" }).click();
  await settings.getByText("Panels on coloured light").click();
  await expect(settings.getByRole("radio", { name: "Glass" })).toBeChecked();
  await expect(html).toHaveAttribute("data-look", "glass");
  await page.reload();
  await expect(html).toHaveAttribute("data-look", "glass");
  await page.keyboard.press("Control+k");
  await page.getByRole("option", { name: "Change the design to Rooms" }).click();
  await expect(html).toHaveAttribute("data-look", "rooms");
  await page.keyboard.press("Control+b");
  await expect(page.getByRole("complementary", { name: "Sidebar" })).toBeHidden();
  await page.getByRole("tab", { name: "Research" }).click(); // the bar with the screens stays
  await expect(html).toHaveAttribute("data-room", "research");
});

test("the message box holds its buttons in every window size and design", async ({ page, request }) => {
  test.setTimeout(120_000); // 60 windows, which a busy computer does not draw in 45 seconds
  const { details, modelButton } = parts(page);
  const headers = { Authorization: "Bearer e2e-secret-token" };
  await request.put("http://127.0.0.1:18765/cloud/sarvam", { headers, data: { key: "sk_demo1234567890" } });
  // Terminal has the widest letters, and Block the thickest lines
  for (const look of ["rooms", "glass", "terminal", "block"]) {
    await page.goto("/");
    await page.evaluate((id) => localStorage.setItem("harnass_look", id), look);
    await page.reload();
    for (const mode of ["Code", "Research", "Chat"]) {
      await page.getByRole("tab", { name: mode }).click();
      await page.getByRole("button", { name: /^New (chat|research|session)$/ }).click();
      if (mode === "Code") await details.getByRole("tab", { name: "Changes" }).click();
      // The longest words beside the name of a model, and a model of a service with a long name
      await modelButton.click();
      if (look === "rooms") {
        await page.getByRole("menuitem", { name: /^Models from/ }).click();
        await page.getByRole("menuitemradio", { name: "Cloud services" }).click();
        await expect(modelButton).toHaveAccessibleName(/on the internet/);
        await modelButton.click();
        await page.getByRole("menuitemradio", { name: /^DeepSeek V4.1 Flash Interactive 1214/ }).click();
        await expect(modelButton).toContainText("High");
      } else await page.getByRole("menuitemradio", { name: /^Inkling 2 Mini/ }).click();
      for (const [width, height] of [[960, 640], [1100, 700], [1280, 720], [1366, 768], [1600, 900]]) {
        await page.setViewportSize({ width, height });
        const box = (await page.locator(".composer").boundingBox())!;
        const send = (await page.getByRole("button", { name: "Send", exact: true }).boundingBox())!;
        const at = `${look}, ${mode}, ${width} wide`;
        expect(send.x + send.width, at).toBeLessThanOrEqual(box.x + box.width - 4);
        const model = (await modelButton.boundingBox())!;
        const voice = (await page.getByRole("button", { name: "Voice mode" }).boundingBox())!;
        expect(model.x + model.width, `${at}: the model beside the microphone`).toBeLessThanOrEqual(voice.x + 1);
        expect(await modelButton.evaluate((el) => el.scrollWidth - el.clientWidth), `${at}: words over the edge`).toBeLessThanOrEqual(1);
        if (look === "rooms") {
          const cut = await modelButton.locator(".end").evaluate((el) => el.getBoundingClientRect().right - el.parentElement!.getBoundingClientRect().right);
          expect(cut, `${at}: 1214 can be read`).toBeLessThanOrEqual(0.5);
        }
        expect(send.y + send.height, at).toBeLessThanOrEqual(height);
        expect(await page.evaluate(() => document.documentElement.scrollWidth), at).toBeLessThanOrEqual(width);
      }
    }
  }
});

test("a service on the internet answers with its own key, for one chat", async ({ page, request }) => {
  const { box, chat, modelButton } = parts(page);
  const backend = "http://127.0.0.1:18765";
  const headers = { Authorization: "Bearer e2e-secret-token" };
  const wrong = await request.put(`${backend}/cloud/groq`, { headers, data: { key: "gsk_wrong12345" } });
  expect([wrong.status(), (await wrong.json()).detail]).toEqual([422, expect.stringContaining("Groq does not accept your key")]);
  expect((await request.put(`${backend}/cloud/sarvam`, { headers, data: { key: "sk_demo1234567890" } })).ok()).toBe(true);

  await start(page, "Chat");
  await modelButton.click();
  await page.getByRole("menuitem", { name: /^Models from/ }).click();
  await page.getByRole("menuitemradio", { name: "Cloud services" }).click();
  await expect(modelButton).toHaveAccessibleName(/at Sarvam, on the internet/);
  await modelButton.click();
  await page.getByRole("menuitemradio", { name: /^GLM 5.3 Flash/ }).click();
  await expect(modelButton).toContainText("GLM 5.3 Flash");
  await box.fill("hello there");
  await box.press("Enter");
  await expect(chat.getByText("Hello from glm5.3-flash.")).toBeVisible(); // the stand-in refuses every field it does not know

  // What it cost: in the chat, in the card, and with all numbers in the panel
  const cost = page.getByRole("button", { name: /^This chat has cost ₹0\.\d\d$/ });
  await expect(cost).toBeVisible();
  await expect(page.locator(".cost-words")).toHaveText(/^Today ₹\d+\.\d\d\s*This month ₹\d+\.\d\d$/);
  await cost.click();
  await expect(page.getByRole("region", { name: "What it costs" })).toContainText(/Read in this chat\s*\d+,000 tokens/);
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await expect(cost).toHaveCount(0);

  await page.getByRole("button", { name: "Settings", exact: true }).click();
  const settings = page.getByRole("dialog", { name: "Settings" });
  await settings.getByRole("tab", { name: "Model source" }).click();
  await expect(settings.getByRole("radio", { name: "Cloud services" })).toBeChecked();
  await expect(settings.getByText("4 models · sk_d...7890")).toBeVisible();
  await settings.getByLabel("Paste a key of any service").fill("gsk_abcdefgh1234");
  await expect(settings.getByText(/This looks like a key of Groq/)).toBeVisible();
  expect(await page.content()).not.toContain("sk_demo1234567890");
});

test("after a chat was compressed, the display shows what it is made of now", async ({ page }) => {
  const { box, chat } = parts(page);
  await start(page, "Chat");
  for (const n of [1, 2, 3, 4]) {
    await box.fill(`hello number ${n}, tell me more`);
    await box.press("Enter");
    await expect(chat.getByRole("heading", { name: "Summary" })).toHaveCount(n);
    await expect(page.getByRole("button", { name: "Send" })).toBeVisible();
  }
  const context = page.getByRole("button", { name: /of context$/ });
  const usage = page.getByRole("dialog", { name: "Context breakdown" });
  const numbers = async () => {
    await context.click();
    const [used] = (await usage.locator("p.muted, .muted").first().innerText()).match(/[\d,]+/)!;
    const rows = (await usage.getByRole("listitem").allInnerTexts()).filter((row) => !row.startsWith("Free"));
    const parts = rows.map((row) => Number(row.match(/([\d,]+) \(/)![1].replace(/,/g, "")));
    await context.click();
    return { used: Number(used.replace(/,/g, "")), parts: parts.reduce((a, b) => a + b, 0) };
  };
  const before = await numbers();
  expect(before.parts).toBe(before.used);
  await box.fill("/fast-compress");
  await box.press("Enter");
  await expect(chat.getByText(/^Chat compressed by the app: [\d,]+ to [\d,]+ tokens$/)).toBeVisible();
  const after = await numbers();
  expect(after.parts).toBe(after.used); // the parts of the long chat were still shown here
  // Each time one more message goes, until only the newest is left. The next one has to wait until the one before is done
  await box.fill("/fast-compress");
  await box.press("Enter");
  await expect(chat.getByText(/^Chat compressed by the app/)).toHaveCount(2);
  await box.fill("/fast-compress");
  await box.press("Enter");
  await expect(chat.getByText("Nothing to compress yet, this chat is still short")).toBeVisible();
});

test("the screen says which file a model is writing", async ({ page, request }) => {
  const { box, chat, modelButton } = parts(page);
  const headers = { Authorization: "Bearer e2e-secret-token" };
  await request.put("http://127.0.0.1:18765/cloud/sarvam", { headers, data: { key: "sk_demo1234567890" } });
  await start(page, "Chat"); // a session in Code would be the first thing that the other tests see
  await modelButton.click();
  await page.getByRole("menuitem", { name: /^Models from/ }).click();
  await page.getByRole("menuitemradio", { name: "Cloud services" }).click();
  await expect(modelButton).toHaveAccessibleName(/on the internet/);
  await box.fill("write a new file, please");
  await box.press("Enter");
  await expect(page.getByRole("status")).toContainText(/Writing todo\.py · \d+ lines/);
  await expect(chat.getByText(/^Hello from /)).toBeVisible();
  await expect(page.getByRole("button", { name: /^This chat has cost ₹0\.\d\d$/ })).toBeVisible();
});

test("the app looks at finished work and sends back what is missing", async ({ page }) => {
  const { box, chat } = parts(page);
  await start(page, "Code");
  await page.getByRole("button", { name: /^Permissions/ }).click();
  await page.getByRole("menuitemradio", { name: /^Accept edits/ }).click();
  await box.fill("Build a counter:\n- it starts at zero\n- a click adds one\n- it never goes below zero");
  await box.press("Enter");
  await expect(chat.getByText("Compared with your task: 3 of 3 rules are done")).toBeVisible();
  const names = chat.getByText("Checked the names: 1 mistake");
  await names.click();
  await expect(chat.getByText(/counter\.js line 2 uses `shwo`, which exists nowhere/)).toBeVisible();
  await expect(chat.getByText("Compared with your task: 2 of 3 rules are done, 1 missing")).toBeVisible();
  // It is still there after a reload
  await page.reload();
  await chat.getByText("Compared with your task: 2 of 3 rules are done, 1 missing").click();
  await expect(chat.getByText(/- it never goes below zero \(nothing goes back\)/)).toBeVisible();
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

const BACKEND = "http://127.0.0.1:18765";
const HEADERS = { Authorization: "Bearer e2e-secret-token" };

async function askBackend(request: APIRequestContext, path: string) {
  return (await request.get(`${BACKEND}${path}`, { headers: HEADERS })).json();
}

/** The value the engine was started with behind a flag, or nothing if it did not get the flag. */
function given(args: string[], flag: string) {
  const at = args.indexOf(flag);
  return at < 0 ? undefined : args[at + 1];
}

/** Open the side panel of a model with its gear, and from there the window to load it. */
async function openWindow(page: Page, name: string) {
  await page.getByRole("button", { name: `Load settings of ${name}`, exact: true }).click();
  const panel = page.getByRole("complementary", { name });
  await panel.getByRole("button", { name: "Load model", exact: true }).click();
  return page.getByRole("dialog", { name: `Load ${name}` });
}

/** Unload the model and wait until it is gone. A page that closes at once would take the request with it. */
async function unload(page: Page) {
  await page.getByRole("button", { name: "Unload the model" }).click();
  await expect(page.locator(".engine-card")).toContainText("Loads with your first message");
}

async function openModels(page: Page) {
  await page.goto("/");
  await page.getByRole("tab", { name: "Models" }).click();
}

// There is one engine for all tests, so those that load a model run one after the other
test.describe("loading models", () => {
  test.describe.configure({ mode: "default" });

  test("a model can be set up, loaded, used in a chat and unloaded", async ({ page }) => {
    const { box, chat, modelButton, details } = parts(page);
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

    await unload(page);
    // The limit is right before the model is loaded again, and the way to change it is beside it
    await page.getByRole("button", { name: "Details", exact: true }).click();
    await expect(details.getByText(/ of 6,144 tokens$/)).toBeVisible();
    await details.getByRole("button", { name: "Change what the model can hold" }).click();
    const again = page.getByRole("dialog", { name: "Load Tiny Talker 3B" });
    await expect(again.getByRole("textbox", { name: "Context Length" })).toHaveValue("8192");
    await again.getByRole("button", { name: "Cancel" }).click();
    await details.getByRole("button", { name: "Close details" }).click();

    await box.fill("and once more");
    await box.press("Enter"); // loads again by itself
    await expect(chat.getByText(/^Hello from demo\/tiny-talker-3b/)).toHaveCount(2);
  });

  test("a model is loaded from the chat with settings for this time only", async ({ page, request }) => {
    const { box, modelButton } = parts(page);
    const card = page.locator(".engine-card");
    const settings = () => askBackend(request, "/library/settings?model_id=demo/big-builder-35b-a3b");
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
    // The file is bigger than most memories. The line that says so moves the rows down, so it has to be there first
    await expect(dialog.getByTestId("memory-total")).not.toHaveText("…");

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
    await unload(page);
  });

  test("the context length of the window reaches the engine, and is saved only with the tick", async ({ page, request }) => {
    const card = page.locator(".engine-card");
    const row = page.getByRole("row", { name: /Night Owl 7B/ });
    const dot = row.getByRole("img", { name: "Has its own settings" });
    const saved = async () =>
      (await askBackend(request, "/library/settings?model_id=demo/night-owl-7b")).settings.load.context_length;
    await openModels(page);
    await page.getByRole("button", { name: "Load settings of Night Owl 7B" }).click();
    const panel = page.getByRole("complementary", { name: "Night Owl 7B" });
    await expect(panel.getByRole("tab", { name: "Load" })).toHaveAttribute("aria-selected", "true");

    // How long it takes from the click until the window can be seen
    await page.evaluate(() => {
      const times = window as unknown as { clicked: number; shown: number };
      window.addEventListener("click", () => (times.clicked = performance.now()), { capture: true, once: true });
      const watch = new MutationObserver(() => {
        if (!document.querySelector("dialog[open]")) return;
        watch.disconnect();
        requestAnimationFrame(() => setTimeout(() => (times.shown = performance.now())));
      });
      watch.observe(document.body, { childList: true, subtree: true, attributes: true });
    });
    await panel.getByRole("button", { name: "Load model", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Load Night Owl 7B" });
    await expect(dialog).toBeVisible();
    const waited = await page
      .waitForFunction(() => {
        const times = window as unknown as { clicked: number; shown?: number };
        return times.shown ? times.shown - times.clicked : 0;
      })
      .then((time) => time.jsonValue());
    console.log(`window visible after ${Math.round(waited as number)} ms`);

    const context = dialog.getByRole("textbox", { name: "Context Length" });
    const slider = dialog.getByRole("slider", { name: "Context Length slider" });
    const tick = dialog.getByRole("checkbox", { name: /Remember settings/ });
    await expect(context).toHaveValue("16384");
    await slider.press("End");
    await expect(context).toHaveValue("32768");
    await slider.press("ArrowLeft");
    await expect(context).not.toHaveValue("32768");
    const box = (await slider.boundingBox())!;
    await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
    await expect.poll(async () => Number(await context.inputValue())).toBeLessThan(16384);
    const chosen = await context.inputValue();
    await tick.uncheck();
    await dialog.getByRole("button", { name: "Load Model" }).click();
    await expect(card).toContainText("Loaded ·");
    expect(given(await askBackend(request, "/e2e/arguments"), "--ctx-size")).toBe(chosen);
    expect(await saved()).toBeNull();
    await expect(dot).toHaveCount(0);

    // The same with the tick
    await panel.getByRole("button", { name: "Unload", exact: true }).click();
    await panel.getByRole("button", { name: "Load model", exact: true }).click();
    await context.fill("12288");
    await tick.check();
    await dialog.getByRole("button", { name: "Load Model" }).click();
    await expect(card).toContainText("Loaded · 12k context");
    expect(given(await askBackend(request, "/e2e/arguments"), "--ctx-size")).toBe("12288");
    expect(await saved()).toBe(12288);
    await expect(dot).toBeVisible();
    await unload(page);
  });

  test("the menus of the window are its own, and experts have rows of their own", async ({ page }) => {
    await openModels(page);
    const dialog = await openWindow(page, "Night Owl 7B");
    await dialog.getByRole("switch", { name: "Show advanced settings" }).click();
    await expect(dialog.getByRole("combobox", { name: "Flash Attention" })).toBeVisible();
    const experts = dialog.locator('[data-setting^="expert"], [data-setting="cpu_expert_layers"]');
    await expect(experts).toHaveCount(0);

    const menu = dialog.getByRole("combobox", { name: "Model Load Mode" });
    const list = page.getByRole("listbox");
    // Low down in the window there is no room below it
    await menu.evaluate((el) => el.scrollIntoView({ block: "end" }));
    await menu.click();
    await expect(list).toBeVisible();
    const button = (await menu.boundingBox())!;
    const open = (await list.boundingBox())!;
    expect(open.y + open.height).toBeLessThanOrEqual(button.y);
    expect(open.y).toBeGreaterThanOrEqual(0);
    // Nothing lies over an entry and no part that scrolls cuts it off
    const hidden = await list.getByRole("option").evaluateAll((options) =>
      options
        .filter((option) => {
          const at = option.getBoundingClientRect();
          return [at.top + 2, at.bottom - 2].some(
            (y) => !option.contains(document.elementFromPoint(at.left + at.width / 2, y)),
          );
        })
        .map((option) => option.textContent),
    );
    expect(hidden).toEqual([]);
    await page.keyboard.press("Escape");
    await expect(list).toHaveCount(0);
    await expect(dialog).toBeVisible();

    // With the keyboard: open, one down, take it. Then by the first letter
    await expect(menu).toHaveText("Auto");
    await menu.press("Enter");
    await menu.press("ArrowDown");
    await menu.press("Enter");
    await expect(menu).toHaveText("Read into memory");
    await menu.press("ArrowDown");
    await menu.press("d");
    await menu.press("Enter");
    await expect(menu).toHaveText("Direct I/O");
    // With the mouse
    await menu.click();
    await page.getByRole("option", { name: "Memory-map (mmap)", exact: true }).click();
    await expect(list).toHaveCount(0);
    await expect(menu).toHaveText("Memory-map (mmap)");
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);

    const other = await openWindow(page, "Big Builder 35B");
    await expect(other.getByRole("slider", { name: "Number of Experts slider" })).toBeVisible();
    await expect(other.getByRole("slider", { name: "Number of layers for which to force MoE weights onto CPU slider" })).toBeVisible();
    await expect(other.getByRole("textbox", { name: "MoE Expert Cache (MiB)" })).toBeVisible();
  });

  test("a model bigger than the memory loads from the disk with a calm word about it", async ({ page, request }) => {
    await openModels(page);
    const dialog = await openWindow(page, "Huge Thinker 200B");
    await expect(dialog.getByRole("button", { name: "Load anyway" })).toBeVisible();
    await dialog.getByRole("switch", { name: "Show advanced settings" }).click();
    await dialog.getByRole("combobox", { name: "Model Load Mode" }).click();
    await page.getByRole("option", { name: "Memory-map (mmap)", exact: true }).click();
    await expect(dialog.getByRole("status")).toContainText("read from the disk");
    await expect(dialog.getByRole("status")).not.toHaveClass(/error/);
    await dialog.getByRole("checkbox", { name: /Remember settings/ }).uncheck();
    await dialog.getByRole("button", { name: "Load Model" }).click();
    await expect(dialog).toHaveCount(0);
    await expect(page.locator(".engine-card")).toContainText("Loaded ·");
    expect(given(await askBackend(request, "/e2e/arguments"), "--load-mode")).toBe("mmap");
    await unload(page);
  });

  test("arguments can be taken out, added, copied and read back, and the engine starts with them", async ({
    page,
    context,
    request,
  }) => {
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await openModels(page);
    const dialog = await openWindow(page, "Night Owl 7B");
    await dialog.getByRole("switch", { name: "Show advanced settings" }).click();
    await dialog.getByRole("switch", { name: "llama.cpp Arguments Override" }).click();
    await dialog.getByRole("checkbox", { name: "Use --cache-ram" }).uncheck();
    await dialog.getByRole("button", { name: "Add argument" }).click();
    await dialog.getByRole("textbox", { name: "Argument" }).fill("--threads");
    await dialog.getByRole("textbox", { name: "Value" }).fill("3");
    await dialog.getByRole("textbox", { name: "Value" }).press("Enter");
    await dialog.getByRole("button", { name: "Export overrides to clipboard" }).click();
    await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe("--threads 3");
    await page.evaluate(() => navigator.clipboard.writeText("llama-server --seed 7"));
    await dialog.getByRole("button", { name: "Import overrides from clipboard" }).click();
    await expect(dialog.getByRole("textbox", { name: "Command line" })).toHaveValue("llama-server --seed 7");
    await dialog.getByRole("button", { name: "Use these" }).click();
    await expect(dialog.getByRole("checkbox", { name: "Use --seed" })).toBeChecked();
    await dialog.getByRole("checkbox", { name: /Remember settings/ }).uncheck();
    await dialog.getByRole("button", { name: "Load Model" }).click();
    await expect(page.locator(".engine-card")).toContainText("Loaded ·");
    const args: string[] = await askBackend(request, "/e2e/arguments");
    expect(args).not.toContain("--cache-ram");
    expect(given(args, "--threads")).toBe("3");
    expect(given(args, "--seed")).toBe("7");
    await unload(page);
  });

  test("in a small window only the rows scroll, edges line up, and leaving throws changes away", async ({ page }) => {
    await page.setViewportSize({ width: 900, height: 600 });
    // The memory estimate arrives late, so that it can be seen whether anything jumps then
    let answer = () => {};
    const held = new Promise<void>((done) => (answer = done));
    await page.route("**/library/estimate", async (route) => {
      await held;
      await route.continue();
    });
    await openModels(page);
    const dialog = await openWindow(page, "Night Owl 7B");
    const context = dialog.getByRole("textbox", { name: "Context Length" });
    await expect(context).toBeVisible();
    const places = () =>
      dialog.locator(".lw-head, .lw-memory, .lw-foot, .lw-row").evaluateAll((parts) =>
        parts.map((part) => Math.round(part.getBoundingClientRect().top)),
      );
    const before = await places();
    await expect(dialog.getByTestId("memory-total")).toHaveText("…");
    answer();
    await expect(dialog.getByTestId("memory-total")).not.toHaveText("…");
    const after = await places();
    console.log(`largest jump when the estimate arrives: ${Math.max(...after.map((y, i) => Math.abs(y - before[i])))} px`);
    expect(after).toEqual(before);

    await dialog.getByRole("switch", { name: "Show advanced settings" }).click();
    await dialog.getByRole("switch", { name: "llama.cpp Arguments Override" }).click();
    const fixed = dialog.locator(".lw-head, .lw-memory, .lw-foot");
    const still = () => fixed.evaluateAll((parts) => parts.map((part) => part.getBoundingClientRect().top));
    const top = await still();
    await dialog.getByRole("button", { name: "Add argument" }).scrollIntoViewIfNeeded();
    expect(await dialog.locator(".lw-scroll").evaluate((el) => el.scrollTop)).toBeGreaterThan(0);
    expect(await still()).toEqual(top);
    for (const part of await fixed.all()) await expect(part).toBeInViewport({ ratio: 1 });
    const outside = () =>
      dialog.evaluate((el) => {
        const frame = el.getBoundingClientRect();
        return [...el.querySelectorAll(".dialog-window *")]
          .filter((part) => {
            const at = part.getBoundingClientRect();
            return at.width > 0 && (at.left < frame.left - 1 || at.right > frame.right + 1);
          })
          .map((part) => part.className);
      });
    expect(await outside()).toEqual([]);
    expect(await dialog.locator(".lw-scroll").evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0);

    // In the normal size everything at the right ends on one line
    await page.setViewportSize({ width: 1280, height: 720 });
    await dialog.getByRole("switch", { name: "llama.cpp Arguments Override" }).click();
    await dialog.getByRole("checkbox", { name: "Set Auto Unload If Idle (TTL)" }).check();
    await dialog.getByRole("checkbox", { name: "Set K Cache Quantization Type" }).check();
    const edges = await dialog
      .locator(".load-rows .lw-line > :last-child:not(.lw-name, .lw-label, .grow), .load-rows .lw-field.wide, .lw-file, .lw-slider")
      .evaluateAll((parts) =>
        parts.map((part) => ({
          row: part.closest("[data-setting]")!.getAttribute("data-setting"),
          right: part.getBoundingClientRect().right,
        })),
      );
    expect(edges.length).toBeGreaterThan(20);
    const line = edges[0].right;
    expect(edges.filter((edge) => Math.abs(edge.right - line) > 1)).toEqual([]);

    // Cancel, Escape and the arrow all leave things as they were
    const leave = [
      () => dialog.getByRole("button", { name: "Cancel" }).click(),
      () => page.keyboard.press("Escape"),
      () => dialog.getByRole("button", { name: "Back", exact: true }).click(),
    ];
    const panel = page.getByRole("complementary", { name: "Night Owl 7B" });
    const start = await context.inputValue();
    for (const way of leave) {
      await context.fill("4096");
      await way();
      await expect(dialog).toHaveCount(0);
      await panel.getByRole("button", { name: "Load model", exact: true }).click();
      await expect(context).toHaveValue(start);
    }
  });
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
  await expect(page.locator(".session-row.active")).toContainText("Csharp please");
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
  await expect(page.getByRole("heading", { name: /^Good (morning|afternoon|evening), Sam$/ })).toBeVisible();
  await page.getByRole("button", { name: "Sam Rivera" }).press("Enter");
  // Other tests share this server, so the name goes again
  await settings.getByLabel("Full name").fill("");
  await settings.getByLabel("Full name").press("Enter");
  await expect(settings.getByText("An empty profile adds no tokens.")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("heading", { name: /^Good (morning|afternoon|evening)$/ })).toBeVisible();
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
  await details.getByRole("tab", { name: "Tasks" }).click();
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
    "Task 3 of 4: Tick off a note Try 3 of 3", // it starts over, with the files as before the task
    "Task 4 of 4: Write a short help text",
  ]);
  await details.getByRole("tab", { name: "Tasks" }).click();
  await press("Remove the list");
  await press("Remove");
  await expect(details.getByText(/^For a big piece of work/)).toBeVisible();
});

test("an answer can be shown as a picture and stepped through, and formulas are drawn", async ({ page }) => {
  const { box, chat } = parts(page);
  await start(page, "Chat");
  await ask(page, "What is a search tree?");
  await page.getByRole("button", { name: "Show it" }).click();

  const picture = chat.getByRole("img", { name: /^Binary search tree/ });
  await expect(picture).toBeVisible();
  await expect(chat.getByText("Show it as a picture")).toBeVisible();
  await chat.getByRole("button", { name: "Next" }).press("Enter");
  await expect(chat.getByText("45 is smaller than 50, so go left.")).toBeVisible();
  await chat.getByRole("button", { name: "Play" }).press("Enter");
  await expect(chat.getByText("There is room on the right of 40, so 45 goes there.")).toBeVisible();
  await expect(picture).toHaveAccessibleName("Binary search tree of 50, 30, 70, 20, 40, 45");

  await box.fill("formula test");
  await box.press("Enter");
  await expect(chat.locator(".katex")).toHaveCount(2);
  await expect(chat.getByText("It costs $5 and $10.")).toBeVisible();
});

test("a picture that is only the copied example is left out, and can be drawn again", async ({ page }) => {
  const { chat } = parts(page);
  await start(page, "Chat");
  await ask(page, "draw breadth first search from A on these edges: A-B, A-C, B-D");
  await expect(chat.getByText(/^The model copied an example/)).toBeVisible();
  await expect(chat.locator(".picture")).toHaveCount(0);
  await chat.getByRole("button", { name: "Draw it again" }).click();
  await expect(chat.getByRole("img", { name: /^Graph/ })).toBeVisible();
  await expect(chat.getByText(/^The model copied an example/)).toHaveCount(0);
});

test("a web page opens beside the chat and works", async ({ page }) => {
  const { chat } = parts(page);
  await start(page, "Chat");
  await ask(page, "make a small web page that works out a tip");
  await page.getByRole("button", { name: "Preview html artifact" }).click();
  const preview = page.getByRole("complementary", { name: "Artifact preview" });
  const inside = preview.locator("iframe").contentFrame();
  await inside.getByRole("button", { name: "Work it out" }).click();
  await expect(inside.getByText("55.00")).toBeVisible();

  for (const [width, height] of [[1360, 850], [1100, 700], [1920, 1040]]) {
    await page.setViewportSize({ width, height });
    const [left, right] = [(await chat.boundingBox())!, (await preview.boundingBox())!];
    expect(right.y).toBe(0);
    expect(right.height).toBe(height);
    expect(right.x).toBeGreaterThanOrEqual(left.x + left.width);
    expect(left.width).toBeGreaterThan(350);
  }
  await page.setViewportSize({ width: 800, height: 700 }); // too narrow for both, so it lies over the chat
  expect((await preview.boundingBox())!.x).toBe(280);
  await preview.getByRole("button", { name: "Close preview" }).click();
  await expect(preview).toBeHidden();
});

test("a table becomes a chart in the chat", async ({ page }) => {
  const { box, chat } = parts(page);
  await start(page, "Chat");
  await page.getByLabel("Add files").setInputFiles([
    { name: "sales.csv", mimeType: "text/csv", buffer: Buffer.from("month,sales\nJan,120\nFeb,185\nMar,150\n") },
  ]);
  await box.fill("make a chart of this table");
  await box.press("Enter");
  const chart = chat.getByRole("img", { name: "sales.svg" });
  const question = page.getByRole("dialog", { name: "Permission Required" });
  // Where the system cannot lock the code in, the app asks first
  await expect(chart.or(question)).toBeVisible();
  if (await question.isVisible()) await question.getByRole("button", { name: "Approve once" }).click();
  await expect(chart).toBeVisible();
  await expect(chat.getByText("February was the best month, with 185.")).toBeVisible();
  await chat.getByRole("button", { name: "Worked with the data in Python" }).click();
  await chat.getByRole("button", { name: "Work with the data in Python: Sales by month" }).click();
  await expect(chat.getByText("Total 455")).toBeVisible();
  await page.reload();
  await expect(chart).toBeVisible();
});

test("a file dropped on the message box is added once, and a WebP picture arrives as a PNG", async ({ page }) => {
  const { box, chat } = parts(page);
  await start(page, "Chat");
  const dropped = await page.evaluateHandle(async () => {
    const canvas = document.createElement("canvas");
    [canvas.width, canvas.height] = [40, 30];
    canvas.getContext("2d")!.fillRect(0, 0, 40, 30);
    const picture = await new Promise<Blob>((done) => canvas.toBlob((blob) => done(blob!), "image/webp"));
    const data = new DataTransfer();
    data.items.add(new File([picture], "holiday.webp", { type: "image/webp" }));
    return data;
  });
  for (const step of ["dragenter", "dragover", "drop"]) await box.dispatchEvent(step, { dataTransfer: dropped });
  const waiting = page.locator(".composer").getByRole("img");
  await expect(waiting).toHaveCount(1);
  await expect(waiting).toHaveAccessibleName("holiday.png");
  await expect(page.getByText("Drop files to attach")).toBeHidden();
  await box.fill("what is in the picture");
  await box.press("Enter");
  await expect(chat.getByText("I can see 1 picture.")).toBeVisible();
  await expect(chat.getByRole("img", { name: "holiday.png" })).toBeVisible();
});
