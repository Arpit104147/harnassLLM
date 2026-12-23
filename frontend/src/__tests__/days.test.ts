import { describe, expect, it } from "vitest";
import type { TimelineEntry } from "../state/timeline";
import { dayLines } from "../utils/days";

const now = new Date(2026, 11, 23, 15, 0);
/** A question asked at this local time */
const at = (id: string, ...time: [number, number, number, number, number]): TimelineEntry => ({
  kind: "user",
  id,
  text: "Hello",
  attachments: [],
  createdAt: new Date(...time).toISOString(),
});

describe("date lines in a conversation", () => {
  it("stands above the first message of each day, with the year when it is another", () => {
    const lines = dayLines(
      [
        at("a", 2025, 11, 31, 23, 59),
        at("b", 2026, 11, 11, 0, 1),
        at("c", 2026, 11, 11, 22, 0),
        at("d", 2026, 11, 23, 9, 0),
      ],
      now,
    );
    expect([...lines]).toEqual([
      ["a", "31 December 2025"],
      ["b", "11 December"],
      ["d", "23 December"],
    ]);
  });

  it("writes nothing in a conversation that is only from today", () => {
    expect(dayLines([at("a", 2026, 11, 23, 0, 0), at("b", 2026, 11, 23, 14, 0)], now).size).toBe(0);
  });
});
