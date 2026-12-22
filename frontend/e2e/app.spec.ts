import { expect, test } from "@playwright/test";

test.describe("harnassLLM Desktop App E2E Gate", () => {
  test("streaming chat, Esc abort, interactive diff approval, snapshot restore, drawers, modals, and zero errors", async ({
    page,
  }) => {
    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];

    page.on("console", (msg) => {
      if (msg.type() === "error") {
        consoleErrors.push(msg.text());
      }
    });
    page.on("pageerror", (err) => {
      pageErrors.push(err.message);
    });

    // 0. If app opens before LM Studio loads a model, topbar indicator auto-updates once loaded
    let returnEmptyModels = true;
    await page.route("**/models*", async (route) => {
      if (returnEmptyModels) {
        await route.fulfill({ status: 200, contentType: "application/json", body: "[]" });
        return;
      }
      await route.continue();
    });

    await page.goto("/");

    // 1. Topbar shows unloaded state initially, then auto-updates to Loaded when LM Studio serves models
    const composer = page.getByPlaceholder(/Message local model/i);
    await expect(composer).toBeVisible();
    await expect(page.locator(".topbar").getByText(/No Model · Load/i)).toBeVisible();

    returnEmptyModels = false;
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));
    await expect(page.locator(".topbar").getByText(/gemma-4-26b-a4b-qat · Loaded/i)).toBeVisible();
    await expect(page.locator(".topbar").getByText(/Engine:\s*16k/i)).toBeVisible();
    await page.unroute("**/models*");
    await expect(
      page.getByRole("button", { name: "Select workspace workspace", exact: true }),
    ).toBeVisible();
    await page.getByRole("button", { name: /Thinking: OFF/i }).click();
    await expect(page.getByRole("button", { name: /Thinking: ON/i })).toBeVisible();
    await page.getByRole("button", { name: /Preserve: OFF/i }).click();
    await expect(page.getByRole("button", { name: /Preserve: ON/i })).toBeVisible();
    await page.getByRole("button", { name: /Thinking: ON/i }).click();
    await page.getByRole("button", { name: /Preserve: ON/i }).click();
    await page.getByRole("button", { name: /Chat-Only: OFF/i }).click();
    await expect(page.locator(".topbar").getByText("Chat-Only")).toBeVisible();
    await page.getByRole("button", { name: /Chat-Only: ON/i }).click();
    await expect(page.locator(".topbar").getByText("Chat-Only")).not.toBeVisible();
    await page.getByRole("button", { name: /Web: OFF/i }).click();
    await expect(page.getByRole("button", { name: /Web: ON/i })).toBeVisible();
    await page.getByRole("button", { name: /Web: ON/i }).click();
    await page.getByRole("combobox", { name: /Terminal isolation mode/i }).selectOption("bypass");
    await expect(page.getByRole("combobox", { name: /Terminal isolation mode/i })).toHaveValue("bypass");
    await page.getByRole("combobox", { name: /Terminal isolation mode/i }).selectOption("advanced");

    await page.getByRole("button", { name: /Explore this repo architecture/i }).click();
    await expect(composer).toHaveValue("Explore this repo architecture");

    await composer.fill("@app");
    await expect(page.getByRole("button", { name: /@src\/app\.py/i })).toBeVisible();
    await page.getByRole("button", { name: /@src\/app\.py/i }).click();
    await expect(composer).toHaveValue(/@src\/app\.py/);

    // 2. Normal streaming chat with ThoughtAccordion + MarkdownCanvas + Telemetry update
    await composer.fill("hello workspace");
    await composer.press("Enter");
    await expect(page.getByText("Summary")).toBeVisible();
    await expect(page.getByText(/print\('harnassLLM'\)/)).toBeVisible();
    await expect(page.getByText(/Thought for/i)).toBeVisible();
    await expect(page.getByText(/\d+\s+think tok/i).first()).toBeVisible();

    // 3. Esc abort mid-stream shows live processing status then restores IDLE/ABORTED composer cleanly
    await composer.fill("slow stream test");
    await composer.press("Enter");
    await expect(page.getByRole("button", { name: /^Stop$/ })).toBeVisible();
    await expect(page.getByRole("status", { name: "Model processing status" })).toBeVisible();
    await expect(page.getByText(/chunk0/)).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByText(/Aborted by user/i)).toBeVisible();
    await expect(page.getByRole("status", { name: "Model processing status" })).not.toBeVisible();
    await expect(page.getByRole("button", { name: /^Send$/ })).toBeVisible();

    // 3b. Engine mid-stream error displays inline error card cleanly & restores Send state
    await composer.fill("vulkan device lost test");
    await composer.press("Enter");
    const errCard = page.getByRole("alert").last();
    await expect(errCard).toBeVisible();
    await expect(errCard).toContainText(/ErrorDeviceLost/i);
    await expect(errCard).toContainText(/GPU\/Vulkan reset inside local inference server/i);
    await expect(page.getByRole("button", { name: /^Send$/ })).toBeVisible();
    await page.getByRole("button", { name: "Dismiss" }).click();

    // 4. Interactive Permission Gate + Diff Preview + Allow Once + Snapshot Restore
    await composer.fill("edit app");
    await composer.press("Enter");
    const permDialog = page.getByRole("dialog", { name: "Permission Required" });
    await expect(permDialog).toBeVisible();
    await expect(permDialog.getByText("+VERSION = 2")).toBeVisible();
    await expect(permDialog.getByText("-VERSION = 1")).toBeVisible();
    await permDialog.getByRole("button", { name: "Allow Once" }).click();

    await expect(page.getByText(/Updated/i)).toBeVisible();
    const restoreBtn = page.getByRole("button", { name: /Restore Snapshot/i }).first();
    await expect(restoreBtn).toBeVisible();
    await restoreBtn.click();
    await expect(page.getByText(/Restored snapshot step_/i)).toBeVisible();

    // 5. Switch model via Settings Provider & Local MoE card -> emits KV warm handoff & slider up to max
    await page.locator(".topbar").getByText(/gemma-4-26b-a4b-qat · Loaded/i).click();
    const settingsFromModel = page.getByRole("dialog", { name: "Settings" });
    await expect(settingsFromModel).toBeVisible();
    await expect(settingsFromModel.getByText("● Loaded")).toBeVisible();
    await settingsFromModel.getByLabel("Active model selector").selectOption("unsloth/inkling-2-mini");
    await page.keyboard.press("Escape");
    await expect(
      page.getByText(/Model switched: .*unsloth\/inkling-2-mini/i),
    ).toBeVisible();
    await expect(page.getByRole("slider", { name: /Reasoning level slider/i })).toBeVisible();
    await page.getByRole("button", { name: "Set reasoning level max" }).click();
    await expect(page.locator(".topbar").getByText(/Effort: max/i)).toBeVisible();

    // 6. Topbar Checkpoint + 5-tab Inspector Drawer (Tokens, Worklog, Graph, Archives, Terminal)
    await page.getByRole("button", { name: /Checkpoint/i }).first().click();
    await expect(page.getByText(/Checkpoint archived/i)).toBeVisible();

    await page.getByRole("button", { name: "Toggle Inspector" }).click();
    await expect(page.getByLabel("Context and Telemetry Drawer")).toBeVisible();

    // Tokens tab
    await expect(page.getByText(/Hot Estimate:/i)).toBeVisible();

    // Worklog tab
    await page.getByRole("tab", { name: "Worklog" }).click();
    await expect(page.getByText("HANDOFF.md", { exact: true })).toBeVisible();
    await expect(page.getByText("WORKLOG.md", { exact: true })).toBeVisible();

    // Graph tab
    const drawer = page.getByLabel("Context and Telemetry Drawer");
    await page.getByRole("tab", { name: "Graph" }).click();
    await drawer.getByRole("button", { name: /Refresh AST/i }).click();
    await expect(drawer.getByText(/\d+\s+nodes/i)).toBeVisible();

    // Archives tab
    await page.getByRole("tab", { name: "Archives" }).click();
    await expect(drawer.getByText("Archived Chunks (FTS5)")).toBeVisible();
    const chunkBtn = drawer.getByRole("button", { name: /task_001_/i }).first();
    await expect(chunkBtn).toBeVisible();
    await chunkBtn.click();
    await expect(drawer.getByText(/hello workspace/i)).toBeVisible();

    // Terminal tab (PTY drawer command execution)
    await page.getByRole("tab", { name: "Terminal" }).click();
    const termInput = drawer.getByPlaceholder(/Run workspace cmd/i);
    await expect(termInput).toBeVisible();
    await termInput.fill("ls");
    await drawer.getByRole("button", { name: /^Run$/ }).click();
    await expect(drawer.getByRole("button", { name: /^Run$/ })).toBeEnabled();

    // 7. Ctrl+K Command Palette
    await page.keyboard.press("Control+k");
    await expect(page.getByRole("dialog", { name: "Command Palette" })).toBeVisible();
    await page.keyboard.press("Escape");

    // 8. Multi-chat creation, workspace location decider, strict per-workspace chat isolation & chat deletion
    const chatRowsInWs1 = await page
      .getByRole("region", { name: "Workspace workspace" })
      .locator(".session-row-wrap")
      .count();
    await page.getByRole("button", { name: "New Chat", exact: true }).click();
    await expect(
      page.getByRole("region", { name: "Workspace workspace" }).locator(".session-row-wrap"),
    ).toHaveCount(chatRowsInWs1 + 1);
    await page.getByRole("button", { name: /^Delete chat New Session/i }).first().click();
    await page.getByRole("button", { name: /^Confirm delete chat New Session/i }).first().click();
    await expect(
      page.getByRole("region", { name: "Workspace workspace" }).locator(".session-row-wrap"),
    ).toHaveCount(chatRowsInWs1);

    // 9. Skills Modal & Settings Modal (Workspace Location Decider, Prompts, iGPU preflight)
    await page.getByRole("button", { name: /^Skills$/i }).click();
    await expect(
      page.getByRole("dialog", { name: "Markdown Skills Editor" }),
    ).toBeVisible();
    await page.keyboard.press("Escape");

    await page.getByRole("button", { name: /^Settings$/i }).click();
    const settingsDlg = page.getByRole("dialog", { name: "Settings" });
    await expect(settingsDlg).toBeVisible();
    const ws1Path = await settingsDlg.getByLabel("Workspace path").inputValue();
    await settingsDlg
      .getByLabel("Agent Project Rules Prompt")
      .fill("Always run tests before finishing.");
    await settingsDlg
      .getByLabel("Agent Project Brief")
      .fill("E2E test workspace for harnassLLM.");
    await settingsDlg.getByRole("button", { name: /Save Project Prompts/i }).click();
    await expect(settingsDlg.getByText(/Saved for this project\./i)).toBeVisible();
    await settingsDlg.getByRole("button", { name: /Run iGPU Preflight/i }).click();
    await expect(settingsDlg.getByText(/Loaded ctx:/i)).toBeVisible();

    // Switch to workspace_two via Workspace Location Decider in Settings & verify strict chat isolation
    const ws2Path = `${ws1Path}_two`;
    await settingsDlg.getByLabel("Workspace path").fill(ws2Path);
    await settingsDlg.getByRole("button", { name: /Apply workspace path/i }).click();
    await expect(
      settingsDlg.getByRole("button", { name: "Remove workspace workspace_two" }),
    ).toBeVisible();
    await page.keyboard.press("Escape");

    const ws2Region = page.getByRole("region", { name: "Workspace workspace_two" });
    await expect(ws2Region).toBeVisible();
    await expect(ws2Region.getByText("No chats yet")).toBeVisible();
    await expect(page.getByText("Ready for local 26B–36B MoE coding")).toBeVisible();

    // Create a chat inside workspace_two, then delete the whole workspace_two from Sidebar
    await page.getByRole("button", { name: "New chat in workspace_two" }).click();
    await expect(ws2Region.locator(".session-row-wrap")).toHaveCount(1);
    await page.getByRole("button", { name: "Delete workspace workspace_two" }).click();
    await page.getByRole("button", { name: "Confirm delete workspace workspace_two" }).click();
    await expect(ws2Region).not.toBeVisible();

    // Verify primary workspace chats restored cleanly when switching away from deleted workspace
    await expect(page.getByText("hello workspace", { exact: true }).first()).toBeVisible();

    // Reopen Settings to verify per-project rules & brief stayed isolated per workspace
    await page.getByRole("button", { name: /^Settings$/i }).click();
    await expect(settingsDlg.getByLabel("Agent Project Rules Prompt")).toHaveValue(
      "Always run tests before finishing.",
    );
    await expect(settingsDlg.getByLabel("Agent Project Brief")).toHaveValue(
      "E2E test workspace for harnassLLM.",
    );
    await page.keyboard.press("Escape");

    expect(consoleErrors, `Unexpected console.error: ${consoleErrors.join(" | ")}`).toEqual([]);
    expect(pageErrors, `Unexpected uncaught pageerror: ${pageErrors.join(" | ")}`).toEqual([]);
  });

  test("each answer stays in its own chat, survives Stop, and never freezes the app", async ({
    page,
  }) => {
    const composer = page.getByPlaceholder(/Message local model/i);
    const chat = page.locator(".chat-scroll");
    const row = (title: string) => page.locator(".session-row-main", { hasText: title });
    const ask = async (text: string) => {
      await page.getByRole("button", { name: "New Chat", exact: true }).click();
      await expect(page.locator(".session-row-wrap.active")).toContainText("New Session");
      await composer.fill(text);
      await composer.press("Enter");
      await expect(chat.getByText(text, { exact: true })).toBeVisible();
    };

    await page.goto("/");
    await expect(page.locator(".topbar").getByText(/Loaded/i)).toBeVisible();

    // A label like "c#" used to freeze the tab, and again on every start after that
    await ask("csharp please");
    await expect(chat.getByText("int x = 1;")).toBeVisible();
    await expect(chat.getByRole("heading", { name: "Next steps" })).toBeVisible();
    await page.reload();
    await expect(chat.getByText("int x = 1;")).toBeVisible();

    // An answer that hit the length limit says so and can be continued
    await ask("long answer please");
    await expect(chat.getByText("This answer reached the length limit.")).toBeVisible();
    await page.reload();
    await chat.getByRole("button", { name: "Continue" }).click();
    await expect(chat.getByText("Continue exactly where you stopped.")).toBeVisible();
    await expect(chat.getByRole("heading", { name: "Summary" })).toBeVisible();

    // An answer keeps running in the background without leaking into the open chat
    await ask("slow stream background");
    await expect(chat.getByText(/chunk2/)).toBeVisible();
    await row("csharp please").click();
    await expect(chat.getByText("int x = 1;")).toBeVisible();
    await expect(page.getByRole("img", { name: "Answering" })).toBeVisible();
    await expect(page.getByRole("button", { name: /^Send$/ })).toBeVisible();
    await expect(chat.getByText(/chunk\d/)).toHaveCount(0);

    // Coming back shows the question once and the answer still growing
    await row("slow stream background").click();
    await expect(chat.getByText("slow stream background", { exact: true })).toHaveCount(1);
    await expect(page.getByRole("button", { name: /^Stop$/ })).toBeVisible();
    await row("csharp please").click();
    await expect(page.getByRole("img", { name: "Answering" })).toHaveCount(0);
    await expect(page.locator(".session-row-wrap.active")).toContainText("csharp please");
    await expect(chat.getByText(/chunk\d/)).toHaveCount(0);
    await row("slow stream background").click();
    await expect(chat.getByText(/chunk29/)).toBeVisible();

    // An approval waits in its own chat and is flagged in the sidebar
    await ask("edit app in the background");
    const approval = page.getByRole("dialog", { name: "Permission Required" });
    await expect(approval).toBeVisible();
    await row("csharp please").click();
    await expect(approval).toHaveCount(0);
    await expect(page.getByRole("img", { name: "Waiting for your approval" })).toBeVisible();
    await row("edit app in the background").click();
    await approval.getByRole("button", { name: "Deny" }).click();
    await expect(chat.getByText(/Edit cancelled as requested/)).toBeVisible();

    // Stop keeps what was already written, also after a restart
    await ask("slow stream stopped");
    await expect(chat.getByText(/chunk2/)).toBeVisible();
    await page.getByRole("button", { name: /^Stop$/ }).click();
    await expect(chat.getByText("Aborted by user")).toBeVisible();
    await page.reload();
    await expect(chat.getByText("slow stream stopped", { exact: true })).toBeVisible();
    await expect(chat.getByText(/chunk2/)).toBeVisible();
    await expect(chat.getByText("Aborted by user")).toBeVisible();
  });
});
