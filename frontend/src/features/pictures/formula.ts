/** Read a formula such as `a*x^2 + 1` without running any code. */

export type Formula = (values: Record<string, number>) => number;

const FUNCTIONS: Record<string, (v: number) => number> = {
  sin: Math.sin,
  cos: Math.cos,
  tan: Math.tan,
  sqrt: Math.sqrt,
  abs: Math.abs,
  ln: Math.log,
  log: Math.log10,
  exp: Math.exp,
};
const CONSTANTS: Record<string, number> = { pi: Math.PI, e: Math.E };
export const VARIABLES = ["x", "a", "b", "c"];

const TOKEN_RE = /\s*(?:(\d+(?:\.\d+)?|\.\d+)|(sqrt|sin|cos|tan|abs|log|ln|exp|pi|[xabce])|(\*\*|[-+*/^()]))/y;

export function parseFormula(source: string): { run: Formula; uses: string[] } | null {
  const text = source
    .toLowerCase()
    .replace(/−/g, "-")
    .replace(/×|·/g, "*")
    .replace(/²/g, "^2")
    .replace(/³/g, "^3")
    .replace(/π/g, "pi")
    .trim();
  if (!text || text.length > 200) return null;
  const tokens: string[] = [];
  TOKEN_RE.lastIndex = 0;
  while (TOKEN_RE.lastIndex < text.length) {
    const found = TOKEN_RE.exec(text);
    if (!found) return null;
    tokens.push(found[1] ?? found[2] ?? found[3]);
  }

  const uses = new Set<string>();
  let at = 0;
  const take = (token: string) => tokens[at] === token && ++at > 0;

  function sum(): Formula {
    let left = product();
    for (;;) {
      const a = left;
      if (take("+")) {
        const b = product();
        left = (v) => a(v) + b(v);
      } else if (take("-")) {
        const b = product();
        left = (v) => a(v) - b(v);
      } else return left;
    }
  }

  function product(): Formula {
    let left = signed();
    for (;;) {
      const a = left;
      if (take("*")) {
        const b = signed();
        left = (v) => a(v) * b(v);
      } else if (take("/")) {
        const b = signed();
        left = (v) => a(v) / b(v);
      } else if (at < tokens.length && !["+", "-", ")", "^", "**"].includes(tokens[at])) {
        const b = power(); // 2x means 2 times x
        left = (v) => a(v) * b(v);
      } else return left;
    }
  }

  function signed(): Formula {
    if (take("-")) {
      const inner = signed();
      return (v) => -inner(v);
    }
    if (take("+")) return signed();
    return power();
  }

  function power(): Formula {
    const base = atom();
    if (!take("^") && !take("**")) return base;
    const exponent = signed();
    return (v) => base(v) ** exponent(v);
  }

  function bracket(): Formula {
    if (!take("(")) throw new Error("bracket");
    const inner = sum();
    if (!take(")")) throw new Error("bracket");
    return inner;
  }

  function atom(): Formula {
    const token = tokens[at];
    if (token === "(") return bracket();
    at++;
    if (token === undefined) throw new Error("end");
    if (Object.hasOwn(FUNCTIONS, token)) {
      const fn = FUNCTIONS[token];
      const inner = bracket();
      return (v) => fn(inner(v));
    }
    if (VARIABLES.includes(token)) {
      uses.add(token);
      return (v) => v[token];
    }
    const value = Object.hasOwn(CONSTANTS, token) ? CONSTANTS[token] : Number(token);
    if (Number.isNaN(value)) throw new Error("unknown");
    return () => value;
  }

  try {
    const run = sum();
    return at === tokens.length ? { run, uses: [...uses] } : null;
  } catch {
    return null;
  }
}
