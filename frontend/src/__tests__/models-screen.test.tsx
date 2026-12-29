import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type {
  EngineOverview,
  HarnassClient,
  LibraryItem,
  LoadSettings,
  ModelSettings,
  ModelSettingsResponse,
} from "../api/client";
import { type ModelsPage, ModelsScreen } from "../features/models/ModelsScreen";
import type { Downloads, ModelSearch } from "../features/models/useModelSearch";
import type { Harness } from "../state/useHarness";

const STANDARD: ModelSettings = {
  load: {
    engine: "", api_name: "", unload_after_minutes: 30, context_length: null, gpu_layers: "auto",
    cpu_threads: null, batch_size: null, ubatch_size: null, parallel: 1, unified_cache: null,
    context_checkpoints: null, thinking_budget: null, thinking_budget_message: "", rope_base: null,
    rope_scale: null, cache_on_gpu: null, load_mode: "auto", lazy_mode: "auto", seed: null,
    experts_used: null, cpu_expert_layers: null, expert_cache_mib: null, speculation: "auto",
    draft_model: "", chat_template: "", flash_attention: "auto", cache_type_k: null,
    cache_type_v: null, use_vision: true, arguments: [],
  } as LoadSettings,
  answer: { temperature: null, top_p: null, top_k: null, min_p: null, repeat_penalty: null },
};

function item(id: string, extra: Partial<LibraryItem> = {}): LibraryItem {
  return {
    id, key: id, name: id, publisher: "maker", quantization: "Q4_0", path: `/m/${id}.gguf`, size_bytes: 5e9,
    modified_at: "2026-12-01T10:00:00Z", vision_path: null, kind: "chat", architecture: "llama",
    parameters: "9B", context_length: 32768, layers: 32, experts: 0, experts_used: 0, tools: true,
    thinking: { levels: { off: {}, on: {} }, default: "on", can_keep: false }, mtp: false, tokenizer_id: "t",
    suggested: { temperature: 0.6, top_p: null, top_k: null, min_p: null, repeat_penalty: null },
    problem: "", changed: false, ...extra,
  } as LibraryItem;
}

const MODELS = [
  item("Tiny", { size_bytes: 3e9 }),
  item("Mixed", { experts: 8, experts_used: 2, size_bytes: 21e9, changed: true, vision_path: "/v" }),
  item("Words", { kind: "embedding", tools: false, size_bytes: 1e8 }),
  item("Broken", { problem: "1 of 2 files are missing." }),
];

/** Answers like the server: settings become arguments, and by-hand ones win. */
function planFor(settings: ModelSettings): ModelSettingsResponse {
  const { load } = settings;
  const own = new Map(load.arguments.map((a) => [a.flag, a]));
  const base = [
    { flag: "--model", value: "/m/x.gguf", by_hand: false },
    { flag: "--ctx-size", value: String(load.context_length ?? 16384), by_hand: false },
    { flag: "--jinja", value: "", by_hand: false },
  ].filter((a) => !own.has(a.flag));
  const added = load.arguments
    .filter((a) => a.enabled && a.flag !== "--unheard-of")
    .map((a) => ({ flag: a.flag, value: a.value, by_hand: true }));
  return {
    settings,
    standard: STANDARD,
    app_arguments: [
      { flag: "--model", value: "/m/x.gguf", by_hand: false },
      { flag: "--ctx-size", value: String(load.context_length ?? 16384), by_hand: false },
      { flag: "--jinja", value: "", by_hand: false },
    ],
    in_use: null,
    threads: 12,
    arguments: [...base, ...added],
    unknown: load.arguments.filter((a) => a.flag === "--unheard-of").map((a) => a.flag),
    context_length: load.context_length ?? 16384,
    problem: "",
  };
}

const idle: EngineOverview = {
  status: { state: "empty", model_id: "", model_name: "", progress: null, context_length: null, engine: "", engine_kind: "", error: "", ignored: [] },
  system: { memory_total: 32e9, memory_used: 8e9, cpu_percent: 5, engine_memory: 0, engine_mapped: 0, engine_cpu_percent: 0 },
  download: { running: false, version: "", received: 0, size: 0, error: "", build: "", finished: 0 },
  tuning: { running: false, model_id: "", current: 0, trials: [], best: null, error: "" },
};

function setup(page: ModelsPage = "all", overview: EngineOverview = idle, empty = false) {
  const client = {
    library: vi.fn(async () => ({ folders: ["/m"], download_folder: "/own", models: MODELS })),
    listEngines: vi.fn(async () => ({
      active: "/e/gpu",
      chosen: "",
      best: "/e/gpu",
      engines: [
        { path: "/e/gpu", name: "Good", source: "official", version: "b7", kind: "vulkan", release: "b7", gpu: true, problem: "" },
        { path: "/e/bad", name: "Bad", source: "custom", version: "", kind: "", release: "", gpu: false, problem: "The file is missing." },
      ],
    })),
    modelSettings: vi.fn(async () => planFor(STANDARD)),
    previewModelSettings: vi.fn(async (_id: string, s: ModelSettings) => planFor(s)),
    estimateMemory: vi.fn(async (_id: string, load: LoadSettings) => {
      const total = 6e9 + (load.context_length ?? 16384) * 1e6;
      return { gpu: 5e9, computer: 1e9, vision: 0, total, available: 25e9, fits: total <= 25e9 };
    }),
    saveModelSettings: vi.fn(async (_id: string, s: ModelSettings) => planFor(s)),
    loadIntoEngine: vi.fn(async () => idle.status),
    unloadEngine: vi.fn(async () => idle.status),
    readArguments: vi.fn(async () => [{ flag: "--threads", value: "4", enabled: true }]),
    chatTemplate: vi.fn(async () => "{{ messages }}"),
    startTuning: vi.fn(async () => {}),
    stopTuning: vi.fn(async () => {}),
  };
  const h = {
    client: client as unknown as HarnassClient,
    settings: { default_engine: "", custom_engines: ["/e/bad"] },
    setBanner: vi.fn(),
    refreshModels: vi.fn(async () => {}),
    saveSettings: vi.fn(async () => {}),
  };
  if (empty) {
    client.library.mockResolvedValue({ folders: [], download_folder: "/own", models: [] });
    client.listEngines.mockResolvedValue({ active: "", chosen: "", best: "", engines: [] });
  }
  const onUse = vi.fn();
  render(
    <ModelsScreen
      h={h as unknown as Harness}
      page={page}
      overview={overview}
      search={{} as ModelSearch}
      downloads={{ items: [], finished: 0 } as unknown as Downloads}
      downloadsButton={null}
      official={{ official: null, checking: false, load: vi.fn(async () => {}) }}
      onEngineChanged={vi.fn()}
      onUse={onUse}
      onVoiceSettings={vi.fn()}
    />,
  );
  return { client, h, onUse };
}
const pick = async (name: string) => fireEvent.click(await screen.findByRole("button", { name }));
const names = () => screen.getAllByRole("row").slice(1).map((r) => within(r).getAllByRole("button")[0].textContent);

describe("library", () => {
  it("lists, sorts and filters models, and marks those with their own settings", async () => {
    setup();
    await screen.findByText("4 models · 29.1 GB");
    expect(names()).toEqual(["Broken", "Mixed", "Tiny", "Words"]);
    fireEvent.click(screen.getByRole("button", { name: "Size" }));
    expect(names()).toEqual(["Words", "Tiny", "Broken", "Mixed"]);
    const mixed = screen.getByRole("row", { name: /Mixed/ });
    expect(within(mixed).getByRole("img", { name: "Has its own settings" })).toBeInTheDocument();
    expect(within(mixed).getByRole("img", { name: "Understands pictures" })).toBeInTheDocument();
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "tin" } });
    expect(names()).toEqual(["Tiny"]);
  });

  it("says on an empty computer that the engine is missing too", async () => {
    setup("all", idle, true);
    expect(await screen.findByText(/no models yet.*also no engine yet/i)).toBeTruthy();
  });

  it("shows one kind of model per page", async () => {
    setup("embedding");
    await screen.findByText(/^1 model ·/);
    expect(names()).toEqual(["Words"]);
  });
});

const panel = (name = "Tiny") => screen.findByRole("complementary", { name });
const windowOf = (name = "Tiny") => screen.findByRole("dialog", { name: `Load ${name}` });
const field = (name: string, scope: ReturnType<typeof within> = screen) => scope.getByRole("textbox", { name });
const type = (element: HTMLElement, value: string) => {
  fireEvent.change(element, { target: { value } });
  fireEvent.blur(element);
};
const choose = (name: string, option: string) => {
  const window = within(screen.getByRole("dialog"));
  fireEvent.click(window.getByRole("combobox", { name }));
  fireEvent.click(window.getByRole("option", { name: option }));
};

describe("one model", () => {
  it("shows the memory it needs and saves changes by itself", async () => {
    const { client } = setup();
    await pick("Tiny");
    expect(await screen.findByText("22.4 GB")).toBeInTheDocument();
    const context = field("Context Length");
    expect(context).toHaveValue("16384"); // a real number, not a grey one
    type(context, "99999999");
    expect(context).toHaveValue("32768"); // no more than the model can hold
    expect(await screen.findByText(/does not fit/)).toBeInTheDocument();
    await waitFor(() => expect(client.saveModelSettings).toHaveBeenCalled());
    expect(client.saveModelSettings.mock.calls[0][1].load.context_length).toBe(32768);
    expect(client.loadIntoEngine).not.toHaveBeenCalled();
  });

  it("saves what was just changed when the panel closes", async () => {
    const { client } = setup();
    await pick("Tiny");
    fireEvent.click(await screen.findByRole("tab", { name: "Answers" }));
    fireEvent.change(screen.getByRole("spinbutton", { name: /Temperature/ }), { target: { value: "0.2" } });
    fireEvent.click(screen.getByRole("button", { name: "Model panel" }));
    expect(screen.queryByRole("complementary")).toBeNull();
    await waitFor(() => expect(client.saveModelSettings).toHaveBeenCalled());
    expect(client.saveModelSettings.mock.calls[0][1].answer.temperature).toBe(0.2);
  });

  it("offers a new chat, and unloading once it is loaded", async () => {
    const loaded = { ...idle, status: { ...idle.status, state: "ready" as const, model_id: "Tiny" } };
    const { onUse, client } = setup("all", loaded);
    await pick("Tiny");
    fireEvent.click(await screen.findByRole("button", { name: "Use in new chat" }));
    await waitFor(() => expect(onUse).toHaveBeenCalledWith("Tiny"));
    fireEvent.click(screen.getByRole("button", { name: "Unload" }));
    expect(client.unloadEngine).toHaveBeenCalled();
  });

  it("leads to the window again from the settings of a loaded model", async () => {
    const loaded = { ...idle, status: { ...idle.status, state: "ready" as const, model_id: "Tiny" } };
    const { client } = setup("all", loaded);
    client.modelSettings.mockResolvedValue({ ...planFor(STANDARD), in_use: STANDARD.load });
    client.previewModelSettings.mockImplementation(async (_id, s) => ({ ...planFor(s), in_use: STANDARD.load }));
    await pick("Tiny");
    expect(await screen.findByText(/Loaded with these settings/)).toBeInTheDocument();
    type(field("Context Length"), "8192");
    expect(screen.getByText(/runs with other ones/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Load again" }));
    expect(await windowOf()).toBeInTheDocument();
  });

  it("explains what is wrong with a broken model instead of offering to load it", async () => {
    setup();
    await pick("Broken");
    expect(await screen.findByText("1 of 2 files are missing.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Load model/ })).toBeNull();
  });

  it("looks for the fastest settings and shows how fast each way was", async () => {
    const trial = (label: string, write_speed: number, seconds: number | null, problem = "") => ({
      label, settings: {}, read_speed: 40, write_speed, seconds, problem,
    });
    const trials = [trial("Way one", 3, 82), trial("Way two", 5, 55), trial("Way three", 0, null, "Not enough memory.")];
    const tuning = { running: false, model_id: "Tiny", current: 2, trials, best: 1, error: "" };
    const { client } = setup("all", { ...idle, tuning });
    await pick("Tiny");
    const card = await screen.findByRole("region", { name: "Fastest settings" });
    expect(within(card).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "Way onereads 40, writes 3.0 tok/s · 1 min 22 s for an everyday answer",
      "Way twoFastest, savedreads 40, writes 5.0 tok/s · 55 s for an everyday answer",
      "Way threeNot enough memory.",
    ]);
    fireEvent.click(within(card).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(client.startTuning).toHaveBeenCalledWith("Tiny"));
  });

  it("shows what the maker recommends for answers", async () => {
    setup();
    await pick("Tiny");
    fireEvent.click(await screen.findByRole("tab", { name: "Answers" }));
    expect(await screen.findByRole("spinbutton", { name: /Temperature/ })).toHaveAttribute("placeholder", "0.6");
  });

  it("has a gear and a menu in every row, with nothing that deletes", async () => {
    Object.assign(navigator, { clipboard: { writeText: vi.fn(async () => {}) } });
    const { client } = setup();
    fireEvent.click(await screen.findByRole("button", { name: "Load settings of Mixed" }));
    expect(await panel("Mixed")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Load" })).toHaveAttribute("aria-selected", "true");
    expect(screen.queryByRole("button", { name: "Load settings of Words" })).toBeNull();

    const menu = async () => {
      fireEvent.click(screen.getByRole("button", { name: "More for Mixed" }));
      return screen.findByRole("menu", { name: "More for Mixed" });
    };
    const entries = within(await menu()).getAllByRole("menuitem").map((i) => i.textContent);
    expect(entries).toEqual([
      "Use in new chat", "Load model", "Copy name", "Copy file path", "Back to standard settings",
    ]);
    fireEvent.click(screen.getByRole("menuitem", { name: "Copy file path" }));
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith("/m/Mixed.gguf");
    await menu();
    fireEvent.click(screen.getByRole("menuitem", { name: "Back to standard settings" }));
    await waitFor(() => expect(client.saveModelSettings).toHaveBeenCalledWith("Mixed", STANDARD));
  });
});

describe("load settings", () => {
  beforeEach(() => {
    window.localStorage.clear();
    Object.assign(navigator, { clipboard: { writeText: vi.fn(async () => {}) } });
  });
  const open = async (name = "Tiny", advanced = true, made = setup()) => {
    if (advanced) window.localStorage.setItem("harnass_load_advanced", "1");
    await pick(name);
    fireEvent.click(await screen.findByRole("button", { name: "Load model" }));
    const dialog = within(await windowOf(name));
    await dialog.findByRole("textbox", { name: "Context Length" });
    return { ...made, dialog };
  };
  const rows = () =>
    [...document.querySelectorAll<HTMLElement>("dialog .lw-row")].map((row) => row.dataset.setting);
  const load = () => fireEvent.click(screen.getByRole("button", { name: "Load Model" }));

  it("shows few rows at first, and every setting with the advanced ones", async () => {
    const { dialog } = await open("Tiny", false);
    expect(rows()).toEqual([
      "file", "api_name", "unload_after_minutes", "context_length", "gpu_layers", "cpu_threads",
    ]);
    fireEvent.click(dialog.getByRole("switch", { name: "Show advanced settings" }));
    expect(window.localStorage.getItem("harnass_load_advanced")).toBe("1");
    expect(rows()).toEqual([
      "file", "api_name", "unload_after_minutes", "context_length", "gpu_layers", "cpu_threads",
      "batch_size", "ubatch_size", "parallel", "unified_cache", "context_checkpoints", "thinking_budget",
      "thinking_budget_message", "rope_base", "rope_scale", "cache_on_gpu", "load_mode", "lazy_mode", "seed",
      "speculation", "chat_template", "flash_attention", "cache_type_k", "cache_type_v", "engine", "arguments",
    ]);
  });

  it("shows the rows for experts and pictures only where they mean something", async () => {
    const { dialog } = await open("Mixed");
    expect(field("Number of layers for which to force MoE weights onto CPU", dialog)).toHaveValue("0");
    const mixed = rows();
    for (const key of ["experts_used", "cpu_expert_layers", "expert_cache_mib", "use_vision"]) {
      expect(mixed).toContain(key);
    }
    const known = Object.keys(STANDARD.load).filter((k) => !["arguments", "draft_model"].includes(k));
    expect(mixed.filter((k) => k !== "file" && k !== "arguments").sort()).toEqual(known.sort());
  });

  it("writes each row into its setting, and a tick that is off leaves it to the engine", async () => {
    const { dialog, client } = await open();
    type(field("API Identifier", dialog), "mine");
    type(field("Context Length", dialog), "8192");
    type(field("GPU Offload", dialog), "12");
    type(field("CPU Thread Pool Size", dialog), "4");
    type(field("Evaluation Batch Size", dialog), "1024");
    type(field("Physical Batch Size", dialog), "256");
    type(field("Max Concurrent Predictions", dialog), "2");
    type(field("Context Checkpoints", dialog), "8");
    type(field("Reasoning Budget Message", dialog), "enough");
    fireEvent.click(dialog.getByRole("switch", { name: "Unified KV Cache" }));
    fireEvent.click(dialog.getByRole("switch", { name: "Offload KV Cache to GPU Memory" }));
    for (const name of ["Reasoning Budget", "RoPE Frequency Base", "RoPE Frequency Scale", "Seed"]) {
      fireEvent.click(dialog.getByRole("checkbox", { name: `Set ${name}` }));
      expect(field(name, dialog)).toHaveFocus();
    }
    fireEvent.click(dialog.getByRole("checkbox", { name: "Set RoPE Frequency Scale" })); // off again
    fireEvent.click(dialog.getByRole("checkbox", { name: "Set Auto Unload If Idle (TTL)" }));
    fireEvent.click(dialog.getByRole("checkbox", { name: "Set K Cache Quantization Type" }));
    choose("K Cache Quantization Type", "q8_0, half the memory");
    fireEvent.click(dialog.getByRole("checkbox", { name: "Set V Cache Quantization Type" }));
    choose("Model Load Mode", "Read into memory");
    choose("On-Demand Tensor Loading", "On");
    choose("Flash Attention", "Off");
    choose("Engine", "Good b7");
    load();
    await waitFor(() => expect(client.loadIntoEngine).toHaveBeenCalledWith("Tiny", false));
    expect(client.saveModelSettings.mock.calls[0][1].load).toEqual({
      ...STANDARD.load,
      api_name: "mine", context_length: 8192, gpu_layers: 12, cpu_threads: 4, batch_size: 1024,
      ubatch_size: 256, parallel: 2, context_checkpoints: 8, thinking_budget_message: "enough",
      unified_cache: true, cache_on_gpu: false, thinking_budget: 4096, rope_base: 10000, seed: 42,
      unload_after_minutes: null, cache_type_k: "q8_0", cache_type_v: "f16", load_mode: "none",
      lazy_mode: "on", flash_attention: "off", engine: "/e/gpu",
    });
  });

  it("loads for this time only without the tick, and saves nothing", async () => {
    const { dialog, client } = await open("Tiny", false);
    const slider = dialog.getByRole("slider", { name: "Context Length slider" });
    fireEvent.change(slider, { target: { value: "1000" } });
    expect(field("Context Length", dialog)).toHaveValue("32768");
    fireEvent.pointerUp(slider);
    fireEvent.change(dialog.getByRole("slider", { name: "GPU Offload slider" }), { target: { value: "0" } });
    fireEvent.pointerUp(dialog.getByRole("slider", { name: "GPU Offload slider" }));
    fireEvent.click(dialog.getByRole("checkbox", { name: /Remember settings/ }));
    load();
    await waitFor(() => expect(client.loadIntoEngine).toHaveBeenCalled());
    expect(client.loadIntoEngine).toHaveBeenCalledWith("Tiny", false, {
      ...STANDARD.load,
      context_length: 32768,
      gpu_layers: 0,
    });
    expect(client.saveModelSettings).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("moves the context slider by 1,024 with each arrow key", async () => {
    const { dialog } = await open("Tiny", false);
    const slider = dialog.getByRole("slider", { name: "Context Length slider" });
    const press = (key: string) => {
      fireEvent.keyDown(slider, { key });
      fireEvent.keyUp(slider, { key });
      return (field("Context Length", dialog) as HTMLInputElement).value;
    };
    expect([press("ArrowLeft"), press("ArrowLeft"), press("ArrowRight")]).toEqual(["15360", "14336", "15360"]);
  });

  it("starts with what the model runs with, and then does not remember by itself", async () => {
    const made = setup();
    made.client.modelSettings.mockResolvedValue({
      ...planFor(STANDARD),
      in_use: { ...STANDARD.load, context_length: 4096 },
    });
    const { dialog } = await open("Tiny", false, made);
    expect(field("Context Length", dialog)).toHaveValue("4096");
    expect(dialog.getByRole("checkbox", { name: /Remember settings/ })).not.toBeChecked();
  });

  it("loads with Ctrl + Enter, and Escape closes the menu first, then the window", async () => {
    const { dialog, client } = await open();
    const menu = dialog.getByRole("combobox", { name: "Model Load Mode" });
    fireEvent.keyDown(menu, { key: "ArrowDown" });
    fireEvent.keyDown(menu, { key: "m" });
    fireEvent.keyDown(menu, { key: "Enter" });
    expect(menu).toHaveTextContent("Memory-map (mmap)");
    fireEvent.keyDown(menu, { key: "ArrowDown" });
    fireEvent.keyDown(menu, { key: "Escape" });
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    fireEvent.change(field("Context Length", dialog), { target: { value: "100" } }); // too small so far
    field("Context Length", dialog).focus();
    fireEvent.keyDown(window, { key: "Enter", ctrlKey: true });
    await waitFor(() => expect(client.loadIntoEngine).toHaveBeenCalledWith("Tiny", true));
    expect(client.saveModelSettings.mock.calls[0][1].load).toMatchObject({ load_mode: "mmap" });
  });

  it("throws the draft away with Cancel", async () => {
    const { dialog, client } = await open();
    type(field("Context Length", dialog), "8192");
    fireEvent.click(dialog.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(client.saveModelSettings).not.toHaveBeenCalled();
    expect(client.loadIntoEngine).not.toHaveBeenCalled();
  });

  it("says when it does not fit, and loads anyway on purpose", async () => {
    const { dialog, client } = await open();
    type(field("Context Length", dialog), "32768");
    expect(await dialog.findByText(/does not fit into the free memory/)).toBeInTheDocument();
    fireEvent.click(dialog.getByRole("button", { name: "Load anyway" }));
    await waitFor(() => expect(client.loadIntoEngine).toHaveBeenCalledWith("Tiny", true));
  });

  it("stays calm about a big model that is read from the disk", async () => {
    const { dialog } = await open();
    type(field("Context Length", dialog), "32768");
    choose("Model Load Mode", "Memory-map (mmap)");
    expect(await dialog.findByText(/read from the disk while it answers/)).toBeInTheDocument();
    expect(dialog.getByRole("button", { name: "Load Model" })).toBeEnabled();
  });

  it("says it as calmly in the side panel", async () => {
    setup();
    await pick("Tiny");
    const side = within(await panel());
    type(await side.findByRole("textbox", { name: "Context Length" }), "32768");
    fireEvent.click(side.getByRole("switch", { name: "Show advanced settings" }));
    fireEvent.click(side.getByRole("combobox", { name: "Model Load Mode" }));
    fireEvent.click(side.getByRole("option", { name: "Memory-map (mmap)" }));
    expect(await side.findByText(/read from the disk while it answers/)).not.toHaveClass("error-text");
    expect(side.queryByText(/does not fit/)).toBeNull();
  });

  it("asks for a helper model when one is needed, and lets the template be changed", async () => {
    const { dialog, client } = await open();
    choose("Speculative Decoding", "Smaller model as helper");
    choose("Helper model", "Mixed");
    fireEvent.click(dialog.getByRole("button", { name: "Open the chat template" }));
    const box = await dialog.findByRole("textbox", { name: "Chat template" });
    await waitFor(() => expect(box).toHaveValue("{{ messages }}"));
    fireEvent.change(box, { target: { value: "mine" } });
    fireEvent.click(dialog.getByRole("button", { name: "Use this template" }));
    load();
    await waitFor(() => expect(client.saveModelSettings).toHaveBeenCalled());
    expect(client.saveModelSettings.mock.calls[0][1].load).toMatchObject({
      speculation: "draft",
      draft_model: "Mixed",
      chat_template: "mine",
    });
  });

  it("switches arguments off, changes, adds and pastes them", async () => {
    const { dialog, client } = await open();
    expect(dialog.queryByRole("table")).toBeNull();
    fireEvent.click(dialog.getByRole("switch", { name: "llama.cpp Arguments Override" }));
    const table = within(dialog.getByRole("table", { name: "Arguments" }));
    const lines = () => table.getAllByRole("row").map((row) => row.textContent);
    expect(lines()).toContain("--port<dynamic>");

    fireEvent.click(table.getByRole("checkbox", { name: "Use --jinja" }));
    expect(table.getByRole("checkbox", { name: "Use --jinja" })).not.toBeChecked();

    fireEvent.click(table.getByRole("button", { name: "Change --ctx-size" }));
    fireEvent.change(table.getByRole("textbox", { name: "Value" }), { target: { value: "4096" } });
    fireEvent.click(table.getByRole("button", { name: "Set" }));
    expect(lines()).toContain("--ctx-size4096");

    fireEvent.click(dialog.getByRole("button", { name: "Import overrides from clipboard" }));
    fireEvent.change(dialog.getByRole("textbox", { name: "Command line" }), { target: { value: "-t 4" } });
    fireEvent.click(dialog.getByRole("button", { name: "Use these" }));
    await waitFor(() => expect(lines()).toContain("--threads4"));

    fireEvent.click(table.getByRole("button", { name: "Add argument" }));
    fireEvent.change(table.getByRole("textbox", { name: "Argument" }), { target: { value: "--unheard-of" } });
    fireEvent.click(table.getByRole("button", { name: "Set" }));
    await waitFor(() => expect(lines()).toContain("--unheard-ofnot in this engine"));

    await act(async () => fireEvent.click(dialog.getByRole("button", { name: "Export overrides to clipboard" })));
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith("--ctx-size 4096 --threads 4 --unheard-of");

    // Switched off, nothing of it reaches the engine; switched on again, it is back
    const override = dialog.getByRole("switch", { name: "llama.cpp Arguments Override" });
    fireEvent.click(override);
    expect(dialog.queryByRole("table")).toBeNull();
    fireEvent.click(override);
    fireEvent.click(within(dialog.getByRole("table")).getByRole("checkbox", { name: "Exclude all" }));
    load();
    await waitFor(() => expect(client.saveModelSettings).toHaveBeenCalled());
    const args = client.saveModelSettings.mock.calls[0][1].load.arguments;
    expect(args.filter((a) => !a.enabled).map((a) => a.flag).sort()).toEqual(["--ctx-size", "--jinja"]);
    expect(args).toHaveLength(4);
  });
});

describe("folders", () => {
  it("adds and removes folders", async () => {
    const { h } = setup("folders");
    await screen.findByText("4 models found");
    fireEvent.change(screen.getByRole("textbox", { name: "Folder with models" }), { target: { value: "/big " } });
    fireEvent.click(screen.getByRole("button", { name: "Add folder" }));
    await waitFor(() => expect(h.saveSettings).toHaveBeenCalledWith({ model_folders: ["/m", "/big"] }));
    fireEvent.click(await screen.findByRole("button", { name: "Stop looking in /m" }));
    await waitFor(() => expect(h.saveSettings).toHaveBeenCalledWith({ model_folders: [] }));
  });
});
