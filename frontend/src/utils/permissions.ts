import type { TerminalMode } from "../api/client";

/** What the model may do in Code mode, from the usual choice to the rarest. */
export const PERMISSIONS: { id: TerminalMode; label: string; hint: string }[] = [
  {
    id: "advanced",
    label: "Ask before edits",
    hint: "Shows every change first. Only reading and tests run by themselves.",
  },
  {
    id: "accept_edits",
    label: "Accept edits",
    hint: "Changes files in this project and runs its tests without asking. Other commands still ask.",
  },
  {
    id: "bypass",
    label: "Full access",
    hint: "Runs every command and extra tool without asking, also ones that reach your other files. Only for projects you trust.",
  },
  {
    id: "basic",
    label: "Only read and test",
    hint: "Cannot change files or use extra tools. It describes what it would do.",
  },
];

/** True for every mode, so it is said once and not in each hint. */
export const ALWAYS_SAFE = "Commands that could destroy your system are always blocked.";
