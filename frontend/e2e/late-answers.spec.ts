import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, join } from "node:path";
import { type APIRequestContext, type Page, expect, test } from "@playwright/test";

/** What was asked for in one chat arrives when another one is open. Nothing may land in the wrong place, or get lost. */

const BACKEND = "http://127.0.0.1:18765";
const HEADERS = { Authorization: "Bearer e2e-secret-token" };

const box = (page: Page) => page.getByRole("textbox", { name: "Message", exact: true });
const chat = (page: Page) => page.locator(".chat-scroll");
const row = (page: Page, title: string) => page.locator(".session-open", { hasText: title }).first();

/** Let the requests to an address wait until the test lets them go. */
async function hold(page: Page, what: RegExp) {
  let release = () => {};
  const free = new Promise<void>((go) => (release = go));
  let came = () => {};
  const asked = new Promise<void>((go) => (came = go));
  await page.route(what, async (route) => {
    if (route.request().method() !== "OPTIONS") {
      came();
      await free;
    }
    await route.continue().catch(() => {}); // the page gave it up meanwhile
  });
  return { asked, release };
}

/** A chat with one question and its answer. */
async function made(request: APIRequestContext, question: string): Promise<string> {
  const data = { title: question, active_model_id: "gemma-4-26b", chat_only: true };
  const { id } = await (await request.post(`${BACKEND}/sessions`, { headers: HEADERS, data })).json();
  await request.post(`${BACKEND}/sessions/${id}/chat`, { headers: HEADERS, data: { message: question } });
  return id;
}

const said = async (request: APIRequestContext, id: string): Promise<string[]> => {
  const { messages } = await (await request.get(`${BACKEND}/sessions/${id}/transcript`, { headers: HEADERS })).json();
  return messages.map((m: { message: { role: string; content: string } }) => (m.message.role === "user" ? m.message.content : "answer"));
};

/** Both chats, with the first one open. */
async function two(page: Page, request: APIRequestContext, word: string) {
  const names = [`${word} first`, `${word} second`];
  const ids = [await made(request, names[0]), await made(request, names[1])];
  await page.goto("/");
  await page.getByRole("tab", { name: "Chat" }).click();
  await row(page, names[0]).click();
  await expect(chat(page).getByText(names[0], { exact: true })).toBeVisible();
  return { ids, names };
}

test("a question that is sent again stays in its chat", async ({ page, request }) => {
  const { ids, names } = await two(page, request, "alpha");
  const rewind = await hold(page, /\/rewind$/);
  await chat(page).getByRole("button", { name: "Edit message" }).click();
  await chat(page).getByRole("textbox", { name: "Edit message" }).fill("alpha edited");
  await chat(page).getByRole("button", { name: "Send" }).click();
  await rewind.asked;
  await row(page, names[1]).click();
  await expect(chat(page).getByText(names[1], { exact: true })).toBeVisible();
  rewind.release();
  await expect.poll(() => said(request, ids[0])).toEqual(["alpha edited", "answer"]);
  expect(await said(request, ids[1])).toEqual([names[1], "answer"]);
  await expect(chat(page).getByText("alpha edited")).toHaveCount(0);
  await row(page, names[0]).click();
  await expect(chat(page).getByText("alpha edited", { exact: true })).toBeVisible();
});

test("an edited question that cannot be replaced goes into the message box", async ({ page, request }) => {
  const { ids, names } = await two(page, request, "golf");
  await page.route(/\/rewind$/, (route) =>
    route.request().method() === "OPTIONS"
      ? route.continue()
      : route.fulfill({ status: 500, headers: { "access-control-allow-origin": "*" }, json: { detail: "The disk is full." } }),
  );
  await chat(page).getByRole("button", { name: "Edit message" }).click();
  await chat(page).getByRole("textbox", { name: "Edit message" }).fill("golf, in more words");
  await chat(page).getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("The disk is full.")).toBeVisible();
  await expect(box(page)).toHaveValue("golf, in more words");
  expect(await said(request, ids[0])).toEqual([names[0], "answer"]);
  await expect(chat(page).getByText(names[0], { exact: true })).toBeVisible();
});

test("a message that is sent while its chat still loads stays there", async ({ page, request }) => {
  const { ids, names } = await two(page, request, "bravo");
  const history = await hold(page, /\/transcript$/);
  await row(page, names[1]).click();
  await history.asked;
  await box(page).fill("meant for the second");
  await box(page).press("Enter");
  await row(page, names[0]).click();
  history.release();
  await expect.poll(() => said(request, ids[1])).toEqual([names[1], "answer", "meant for the second", "answer"]);
  expect(await said(request, ids[0])).toEqual([names[0], "answer"]);
  await expect(chat(page).getByText("meant for the second")).toHaveCount(0);
  await row(page, names[1]).click();
  await expect(chat(page).getByText("meant for the second", { exact: true })).toBeVisible();
  await expect(chat(page).getByText(names[1], { exact: true })).toBeVisible();
});

test("a message that could not be sent comes back into the message box, with its file", async ({ page, request }) => {
  const { ids, names } = await two(page, request, "charlie");
  const refuse = (route: Parameters<Parameters<Page["route"]>[1]>[0]) =>
    route.request().method() === "OPTIONS"
      ? route.continue()
      : route.fulfill({ status: 500, headers: { "access-control-allow-origin": "*" }, json: { detail: "The disk is full." } });
  await page.route(/\/attachments/, refuse);
  await page.getByLabel("Add files").setInputFiles({ name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("Tea at four.") });
  await box(page).fill("a long careful question");
  await box(page).press("Enter");
  await expect(chat(page).getByText("The disk is full.")).toBeVisible();
  await expect(box(page)).toHaveValue("a long careful question");
  await expect(page.locator(".composer").getByText("notes.txt")).toBeVisible();

  // It is still there in another chat and after a look at another page, and nothing was saved
  await row(page, names[1]).click();
  await page.getByRole("button", { name: "Skills", exact: true }).click();
  await row(page, names[0]).click();
  await expect(box(page)).toHaveValue("a long careful question");
  expect(await said(request, ids[0])).toEqual([names[0], "answer"]);

  await page.unroute(/\/attachments/, refuse);
  await expect(chat(page).getByText(names[0], { exact: true })).toBeVisible();
  await box(page).press("Enter");
  await expect.poll(() => said(request, ids[0])).toHaveLength(4);
  await expect(chat(page).getByText("a long careful question")).toHaveCount(1);
  await expect(box(page)).toHaveValue("");
});

test("a failed message goes away from the chat when it is sent again", async ({ page, request }) => {
  await two(page, request, "delta");
  await page.route(/\/chat$/, (route) => (route.request().method() === "POST" ? route.abort() : route.continue()));
  await box(page).fill("are you there");
  await box(page).press("Enter");
  await expect(box(page)).toHaveValue("are you there");
  await expect(chat(page).getByText("are you there", { exact: true })).toHaveCount(1);
  await page.unroute(/\/chat$/);
  await box(page).press("Enter");
  await expect(chat(page).getByRole("button", { name: "Try again" })).toHaveCount(1);
  await expect(chat(page).getByText("are you there", { exact: true })).toHaveCount(1);
});

test("Stop ends the wait while a chat gets shorter", async ({ page, request }) => {
  await two(page, request, "echo");
  await hold(page, /\/compress$/);
  await box(page).fill("/compress");
  await box(page).press("Enter");
  await expect(page.getByText("Summarizing conversation")).toBeVisible();
  await page.getByRole("button", { name: /^Stop/ }).first().click();
  await expect(page.getByRole("button", { name: /^Stop/ })).toHaveCount(0);
  await expect(chat(page).getByText("Stopped", { exact: true })).toBeVisible();
});

test("what was put away in one chat is not shown in another", async ({ page, request }) => {
  const { ids, names } = await two(page, request, "foxtrot");
  await request.post(`${BACKEND}/sessions/${ids[0]}/archive`, { headers: HEADERS, data: { all_turns: true } });
  await page.getByRole("button", { name: "Details", exact: true }).click();
  const details = page.getByRole("complementary", { name: "Details" });
  await details.getByRole("tab", { name: "Archive" }).click();
  const part = details.getByRole("button", { name: /foxtrot first/ });
  const reading = await hold(page, /\/archives\/read/);
  await part.click();
  await reading.asked;
  await row(page, names[1]).click();
  await expect(details.getByText("Nothing archived yet.")).toBeVisible();
  const read = page.waitForResponse(/\/archives\/read/);
  reading.release();
  await read;
  await expect(details.getByText("Nothing archived yet.")).toBeVisible();

  // The list that is read again after /archive belongs to its chat too
  const list = await hold(page, new RegExp(`${ids[1]}/archives$`));
  await box(page).fill("/archive all");
  await box(page).press("Enter");
  await list.asked;
  await row(page, names[0]).click();
  await expect(part).toBeVisible();
  const answered = page.waitForResponse(new RegExp(`${ids[1]}/archives$`));
  list.release();
  await answered;
  await expect(details.getByRole("button", { name: /foxtrot second/ })).toHaveCount(0);
  await expect(part).toBeVisible();
});

test("what is typed while a tab is saved and closed stays", async ({ page, request }) => {
  const root = mkdtempSync(join(tmpdir(), "harnass-late-"));
  writeFileSync(join(root, "app.py"), "a = 1\n");
  await request.post(`${BACKEND}/sessions`, { headers: HEADERS, data: { workspace_root: root, title: "late", active_model_id: "gemma-4-26b" } });
  await page.goto("/");
  await page.getByRole("tab", { name: "Editor" }).click();
  await page.getByRole("combobox", { name: "Project" }).click();
  await page.getByRole("option", { name: basename(root) }).click();
  await page.getByRole("navigation", { name: "Files" }).getByRole("button", { name: "app.py", exact: true }).click();
  const field = page.getByRole("textbox", { name: "Text of app.py" });
  await field.press("Control+End");
  await field.pressSequentially("b = 2\n");
  const save = await hold(page, /files\/save/);
  await page.getByRole("button", { name: "Close app.py" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Save", exact: true }).click();
  await save.asked;
  await field.press("Control+End");
  await field.pressSequentially("c = 3\n");
  save.release();
  await expect.poll(() => readFileSync(join(root, "app.py"), "utf8")).toBe("a = 1\nb = 2\n");
  await expect(field).toHaveValue("a = 1\nb = 2\nc = 3\n");
  await expect(page.getByRole("tab", { name: "app.py Not saved" })).toBeVisible();
});

test("a model for a new chat leaves the chat alone that was open", async ({ page, request }) => {
  const { ids } = await two(page, request, "hotel");
  const source = async () => {
    const sessions = await (await request.get(`${BACKEND}/sessions`, { headers: HEADERS })).json();
    const { provider, active_model_id } = sessions.find((s: { id: string }) => s.id === ids[0]);
    return `${provider} ${active_model_id}`;
  };
  const before = await source();
  await page.getByRole("tab", { name: "Models" }).click();
  await page.getByRole("button", { name: "Tiny Talker 3B", exact: true }).click();
  await page.getByRole("button", { name: "Use in new chat" }).click();
  await expect(page.getByRole("button", { name: /^Model:/ })).toHaveAccessibleName(/Tiny Talker 3B/);
  await expect(chat(page).getByText("hotel first")).toHaveCount(0);
  expect(await source()).toBe(before);
  expect(before).toMatch(/^lmstudio /);
});

test("a list of models that comes right after a click does not undo it", async ({ page, request }) => {
  await two(page, request, "india");
  await page.getByRole("tab", { name: "Models" }).click();
  await page.getByRole("button", { name: "Tiny Talker 3B", exact: true }).click();
  // Two lists come at once: the one for the click, and the one that the app reads now and then. It is a moment later,
  // but before the page is drawn again
  await page.evaluate(() => {
    const ask = window.fetch.bind(window);
    const waiting: (() => void)[] = [];
    window.fetch = async (...args) => {
      const answer = await ask(...args);
      if (!String(args[0]).includes("/models?provider=llamacpp") || waiting.length > 1) return answer;
      const data = await answer.json();
      const second = waiting.length === 1;
      await new Promise<void>((go) => {
        waiting.push(go);
        if (second) for (const free of waiting) free();
      });
      for (let i = 0; second && i < 60; i++) await Promise.resolve();
      return { ok: true, status: 200, json: () => Promise.resolve(data) } as Response;
    };
  });
  await page.getByRole("button", { name: "Use in new chat" }).click();
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(page.getByRole("button", { name: /^Model:/ })).toHaveAccessibleName(/Tiny Talker 3B/, { timeout: 6_000 });
});

test("a new chat stands in the list once, also when the list comes before it", async ({ page, request }) => {
  const twice: string[] = []; // only for a moment, until the next list comes, but React says so
  page.on("console", (m) => m.text().includes("two children with the same key") && twice.push(m.text()));
  const { names } = await two(page, request, "juliett");
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  let release = () => {};
  const free = new Promise<void>((go) => (release = go));
  let made = () => {};
  const isThere = new Promise<void>((go) => (made = go));
  await page.route(/\/sessions$/, async (route) => {
    if (route.request().method() !== "POST") return route.continue();
    const response = await route.fetch(); // the server has it now, and the app does not know it yet
    made();
    await free;
    await route.fulfill({ response });
  });
  await box(page).fill("juliett third");
  await box(page).press("Enter");
  await isThere;
  const list = page.waitForResponse((r) => /\/sessions$/.test(r.url()) && r.request().method() === "GET");
  await row(page, names[1]).hover();
  await page.getByRole("button", { name: `Delete ${names[1]}` }).click();
  await page.getByRole("button", { name: `Confirm delete ${names[1]}` }).click();
  await list;
  await expect(row(page, names[1])).toHaveCount(0);
  release();
  await expect(row(page, "juliett third")).toBeVisible();
  await expect(chat(page).getByRole("heading", { name: "Summary" }).or(chat(page).getByRole("table")).first()).toBeVisible();
  await expect(page.locator(".session-open", { hasText: "juliett third" })).toHaveCount(1);
  expect(twice).toEqual([]);
});
