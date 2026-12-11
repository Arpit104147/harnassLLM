import type { LoadedModelInfo, ReasoningMode } from "../api/client";

export interface DialectBadgeInfo {
  label: string;
  ramHint: string;
  reasoningUiMode: "slider" | "toggle";
  reasoningLevels: string[];
  defaultReasoningLevel: string;
  supportsPreserveThinking: boolean;
}

const DIALECT_META: Record<string, DialectBadgeInfo> = {
  gemma4: {
    label: "gemma4",
    ramHint: "~15.6 GB",
    reasoningUiMode: "toggle",
    reasoningLevels: ["off", "on"],
    defaultReasoningLevel: "off",
    supportsPreserveThinking: true,
  },
  inkling_loop: {
    label: "inkling2",
    ramHint: "~18.5 GB",
    reasoningUiMode: "slider",
    reasoningLevels: ["off", "low", "medium", "high", "xhigh", "max"],
    defaultReasoningLevel: "low",
    supportsPreserveThinking: true,
  },
  k2_horizon: {
    label: "k2-mova",
    ramHint: "~22.4 GB",
    reasoningUiMode: "slider",
    reasoningLevels: ["low", "medium", "high"],
    defaultReasoningLevel: "low",
    supportsPreserveThinking: true,
  },
  qwen_moe: {
    label: "qwen3.5",
    ramHint: "~22.6 GB",
    reasoningUiMode: "slider",
    reasoningLevels: ["off", "low", "medium", "high", "xhigh"],
    defaultReasoningLevel: "low",
    supportsPreserveThinking: true,
  },
  qwen4_hybrid: {
    label: "qwen4",
    ramHint: "~36.5 GB",
    reasoningUiMode: "slider",
    reasoningLevels: ["off", "low", "medium", "high", "xhigh"],
    defaultReasoningLevel: "low",
    supportsPreserveThinking: true,
  },
  generic_openai: {
    label: "openai",
    ramHint: "local",
    reasoningUiMode: "toggle",
    reasoningLevels: ["off", "on"],
    defaultReasoningLevel: "off",
    supportsPreserveThinking: true,
  },
};

export function detectDialectFromModelId(modelId: string | undefined): string {
  const lower = (modelId ?? "").toLowerCase();
  if (lower.includes("gemma-4") || lower.includes("gemma4")) return "gemma4";
  if (lower.includes("k2-horizon") || lower.includes("mova") || lower.includes("ifm/")) {
    return "k2_horizon";
  }
  if (lower.includes("qwen4") || lower.includes("qwen-4")) return "qwen4_hybrid";
  if (lower.includes("ornith") || lower.includes("qwen35") || lower.includes("qwen3.5")) {
    return "qwen_moe";
  }
  if (lower.includes("inkling")) return "inkling_loop";
  return "generic_openai";
}

export function getDialectMeta(dialect: string | undefined): DialectBadgeInfo {
  return DIALECT_META[dialect ?? "generic_openai"] ?? DIALECT_META.generic_openai;
}

export function stripModelInstanceSuffix(modelId: string): string {
  return modelId.trim().replace(/(?::[^/]+|@[^/]+)$/, "");
}

function normalizeCrossProviderModelKey(modelId: string): string {
  const withoutSuffix = stripModelInstanceSuffix(modelId.toLowerCase());
  const baseName = withoutSuffix.split("/").pop() ?? withoutSuffix;
  return baseName.replace(/-gguf$/, "");
}

function pickBestCandidate(candidates: LoadedModelInfo[]): LoadedModelInfo | null {
  if (candidates.length === 0) return null;
  return (
    candidates.find((m) => m.is_loaded && m.context_length != null) ??
    candidates.find((m) => m.is_loaded) ??
    candidates.find((m) => m.context_length != null) ??
    candidates[0]
  );
}

export function pickPreferredModel(models: LoadedModelInfo[]): LoadedModelInfo | null {
  if (!models || models.length === 0) return null;
  return pickBestCandidate(models);
}

export function findMatchingModel(
  models: LoadedModelInfo[],
  modelId: string | undefined,
): LoadedModelInfo | null {
  if (!modelId || models.length === 0) return null;
  const trimmed = modelId.trim();
  const exactMatches = models.filter((m) => m.model_id === trimmed);
  if (exactMatches.length > 0) {
    return pickBestCandidate(exactMatches);
  }

  const low = trimmed.toLowerCase();
  const ciMatches = models.filter((m) => m.model_id.toLowerCase() === low);
  if (ciMatches.length > 0) {
    return pickBestCandidate(ciMatches);
  }

  const strippedLow = stripModelInstanceSuffix(low);
  const baseMatches = models.filter(
    (m) => stripModelInstanceSuffix(m.model_id.toLowerCase()) === strippedLow,
  );
  if (baseMatches.length > 0) {
    return pickBestCandidate(baseMatches);
  }

  const canonical = normalizeCrossProviderModelKey(trimmed);
  if (canonical) {
    const crossMatches = models.filter(
      (m) => normalizeCrossProviderModelKey(m.model_id) === canonical,
    );
    if (crossMatches.length > 0) {
      return pickBestCandidate(crossMatches);
    }
  }

  return null;
}

export function getModelCapabilities(
  modelId: string | undefined,
  loadedInfo?: LoadedModelInfo | null,
): DialectBadgeInfo & { dialect: string; capabilitySource: "api" | "profile" } {
  const dialect = loadedInfo?.dialect ?? detectDialectFromModelId(modelId);
  const fallback = getDialectMeta(dialect);
  const apiLevels =
    loadedInfo?.capability_source === "api" &&
    Array.isArray(loadedInfo.reasoning_levels) &&
    loadedInfo.reasoning_levels.length > 0
      ? loadedInfo.reasoning_levels
      : null;
  const fromApi = Boolean(apiLevels && loadedInfo);
  return {
    dialect,
    label: fallback.label,
    ramHint:
      typeof loadedInfo?.approx_ram_gb === "number" && loadedInfo.approx_ram_gb > 0
        ? `~${loadedInfo.approx_ram_gb} GB`
        : fallback.ramHint,
    capabilitySource: fromApi ? "api" : "profile",
    reasoningUiMode:
      fromApi && loadedInfo?.reasoning_ui_mode
        ? loadedInfo.reasoning_ui_mode
        : fallback.reasoningUiMode,
    reasoningLevels: apiLevels ?? fallback.reasoningLevels,
    defaultReasoningLevel:
      fromApi && loadedInfo?.default_reasoning_level
        ? loadedInfo.default_reasoning_level
        : fallback.defaultReasoningLevel,
    supportsPreserveThinking:
      loadedInfo?.supports_preserve_thinking ?? fallback.supportsPreserveThinking,
  };
}

export function resolveEffectiveReasoningLevel(
  levels: string[],
  storedLevel: string | undefined,
  reasoningMode: ReasoningMode | undefined,
  defaultLevel: string,
): string {
  const clean = (storedLevel ?? "").trim().toLowerCase();
  if (!clean) {
    if (reasoningMode === "think") {
      return levels.includes("high") ? "high" : levels[levels.length - 1];
    }
    return levels.includes(defaultLevel) ? defaultLevel : levels[0];
  }
  if (levels.includes(clean)) return clean;
  if (clean === "off" || clean === "none") {
    return levels.includes("off") ? "off" : levels[0];
  }
  if (clean === "on") {
    return levels.includes("high") ? "high" : levels[levels.length - 1];
  }
  if (clean === "xhigh" || clean === "max") {
    return levels.includes("xhigh") ? "xhigh" : levels[levels.length - 1];
  }
  if (levels.includes("on")) return "on";
  return levels.includes(defaultLevel) ? defaultLevel : levels[0];
}

export function formatContextLen(ctx: number | null | undefined): string {
  if (!ctx || ctx <= 0) return "ctx ?";
  if (ctx >= 1024 && ctx % 1024 === 0) return `${ctx / 1024}k ctx`;
  return `${Math.round(ctx / 1000)}k ctx`;
}

export function isIgpuCtxWarning(ctx: number | null | undefined): boolean {
  return Boolean(ctx && ctx > 32768);
}

export const RECOMMENDED_LOCAL_MODELS = [
  "google/gemma-4-26b-a4b-qat",
  "unsloth/inkling-2-mini",
  "ornith-ai/ornith-1.5-35b-a3b",
  "IFM/k2-horizon-mova-36b-a4b",
  "qwen/qwen4-35b-a3b",
] as const;
