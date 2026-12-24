/** Round numbers for the marks of an axis, about `count` of them between `from` and `to`. */
export function ticks(from: number, to: number, count = 5): number[] {
  const rough = (to - from) / count || 1;
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = power * ([1, 2, 5, 10].find((m) => m * power >= rough) ?? 10);
  const found = [];
  for (let i = Math.ceil(from / step); i * step <= to + step / 1e6; i++) found.push(Number((i * step).toPrecision(12)));
  return found;
}

export const short = (value: number) =>
  Math.abs(value) >= 1e5 || (value !== 0 && Math.abs(value) < 1e-3) ? value.toExponential(0) : String(Number(value.toPrecision(4)));
