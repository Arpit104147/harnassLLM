export interface DialectBadgeInfo {
  label: string;
  ramHint: string;
}

const DIALECT_META: Record<string, DialectBadgeInfo> = {
  gemma4: { label: "gemma4", ramHint: "~15.6 GB" },
  inkling_loop: { label: "inkling2", ramHint: "~18.5 GB" },
  k2_horizon: { label: "k2-mova", ramHint: "~22.4 GB" },
  qwen_moe: { label: "qwen3.5", ramHint: "~22.6 GB" },
  qwen4_hybrid: { label: "qwen4", ramHint: "~36.5 GB" },
  generic_openai: { label: "openai", ramHint: "local" },
};

export function getDialectMeta(dialect: string | undefined): DialectBadgeInfo {
  return DIALECT_META[dialect ?? "generic_openai"] ?? DIALECT_META.generic_openai;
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
