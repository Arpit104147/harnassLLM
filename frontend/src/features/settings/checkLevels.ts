/** How carefully the app checks finished work, apart from how long the model thinks */
export type CheckLevel = "fast" | "balanced" | "deep" | "extreme";

export const CHECK_LEVELS: { id: CheckLevel; label: string; hint: string }[] = [
  { id: "fast", label: "Fast", hint: "Syntax and build checks and the tests that fit. No second review." },
  { id: "balanced", label: "Balanced", hint: "Tests, a check against your task and a second look. The standard." },
  {
    id: "deep",
    label: "Deep",
    hint: "Also tests that try to break it, the page in a browser, a review of the structure, and speed.",
  },
  {
    id: "extreme",
    label: "Extreme",
    hint: "Several rounds of review and repair, many edge cases and tests with generated inputs. Slow.",
  },
];

export const AUTO_HINT =
  "Fast for questions and small changes, Deep for risky ones. With an online model, the app only suggests more.";
