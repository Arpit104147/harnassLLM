import type { CloudSpending, CloudService, LoadedModelInfo } from "../api/client";

/** Names in front of a key, as in `export GEMINI_API_KEY=…`, that differ from the id of the service */
const ALIASES: Record<string, string> = {
  GEMINI: "google", GOOGLE: "google", HF: "huggingface", HUGGING: "huggingface", KIMI: "moonshot", ZHIPU: "zai", GLM: "zai",
  Z: "zai", DASHSCOPE: "qwen", ALIBABA: "qwen", CO: "cohere", CLAUDE: "anthropic", GROK: "xai",
};
const ZAI = /^[0-9a-f]{32}\.\w{8,}$/;

/** The key without what people copy along with it. */
export function bareKey(pasted: string): string {
  return pasted
    .trim()
    .replace(/^(?:export\s+)?[A-Z][A-Z0-9_]*\s*=\s*/, "")
    .replace(/^(?:authorization:\s*)?bearer\s+/i, "")
    .trim()
    .replace(/^["'`]+|["'`]+$/g, "");
}

/**
 * Which services a key can belong to, told by its beginning or by the name of its variable. This happens here and
 * asks nobody: a key must never be tried at a company it is not for.
 */
export function whoseKey(pasted: string, services: CloudService[]): CloudService[] {
  const variable = pasted.trim().match(/^(?:export\s+)?([A-Z][A-Z0-9_]*)\s*=/)?.[1];
  const word = variable?.split("_")[0] ?? "";
  const named = services.filter((s) => s.id === (ALIASES[word] ?? word.toLowerCase()));
  if (named.length > 0) return named;
  const key = bareKey(pasted);
  if (key.length < 8) return [];
  if (ZAI.test(key)) return services.filter((s) => s.id === "zai");
  const fit = (s: CloudService) => Math.max(0, ...s.starts.filter((start) => key.startsWith(start)).map((start) => start.length));
  const best = Math.max(0, ...services.map(fit));
  return best === 0 ? [] : services.filter((s) => fit(s) === best);
}

const SIGNS: Record<string, string> = { INR: "₹", USD: "$", EUR: "€", CNY: "¥" };

/**
 * What was spent, such as "₹0.39", or "₹0.39 + $1.20" with services in two countries. Empty when it is nothing,
 * unless `currency` says in which one to write the zero.
 */
export function costWords(spent: CloudSpending | undefined, currency?: string): string {
  const sums = Object.entries(spent?.costs ?? {}).filter(([, sum]) => sum > 0);
  if (sums.length === 0) return currency ? `${SIGNS[currency] ?? `${currency} `}0` : "";
  return sums
    .map(([name, sum]) => {
      const sign = SIGNS[name] ?? `${name} `;
      if (sum < 0.01) return `under ${sign}0.01`;
      return sign + (sum < 100 ? sum.toFixed(2) : Math.round(sum).toLocaleString("en"));
    })
    .join(" + ");
}

/** What a million tokens cost to read and to write, such as "₹14 / ₹55". */
export function priceWords(model: Pick<LoadedModelInfo, "price">): string {
  if (!model.price) return "";
  const { currency, read, write } = model.price;
  const sign = SIGNS[currency] ?? `${currency} `;
  const words = (n: number) => (n === 0 ? "0" : n < 1 ? n.toFixed(2) : n.toFixed(n % 1 ? 1 : 0));
  return read + write === 0 ? "free" : `${sign}${words(read)} / ${sign}${words(write)}`;
}
