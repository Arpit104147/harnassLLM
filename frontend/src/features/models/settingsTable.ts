import type { LibraryItem, LoadSettings } from "../../api/client";

export type SettingKey = Exclude<keyof LoadSettings, "arguments" | "chat_template" | "draft_model">;

interface Base {
  key: SettingKey;
  label: string;
  hint?: string;
  /** Leaves out settings that mean nothing for this model */
  only?: (model: LibraryItem) => boolean;
}
interface NumberSetting extends Base {
  kind: "number";
  min: number;
  max?: (model: LibraryItem) => number | undefined;
  step?: number;
  unit?: string;
  /** Shown while the value is left to the engine */
  auto: string | ((model: LibraryItem) => string);
}
interface ChoiceSetting extends Base {
  kind: "choice";
  /** Value and wording. `null` leaves it to the engine */
  options: [string | boolean | null, string][];
}
interface TextSetting extends Base {
  kind: "text";
  placeholder?: (model: LibraryItem) => string;
}
export type Setting = NumberSetting | ChoiceSetting | TextSetting;

export interface SettingGroup {
  title: string;
  settings: Setting[];
}

const AUTO_ON_OFF: [string, string][] = [
  ["auto", "Auto"],
  ["on", "On"],
  ["off", "Off"],
];
const PRECISION: [string | null, string][] = [
  [null, "Standard (f16)"],
  ["f32", "f32, exact"],
  ["f16", "f16"],
  ["bf16", "bf16"],
  ["f8_e4m3", "f8_e4m3"],
  ["q8_0", "q8_0, half the memory"],
  ["q5_1", "q5_1"],
  ["q5_0", "q5_0"],
  ["q4_1", "q4_1"],
  ["q4_0", "q4_0, a quarter of the memory"],
  ["iq4_nl", "iq4_nl"],
];
const hasExperts = (model: LibraryItem) => model.experts > 0;

/** Every way to change how a model is loaded, in the order people look for them. */
export const SETTING_GROUPS: SettingGroup[] = [
  {
    title: "Main",
    settings: [
      {
        key: "context_length",
        kind: "number",
        label: "Context length",
        hint: "How much text the model can keep in mind. More needs more memory.",
        min: 256,
        max: (m) => m.context_length ?? undefined,
        step: 1024,
        unit: "tokens",
        auto: "16,384",
      },
      {
        key: "gpu_layers",
        kind: "number",
        label: "GPU layers",
        hint: "How much of the model runs on the graphics chip. Auto picks what fits.",
        min: 0,
        max: (m) => m.layers + 1,
        auto: "Auto",
      },
      { key: "cpu_threads", kind: "number", label: "CPU threads", min: 1, auto: "Auto" },
      {
        key: "parallel",
        kind: "number",
        label: "Answers at the same time",
        hint: "They share the context length.",
        min: 1,
        max: () => 64,
        auto: "1",
      },
      {
        key: "unload_after_minutes",
        kind: "number",
        label: "Unload when idle",
        hint: "Frees the memory. The next message loads the model again.",
        min: 1,
        unit: "min",
        auto: "Never",
      },
      {
        key: "api_name",
        kind: "text",
        label: "Name used by the API",
        placeholder: (m) => m.id,
      },
      { key: "engine", kind: "choice", label: "Engine", options: [["", "Standard"]] },
    ],
  },
  {
    title: "Speed",
    settings: [
      {
        key: "speculation",
        kind: "choice",
        label: "Guessing ahead",
        hint: "App Engram remembers which words followed which, in all your chats, and only guesses where text repeats.",
        options: [
          ["engram", "App Engram"],
          ["auto", "Auto"],
          ["mtp", "MTP, built into the model"],
          ["dspark", "DSpark, with a helper model"],
          ["dflash", "DFlash, with a helper model"],
          ["ngram", "Ngram, this chat only"],
          ["mtp+ngram", "MTP and Ngram"],
          ["draft", "Smaller model as helper"],
          ["off", "Off"],
        ],
      },
      { key: "flash_attention", kind: "choice", label: "Flash attention", options: AUTO_ON_OFF },
      {
        key: "batch_size",
        kind: "number",
        label: "Evaluation batch",
        hint: "Tokens read in one go.",
        min: 1,
        auto: "2,048",
      },
      { key: "ubatch_size", kind: "number", label: "Physical batch", min: 1, auto: "512" },
    ],
  },
  {
    title: "Memory and cache",
    settings: [
      {
        key: "cache_on_gpu",
        kind: "choice",
        label: "Keep cache on the GPU",
        options: [
          [null, "Standard (on)"],
          [true, "On"],
          [false, "Off"],
        ],
      },
      {
        key: "unified_cache",
        kind: "choice",
        label: "One cache for all answers",
        options: [
          [null, "Auto"],
          [true, "On"],
          [false, "Off"],
        ],
      },
      {
        key: "context_checkpoints",
        kind: "number",
        label: "Context checkpoints",
        hint: "Saved points to go back to, so less has to be read again.",
        min: 0,
        auto: "32",
      },
      { key: "cache_type_k", kind: "choice", label: "K cache precision", options: PRECISION },
      { key: "cache_type_v", kind: "choice", label: "V cache precision", options: PRECISION },
      {
        key: "load_mode",
        kind: "choice",
        label: "How to load the file",
        options: [
          ["auto", "Auto"],
          ["none", "Copy into memory"],
          ["mmap", "Map from disk"],
          ["mlock", "Lock in memory"],
          ["mmap+mlock", "Map and lock"],
          ["dio", "Read directly from disk"],
        ],
      },
      {
        key: "lazy_mode",
        kind: "choice",
        label: "Load tensors on demand",
        options: AUTO_ON_OFF,
      },
      {
        key: "use_vision",
        kind: "choice",
        label: "Load the vision part",
        hint: "Needed for pictures. Without it, the model takes less memory.",
        only: (m) => m.vision_path !== null,
        options: [
          [true, "Yes"],
          [false, "No"],
        ],
      },
    ],
  },
  {
    title: "Mixture of experts",
    settings: [
      {
        key: "experts_used",
        kind: "number",
        label: "Experts used",
        hint: "Changing this makes answers worse in most cases.",
        min: 1,
        max: (m) => m.experts,
        auto: (m) => String(m.experts_used),
        only: hasExperts,
      },
      {
        key: "cpu_expert_layers",
        kind: "number",
        label: "Layers with experts on CPU",
        hint: "Saves graphics memory.",
        min: 0,
        max: (m) => m.layers,
        auto: "0",
        only: hasExperts,
      },
      {
        key: "expert_cache_mib",
        kind: "number",
        label: "Expert cache",
        min: 0,
        unit: "MB",
        auto: "0",
        only: hasExperts,
      },
    ],
  },
  {
    title: "Thinking and more",
    settings: [
      {
        key: "thinking_budget",
        kind: "number",
        label: "Thinking limit",
        min: 0,
        unit: "tokens",
        auto: "No limit",
        only: (m) => Object.keys(m.thinking.levels).length > 0,
      },
      {
        key: "thinking_budget_message",
        kind: "text",
        label: "Message at the limit",
        placeholder: () => "None",
        only: (m) => Object.keys(m.thinking.levels).length > 0,
      },
      { key: "seed", kind: "number", label: "Seed", hint: "The same seed gives the same answer.", min: 0, auto: "Random" },
      { key: "rope_base", kind: "number", label: "RoPE base", min: 0, auto: "Standard" },
      { key: "rope_scale", kind: "number", label: "RoPE scale", min: 0, step: 0.05, auto: "Standard" },
    ],
  },
];

/** The settings that make sense for a model, without empty groups. */
export function groupsFor(model: LibraryItem): SettingGroup[] {
  return SETTING_GROUPS.map((group) => ({
    ...group,
    settings: group.settings.filter((s) => s.only?.(model) ?? true),
  })).filter((group) => group.settings.length > 0);
}

export function countSettings(model: LibraryItem): number {
  // The template and the arguments are edited in windows of their own
  return groupsFor(model).reduce((sum, group) => sum + group.settings.length, 2);
}
