/** The last mistakes in this window, for a report. They stay here until the user sends one. */
const kept: string[] = [];
const MOST = 10;

export function noteProblem(where: string, problem: unknown): void {
  const text =
    problem instanceof Error
      ? [`${problem.name}: ${problem.message}`, ...(problem.stack ?? "").split("\n").slice(0, 6)].join("\n")
      : String(problem);
  kept.push(`${new Date().toTimeString().slice(0, 8)} ${where}: ${text}`);
  if (kept.length > MOST) kept.shift();
}

export const problems = (): string[] => [...kept];

/** Notices the mistakes that nothing else catches. */
export function watchForProblems(): void {
  window.addEventListener("error", (e) => noteProblem("Window", e.error ?? e.message));
  window.addEventListener("unhandledrejection", (e) => noteProblem("Window", e.reason));
}

const FORM = "https://github.com/Arpit104147/harnassLLM/issues/new?template=bug_report.yml";

/** The form on GitHub. What is known about the computer is already filled in */
export const problemForm = (system = ""): string =>
  system ? `${FORM}&${new URLSearchParams({ system })}` : FORM;
