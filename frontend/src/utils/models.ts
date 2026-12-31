import type { LoadedModelInfo, ReasoningMode, SessionInfo, TelemetryEventData } from "../api/client";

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
  // A cloud ID includes the service. Two services may use the same name for different capacities.
  if (id.startsWith("cloud/")) return models.find((m) => m.model_id === id) ?? null;
  const local = models.filter((m) => !m.model_id.startsWith("cloud/"));
  for (const same of [(x: string) => x.trim(), (x: string) => x.trim().toLowerCase(), (x: string) => withoutInstance(x.toLowerCase()), bareName]) {
    const wanted = same(id);
    const found = local.filter((m) => wanted && same(m.model_id) === wanted);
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
  if (stored === "auto") return "auto";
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
  if (tokens >= 1_000_000) return `${Math.round(tokens / 100_000) / 10}M`;
  return tokens >= 1000 ? `${Math.round(tokens / (tokens % 1024 === 0 ? 1024 : 1000))}k` : `${tokens}`;
}

/** What a model can hold, in tokens: as it runs now, or as it would be loaded. Zero when nobody says it. */
export function contextOf(model: Partial<LoadedModelInfo> | null | undefined): number {
  return model?.context_length || model?.planned_context_length || 0;
}

/**
 * What the person set as the limit for chats with this model, or the standard. Models at a service have one of their
 * own, because reading again costs little at most of them. The same rule as `chat_limits` in the backend.
 */
export function ownLimit(
  settings: { soft_token_cap: number; online_token_cap?: number } | null | undefined,
  model: Partial<LoadedModelInfo> | null | undefined,
  session?: SessionInfo | null,
): number {
  const usual = settings?.soft_token_cap ?? 10_000;
  const online = model?.service || model?.model_id?.startsWith("cloud/") ||
    (!model && (session?.online_context_length || session?.active_model_id?.startsWith("cloud/")));
  return online ? settings?.online_token_cap || Math.max(usual, model?.long_chat ?? 0) : usual;
}

/**
 * From how many tokens on a chat is shortened. The same sum as `chat_limits` in the backend: the limit of the
 * person counts, but a quarter of what the model can hold stays free for the answer.
 */
export function chatLimit(own: number, context: number): number {
  return context > 512 ? Math.min(own, Math.floor((context * 3) / 4)) : own;
}

/**
 * How short a long chat gets. The standard fits the standard limit of 10,000 tokens, and a larger chat keeps the
 * same share: from 100,000 down to 2,800 would throw nearly everything away. What somebody chose belongs to the
 * limit for this computer (`usual`), and online models keep the same share of theirs.
 */
export function shortenTo(longFrom: number, floor: number, usual = longFrom): number {
  const wanted = floor === 2_800 ? Math.max(floor, Math.floor(longFrom * 0.28)) : Math.floor((floor * longFrom) / usual);
  return Math.min(wanted, Math.floor((longFrom * 2) / 3));
}

/** How full the conversation is, measured against the point where the app shortens it. */
export function contextUse(
  t: TelemetryEventData | null,
  limit: number,
): {
  used: number;
  limit: number;
  percent: number;
} {
  const used = t?.hot_tokens_estimate ?? 0;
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
