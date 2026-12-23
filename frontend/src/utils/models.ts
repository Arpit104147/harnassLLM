import type { LoadedModelInfo, ReasoningMode, TelemetryEventData } from "../api/client";

function withoutInstance(id: string): string {
  return id.trim().replace(/(?::[^/]+|@[^/]+)$/, "");
}

/** Name without publisher, instance number and file ending, to compare across servers. */
function bareName(id: string): string {
  const name = withoutInstance(id.toLowerCase());
  return (name.split("/").pop() ?? name).replace(/-gguf$/, "");
}

/** Choose the model that is most ready to answer. */
export function pickPreferredModel(models: LoadedModelInfo[]): LoadedModelInfo | null {
  return (
    models.find((m) => m.is_loaded && m.context_length != null) ??
    models.find((m) => m.is_loaded) ??
    models.find((m) => m.context_length != null) ??
    models[0] ??
    null
  );
}

/** Find a model by ID. The same model has slightly different IDs on different servers. */
export function findMatchingModel(
  models: LoadedModelInfo[],
  id: string | undefined,
): LoadedModelInfo | null {
  if (!id) return null;
  for (const same of [(x: string) => x.trim(), (x: string) => x.trim().toLowerCase(), (x: string) => withoutInstance(x.toLowerCase()), bareName]) {
    const wanted = same(id);
    const found = models.filter((m) => wanted && same(m.model_id) === wanted);
    if (found.length > 0) return pickPreferredModel(found);
  }
  return null;
}

/** The level a model will use for a stored choice. The server follows the same rules. */
export function currentEffort(
  model: LoadedModelInfo,
  stored: string,
  mode: ReasoningMode,
): string {
  const levels = model.reasoning_levels ?? [];
  const standard = model.default_reasoning_level ?? "";
  const highest = levels.includes("high") ? "high" : levels[levels.length - 1];
  if (!stored) return mode === "think" ? highest : standard;
  if (levels.includes(stored)) return stored;
  if (stored === "off" || stored === "none") return levels[0];
  if (stored === "on") return highest;
  if (stored === "xhigh" || stored === "max") {
    return levels.includes("xhigh") ? "xhigh" : levels[levels.length - 1];
  }
  return levels.includes("on") ? "on" : standard;
}

/** Short context size: 16384 becomes "16k". */
export function formatContext(tokens: number): string {
  return tokens >= 1000 ? `${Math.round(tokens / (tokens % 1024 === 0 ? 1024 : 1000))}k` : `${tokens}`;
}

/** How full the conversation is, measured against the point where the app shortens it. */
export function contextUse(t: TelemetryEventData | null): {
  used: number;
  limit: number;
  percent: number;
} {
  const used = t?.hot_tokens_estimate ?? 0;
  const limit = Math.min(t?.soft_token_cap || 10_000, t?.engine_context_length || Infinity);
  return { used, limit, percent: Math.min(100, Math.round((used / limit) * 100)) };
}

/**
 * What a name such as `Q4_K_M` means, after the bits kept for each number of the model. The fewer
 * there are, the smaller the file and the more gets lost. Empty for a name that does not say it.
 */
export function compressionWords(label: string): string {
  const found = label.match(/(?:^|[-_. ])(?:I?Q|TQ|BF|FP|F)(\d+)/i);
  if (!found) return "";
  const bits = Number(found[1]);
  if (bits <= 2) return "smallest";
  if (bits === 3) return "small";
  if (bits === 4) return "balanced";
  if (bits <= 6) return "better quality";
  if (bits === 8) return "nearly the original";
  return "original quality";
}
