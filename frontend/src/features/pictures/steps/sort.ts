import type { Step } from "./types";

export type SortMethod = "bubble" | "insertion" | "selection" | "merge" | "quick";

export type SortStep = Step<{
  values: number[];
  /** The places that are being looked at */
  mark: number[];
  /** The places whose number will not move again */
  done: number[];
}>;

export function sortSteps(start: number[], method: SortMethod): SortStep[] {
  const values = [...start];
  const done = new Set<number>();
  const steps: SortStep[] = [];
  const show = (say: string, ...mark: number[]) =>
    steps.push({ values: [...values], mark, done: [...done], say });
  const swap = (i: number, j: number) => {
    [values[i], values[j]] = [values[j], values[i]];
  };
  const all = values.map((_, i) => i);

  show(`Sort these ${values.length} numbers, smallest first.`);
  SORTS[method](values, show, swap, done);
  all.forEach((i) => done.add(i));
  show("Now the numbers are sorted.");
  return steps;
}

type Sort = (
  values: number[],
  show: (say: string, ...mark: number[]) => void,
  swap: (i: number, j: number) => void,
  done: Set<number>,
) => void;

const SORTS: Record<SortMethod, Sort> = {
  bubble(values, show, swap, done) {
    for (let end = values.length - 1; end > 0; end--) {
      let swapped = false;
      for (let i = 0; i < end; i++) {
        const [a, b] = [values[i], values[i + 1]];
        if (a > b) {
          swap(i, i + 1);
          swapped = true;
          show(`${a} is bigger than ${b}, so they swap.`, i, i + 1);
        } else show(`${a} and ${b} are in order, so they stay.`, i, i + 1);
      }
      if (!swapped) return show("Nothing swapped in this round, so all is in order.");
      done.add(end);
      show(`${values[end]} is now in its final place.`, end);
    }
  },

  insertion(values, show, swap) {
    for (let next = 1; next < values.length; next++) {
      const value = values[next];
      show(`Take ${value} and move it left to its place.`, next);
      let i = next;
      for (; i > 0 && values[i - 1] > value; i--) {
        const bigger = values[i - 1];
        swap(i - 1, i);
        show(`${bigger} is bigger than ${value}, so ${value} moves left.`, i - 1, i);
      }
      show(i > 0 ? `${values[i - 1]} is not bigger, so ${value} stays here.` : `${value} is at the front.`, i);
    }
  },

  selection(values, show, swap, done) {
    for (let place = 0; place < values.length - 1; place++) {
      let least = place;
      show(`Look for the smallest number from place ${place + 1} on.`, place);
      for (let i = place + 1; i < values.length; i++) {
        if (values[i] < values[least]) {
          least = i;
          show(`${values[i]} is the smallest so far.`, i);
        }
      }
      const value = values[least];
      swap(place, least);
      done.add(place);
      show(`${value} is the smallest, so it goes to place ${place + 1}.`, place, least);
    }
  },

  merge(values, show) {
    const sort = (from: number, to: number) => {
      if (to - from < 2) return;
      let middle = Math.floor((from + to) / 2);
      sort(from, middle);
      sort(middle, to);
      const part = () => values.slice(from, to).map((_, i) => from + i);
      show(`Merge ${values.slice(from, middle).join(", ")} with ${values.slice(middle, to).join(", ")}.`, ...part());
      // In place: the next of the right half moves in front of what is left of the left half
      for (let left = from, right = middle; left < middle && right < to; left++) {
        if (values[right] < values[left]) {
          const [value] = values.splice(right, 1);
          values.splice(left, 0, value);
          show(`${value} is smaller than ${values[left + 1]}, so it goes in front.`, left);
          middle++;
          right++;
        } else show(`${values[left]} comes next.`, left);
      }
      show(`This part is sorted: ${values.slice(from, to).join(", ")}.`, ...part());
    };
    sort(0, values.length);
  },

  quick(values, show, swap, done) {
    const sort = (from: number, to: number) => {
      if (from > to) return;
      if (from === to) {
        done.add(from);
        return show(`${values[from]} is alone, so it is in its place.`, from);
      }
      const pivot = values[to];
      let small = from;
      show(`Take ${pivot} as the pivot. Smaller numbers go to its left.`, to);
      for (let i = from; i < to; i++) {
        const value = values[i];
        if (value < pivot) {
          swap(small, i);
          show(`${value} is smaller than ${pivot}, so it goes to the left part.`, small, to);
          small++;
        } else show(`${value} is not smaller than ${pivot}, so it stays.`, i, to);
      }
      swap(small, to);
      done.add(small);
      show(`${pivot} goes between the two parts. This is its final place.`, small);
      sort(from, small - 1);
      sort(small + 1, to);
    };
    sort(0, values.length - 1);
  },
};
