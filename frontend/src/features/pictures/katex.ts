/** The parts that draw formulas, fetched only when an answer has one. */
import { useEffect, useState } from "react";
import type { Options } from "react-markdown";

export interface Formulas {
  remark: NonNullable<Options["remarkPlugins"]>;
  rehype: NonNullable<Options["rehypePlugins"]>;
  fits: (tex: string) => boolean;
}

let loaded: Formulas | null = null;
let loading: Promise<Formulas> | null = null;

async function load(): Promise<Formulas> {
  const [math, rehype, katex] = await Promise.all([
    import("remark-math"),
    import("rehype-katex"),
    import("katex"),
    import("katex/dist/katex.min.css"),
  ]);
  const options = { trust: false, strict: "ignore", maxSize: 40, maxExpand: 200 } as const;
  loaded = {
    remark: [math.default],
    rehype: [[rehype.default, options]],
    fits: (tex) => {
      try {
        katex.default.renderToString(tex, { ...options, throwOnError: true });
        return true;
      } catch {
        return false;
      }
    },
  };
  return loaded;
}

export function useFormulas(wanted: boolean): Formulas | null {
  const [ready, setReady] = useState(loaded);
  useEffect(() => {
    if (!wanted || ready) return;
    let mounted = true;
    loading ??= load();
    void loading.then((parts) => mounted && setReady(parts));
    return () => {
      mounted = false;
    };
  }, [wanted, ready]);
  return wanted ? ready : null;
}
