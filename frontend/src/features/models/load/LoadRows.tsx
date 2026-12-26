import { useEffect, useRef, useState } from "react";
import { ChevronRight, Trash2 } from "lucide-react";
import type { ArgumentOverride, LibraryItem, LoadSettings, ModelSettingsResponse } from "../../../api/client";
import { Select, type Option } from "../../../components/Select";
import { ArgumentTable } from "./ArgumentTable";
import { doubling, even, NumberField, Row, SliderSetting, Switch, TextField } from "./controls";

/** What the app uses for a model whose settings say nothing, as the engine does */
const CONTEXT = 16_384;
const NEEDS_HELPER = new Set(["dspark", "dflash", "draft"]);

const LOAD_MODES: Option<LoadSettings["load_mode"]>[] = [
  ["auto", "Auto"],
  ["none", "Read into memory"],
  ["mmap", "Memory-map (mmap)"],
  ["mlock", "Read and lock (mlock)"],
  ["mmap+mlock", "Memory-map and lock (mmap + mlock)"],
  ["dio", "Direct I/O"],
];
const AUTO_ON_OFF: Option<LoadSettings["lazy_mode"]>[] = [
  ["auto", "Auto"],
  ["on", "On"],
  ["off", "Off"],
];
const SPECULATION: Option<LoadSettings["speculation"]>[] = [
  ["auto", "Auto (MTP if supported, else off)"],
  ["engram", "App Engram (code & edits)"],
  ["mtp", "MTP, built into the model"],
  ["dspark", "DSpark, with a helper model"],
  ["dflash", "DFlash, with a helper model"],
  ["ngram", "Ngram, this chat only"],
  ["mtp+ngram", "MTP and Ngram"],
  ["draft", "Smaller model as helper"],
  ["off", "Off"],
];
const CACHE_TYPES: Option<NonNullable<LoadSettings["cache_type_k"]>>[] = [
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

export interface LoadRowsProps {
  model: LibraryItem;
  load: LoadSettings;
  standard: LoadSettings;
  plan: ModelSettingsResponse;
  /** Shows the rows that few people need */
  advanced: boolean;
  /** Choices for the engine, which differ from computer to computer */
  engines: Option<string>[];
  /** Models that could guess ahead for this one */
  helpers: Option<string>[];
  onChange: (patch: Partial<LoadSettings>) => void;
  onTemplate: () => void;
  onReadArguments: (text: string) => Promise<ArgumentOverride[]>;
}

/** Every load setting of a model, one below the other, in the order people look for them. */
export function LoadRows(props: LoadRowsProps) {
  const { model, load, standard, advanced, engines, helpers, onChange } = props;
  // Which field gets the typing: the one whose tick was just set
  const [ticked, setTicked] = useState("");
  const longest = model.context_length || CONTEXT;
  const thinks = Object.keys(model.thinking.levels).length > 0;

  /** What every row knows: whether it differs from the standard, and the way back */
  const row = (...keys: (keyof LoadSettings)[]) => ({
    setting: keys[0],
    changed: keys.some((key) => load[key] !== standard[key]),
    onReset: () => onChange(Object.fromEntries(keys.map((key) => [key, standard[key]]))),
  });
  const set = <K extends keyof LoadSettings>(key: K, value: LoadSettings[K]) =>
    onChange({ [key]: value } as Partial<LoadSettings>);
  const tick = (key: keyof LoadSettings, start: number | string) => ({
    on: load[key] !== null,
    set: (on: boolean) => {
      setTicked(on ? key : "");
      onChange({ [key]: on ? start : null });
    },
  });
  const word = (text: string) => <span className="lw-word">{text}</span>;

  const number = (
    key: keyof LoadSettings,
    name: string,
    help: string,
    value: number,
    { min = 1, max, unit = 1 }: { min?: number; max?: number; unit?: number } = {},
    experimental = false,
  ) => (
    <Row
      {...row(key)}
      name={name}
      help={help}
      experimental={experimental}
      right={
        <NumberField
          label={name}
          value={(load[key] as number | null) ?? value}
          min={min}
          max={max}
          decimals={unit < 1}
          onChange={(next) => onChange({ [key]: next })}
        />
      }
    />
  );
  /** A setting that is left to the engine until its tick is set */
  const optional = (
    key: "rope_base" | "rope_scale" | "seed" | "thinking_budget",
    name: string,
    help: string,
    start: number,
    otherwise = "Auto",
    decimals = false,
  ) => (
    <Row
      {...row(key)}
      name={name}
      help={help}
      tick={tick(key, start)}
      right={
        load[key] === null ? (
          word(otherwise)
        ) : (
          <NumberField
            label={name}
            value={load[key]}
            min={0}
            decimals={decimals}
            focus={ticked === key}
            onChange={(next) => set(key, next)}
          />
        )
      }
    />
  );
  const cache = (key: "cache_type_k" | "cache_type_v", name: string, help: string) => (
    <Row
      {...row(key)}
      name={name}
      help={help}
      experimental
      tick={tick(key, "f16")}
      right={
        load[key] && <Select label={name} value={load[key]} options={CACHE_TYPES} onChange={(v) => set(key, v)} />
      }
    />
  );

  const layers = model.layers;
  const threads = Math.max(props.plan.threads, load.cpu_threads ?? 1);
  const context = load.context_length ?? Math.min(CONTEXT, longest);
  const gpu = load.gpu_layers === "auto" ? null : load.gpu_layers === "all" ? layers : load.gpu_layers;

  return (
    <>
      <div className="lw-row" data-setting="file">
        <div className="lw-line">
          <span className="lw-name">Model file</span>
        </div>
        <div className="lw-file">
          <span title={model.path}>{model.name}</span>
          {model.quantization && <span className="lw-pill">{model.quantization}</span>}
          <span className="lw-pill">GGUF</span>
        </div>
      </div>

      <Row {...row("api_name")} name="API Identifier" text="The name other programs use to ask for this model.">
        <TextField
          label="API Identifier"
          value={load.api_name}
          standard={model.id}
          onChange={(v) => set("api_name", v)}
        />
      </Row>

      <Row
        {...row("unload_after_minutes")}
        name="Auto Unload If Idle (TTL)"
        tick={tick("unload_after_minutes", standard.unload_after_minutes ?? 30)}
        text="Frees the memory after this long without a question. The next one loads the model again."
        right={
          load.unload_after_minutes !== null && (
            <span className="lw-unit">
              <NumberField
                label="Minutes until it unloads"
                value={load.unload_after_minutes}
                min={1}
                max={10_080}
                focus={ticked === "unload_after_minutes"}
                onChange={(v) => set("unload_after_minutes", v)}
              />
              min
            </span>
          )
        }
      />

      <SliderSetting
        label="Context Length"
        value={context}
        knob={context}
        min={256}
        max={longest}
        unit=" tokens"
        scale={doubling(Math.min(1024, longest), longest, longest > 1024 ? 1024 : 1)}
        text={
          <>
            Model supports up to <span className="lw-pill">{longest}</span> tokens
          </>
        }
        row={{
          ...row("context_length"),
          help: "How much text the model can keep in mind. More needs more memory. --ctx-size",
        }}
        onChange={(v) => set("context_length", v)}
      />

      {layers > 0 && (
        <SliderSetting
          label="GPU Offload"
          value={gpu}
          knob={layers}
          min={0}
          max={layers}
          unit=" layers"
          scale={even(0, layers)}
          row={{
            ...row("gpu_layers"),
            help: "How many layers run on the graphics chip. Auto picks what fits. --n-gpu-layers",
          }}
          onChange={(v) => set("gpu_layers", v === null ? "auto" : v >= layers ? "all" : v)}
        />
      )}

      <SliderSetting
        label="CPU Thread Pool Size"
        value={load.cpu_threads}
        knob={Math.round((1 + threads) / 2)}
        unset
        min={1}
        max={threads}
        scale={even(1, threads)}
        unit=" threads"
        text={
          load.cpu_threads === 1 && threads >= 4
            ? "Using 1 CPU thread can slow down prompt reading and token handling; Auto or about half your cores is usually faster."
            : undefined
        }
        row={{
          ...row("cpu_threads"),
          help: "How many processor threads do the work. Auto leaves it to the engine. --threads",
        }}
        onChange={(v) => set("cpu_threads", v)}
      />

      {advanced && (
        <>
          {number("batch_size", "Evaluation Batch Size", "How many tokens are read in one go. --batch-size", 2048, {
            max: 65_536,
          })}
          {number("ubatch_size", "Physical Batch Size", "How many tokens the chip works on at once. --ubatch-size", 512, {
            max: 65_536,
          })}
          {number(
            "parallel",
            "Max Concurrent Predictions",
            "How many answers can be written at the same time. They share the context. --parallel",
            1,
            { max: 64 },
            true,
          )}
          <Row
            {...row("unified_cache")}
            name="Unified KV Cache"
            help="One shared memory of the chat for all answers written at once. --kv-unified"
            experimental
            right={
              <Switch label="Unified KV Cache" on={load.unified_cache ?? false} onChange={(v) => set("unified_cache", v)} />
            }
          />
          {number(
            "context_checkpoints",
            "Context Checkpoints",
            "Saved points to go back to, so that less has to be read again. --ctx-checkpoints",
            32,
            { min: 0, max: 1024 },
          )}
          {thinks && (
            <>
              {optional(
                "thinking_budget",
                "Reasoning Budget",
                "The most tokens a model may think before it answers. --reasoning-budget",
                4096,
                "No limit",
              )}
              <Row
                {...row("thinking_budget_message")}
                name="Reasoning Budget Message"
                help="Told to the model when its thinking is used up. --reasoning-budget-message"
              >
                <TextField
                  label="Reasoning Budget Message"
                  value={load.thinking_budget_message}
                  placeholder="Enter text here"
                  onChange={(v) => set("thinking_budget_message", v)}
                />
              </Row>
            </>
          )}
          {optional(
            "rope_base",
            "RoPE Frequency Base",
            "How the model counts positions in a text. Leave it alone unless its maker says otherwise. --rope-freq-base",
            10_000,
            "Auto",
            true,
          )}
          {optional(
            "rope_scale",
            "RoPE Frequency Scale",
            "Stretches the positions, for longer texts than the model learned. --rope-freq-scale",
            1,
            "Auto",
            true,
          )}
          <Row
            {...row("cache_on_gpu")}
            name="Offload KV Cache to GPU Memory"
            help="Keeps the memory of the chat on the graphics chip, which is faster. --kv-offload"
            right={
              <Switch
                label="Offload KV Cache to GPU Memory"
                on={load.cache_on_gpu ?? true}
                onChange={(v) => set("cache_on_gpu", v)}
              />
            }
          />
          <Row
            {...row("load_mode")}
            name="Model Load Mode"
            help="How the file gets into memory. Memory-map reads from the disk when it must. --load-mode"
            right={
              <Select label="Model Load Mode" value={load.load_mode} options={LOAD_MODES} onChange={(v) => set("load_mode", v)} />
            }
          />
          <Row
            {...row("lazy_mode")}
            name="On-Demand Tensor Loading"
            right={
              <Select
                label="On-Demand Tensor Loading"
                value={load.lazy_mode}
                options={AUTO_ON_OFF}
                onChange={(v) => set("lazy_mode", v)}
              />
            }
          />
          {optional("seed", "Seed", "The same seed gives the same answer to the same question. --seed", 42, "Random Seed")}
          {model.experts > 0 && (
            <>
              <SliderSetting
                label="Number of Experts"
                value={load.experts_used ?? model.experts_used}
                knob={model.experts_used}
                min={1}
                max={model.experts}
                scale={even(1, model.experts)}
                row={{
                  ...row("experts_used"),
                  help: "How many experts work on each word. A change mostly makes answers worse. --override-kv",
                }}
                onChange={(v) => set("experts_used", v === model.experts_used ? null : v)}
              />
              <SliderSetting
                label="Number of layers for which to force MoE weights onto CPU"
                value={load.cpu_expert_layers ?? 0}
                knob={0}
                min={0}
                max={layers}
                scale={even(0, layers)}
                row={{
                  ...row("cpu_expert_layers"),
                  experimental: true,
                  help: "Keeps the experts of these layers in normal memory, which saves graphics memory. --n-cpu-moe",
                }}
                onChange={(v) => set("cpu_expert_layers", v || null)}
              />
              {number(
                "expert_cache_mib",
                "MoE Expert Cache (MiB)",
                "Graphics memory that keeps experts in use close by. 0 is off. --moe-cache-mib",
                0,
                { min: 0 },
                true,
              )}
            </>
          )}
          <Row
            {...row("speculation", "draft_model")}
            name="Speculative Decoding"
            help="Guesses repeated text to speed up code edits and tool calls. Auto uses built-in MTP when available and stays off otherwise, because n-gram guessing can slow down free-form chat and cannot be toggled off per request in llama-server. --spec-type"
            text={
              load.speculation === "engram" || load.speculation === "ngram"
                ? "Best for repetitive code edits and structured tool output; can slow down free-form chat."
                : undefined
            }
            right={
              <Select label="Speculative Decoding" value={load.speculation} options={SPECULATION} onChange={(v) => set("speculation", v)} />
            }
          >
            {NEEDS_HELPER.has(load.speculation) && (
              <div className="lw-line">
                <span className="lw-name muted">Helper model</span>
                <span className="grow" />
                <Select
                  label="Helper model"
                  value={load.draft_model}
                  options={[["", "Choose one"], ...helpers]}
                  onChange={(v) => set("draft_model", v)}
                />
              </div>
            )}
          </Row>
          <Row
            {...row("chat_template")}
            name="Chat Template"
            help="How messages are put together for the model. --chat-template-file"
            right={
              <button type="button" className="lw-go" aria-label="Open the chat template" onClick={props.onTemplate}>
                <ChevronRight size={16} />
              </button>
            }
          />
          <Row
            {...row("flash_attention")}
            name="Flash Attention"
            help="A faster way to look back over the text, which also needs less memory. --flash-attn"
            right={
              <Select
                label="Flash Attention"
                value={load.flash_attention}
                options={AUTO_ON_OFF}
                onChange={(v) => set("flash_attention", v)}
              />
            }
          />
          {cache("cache_type_k", "K Cache Quantization Type", "How finely the keys of the chat memory are kept. --cache-type-k")}
          {cache("cache_type_v", "V Cache Quantization Type", "How finely the values of the chat memory are kept. --cache-type-v")}
          {model.vision_path && (
            <Row
              {...row("use_vision")}
              name="Vision Part"
              help="Needed for pictures. Without it the model takes less memory. --mmproj"
              right={<Switch label="Vision Part" on={load.use_vision} onChange={(v) => set("use_vision", v)} />}
            />
          )}
          <Row
            {...row("engine")}
            name="Engine"
            help="The llama.cpp build that runs this model."
            right={
              <Select label="Engine" value={load.engine} options={[["", "Standard"], ...engines]} onChange={(v) => set("engine", v)} />
            }
          />
          <Overrides key={model.id} {...props} />
        </>
      )}
    </>
  );
}

/** The switch that opens the table of arguments. Switched off, nothing of it reaches the engine. */
function Overrides({ load, plan, onChange, onReadArguments }: LoadRowsProps) {
  const own = load.arguments;
  const [open, setOpen] = useState(own.length > 0);
  // What was there when it was switched off, so that switching it on again brings it back
  const kept = useRef<ArgumentOverride[]>([]);
  useEffect(() => {
    if (own.length > 0) setOpen(true);
  }, [own.length]);
  const name = "llama.cpp Arguments Override";
  const clear = () => {
    onChange({ arguments: [] });
    setOpen(false);
  };
  return (
    <div className={`lw-row lw-overrides ${own.length ? "changed" : ""}`} data-setting="arguments">
      <div className="lw-line">
        <span className="lw-name">{name}</span>
        {own.length > 0 && <span className="changed-dot" role="img" aria-label="Changed" title="Changed" />}
        <span className="grow" />
        {own.length > 0 && (
          <button
            type="button"
            className="lw-reset"
            aria-label="Remove all overrides"
            title="Remove all overrides"
            onClick={() => {
              kept.current = [];
              clear();
            }}
          >
            <Trash2 size={14} />
          </button>
        )}
        <Switch
          label={name}
          on={open}
          onChange={(on) => {
            if (!on) {
              kept.current = own;
              clear();
              return;
            }
            setOpen(true);
            if (kept.current.length) onChange({ arguments: kept.current });
          }}
        />
      </div>
      {open && (
        <ArgumentTable own={own} plan={plan} onChange={(args) => onChange({ arguments: args })} onRead={onReadArguments} />
      )}
    </div>
  );
}
