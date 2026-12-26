import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { LiveTurn } from "../state/liveTurn";
import { useTurns } from "../state/useTurns";
import {
  getLiveTokenSpeed,
  LIVE_TOK_SPEED_KEY,
  setLiveTokenSpeed,
} from "../utils/appearance";

function makeTurn(chars: number): LiveTurn {
  const now = performance.now();
  return {
    controller: new AbortController(),
    timeline: [],
    answer: {
      kind: "assistant",
      id: "a1",
      parts: [{ kind: "text", text: "x".repeat(chars) }],
      notices: [],
    },
    stage: "writing",
    startedAt: now - 1000,
    stageStartedAt: now - 500,
    firstTokenAt: now - 500,
    writtenChars: chars,
    step: 1,
    permissionPrompt: null,
  };
}

describe("Live token speed setting", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it("defaults to false and persists changes in localStorage", () => {
    expect(getLiveTokenSpeed()).toBe(false);
    setLiveTokenSpeed(true);
    expect(window.localStorage.getItem(LIVE_TOK_SPEED_KEY)).toBe("on");
    expect(getLiveTokenSpeed()).toBe(true);
    setLiveTokenSpeed(false);
    expect(window.localStorage.getItem(LIVE_TOK_SPEED_KEY)).toBe("off");
    expect(getLiveTokenSpeed()).toBe(false);
  });
});

describe("useTurns rAF streaming batching", () => {
  let callbacks: FrameRequestCallback[] = [];
  let nextId = 1;

  beforeEach(() => {
    callbacks = [];
    nextId = 1;
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      callbacks.push(cb);
      return nextId++;
    });
    vi.stubGlobal("cancelAnimationFrame", (id: number) => {
      if (id > 0 && id <= callbacks.length) {
        callbacks[id - 1] = () => {};
      }
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("coalesces multiple batched delta updates into a single animation frame", () => {
    const { result } = renderHook(() => useTurns());
    act(() => {
      result.current.viewChat("c1");
      result.current.showTurn("c1", makeTurn(10));
    });
    expect(result.current.live?.writtenChars).toBe(10);

    act(() => {
      result.current.showTurn("c1", makeTurn(20), true);
      result.current.showTurn("c1", makeTurn(30), true);
      result.current.showTurn("c1", makeTurn(45), true);
    });

    // State waits for the next frame while liveTurns ref already has the latest turn
    expect(callbacks.length).toBe(1);
    expect(result.current.live?.writtenChars).toBe(10);
    expect(result.current.liveTurns.current.get("c1")?.writtenChars).toBe(45);

    act(() => {
      const batch = callbacks.splice(0);
      for (const cb of batch) cb(performance.now());
    });
    expect(result.current.live?.writtenChars).toBe(45);
  });

  it("cancels pending animation frame and flushes cleanly on endTurn", () => {
    const { result } = renderHook(() => useTurns());
    act(() => {
      result.current.viewChat("c1");
      result.current.showTurn("c1", makeTurn(5));
      result.current.showTurn("c1", makeTurn(25), true);
    });
    expect(callbacks.length).toBe(1);

    act(() => {
      result.current.endTurn("c1");
    });
    expect(result.current.live).toBeNull();
    expect(result.current.timeline).toHaveLength(1);
    expect(result.current.timeline[0]?.kind).toBe("assistant");
    if (result.current.timeline[0]?.kind === "assistant") {
      expect(result.current.timeline[0].parts[0]).toEqual({
        kind: "text",
        text: "x".repeat(25),
      });
    }

    // Running the cancelled frame must not resurrect the finished turn
    act(() => {
      const batch = callbacks.splice(0);
      for (const cb of batch) cb(performance.now());
    });
    expect(result.current.live).toBeNull();
  });
});
