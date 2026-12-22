import type { SkillDocument } from "../../api/client";

/** A skill while it is being written. */
export interface SkillDraft {
  name: string;
  description: string;
  /** Words and phrases, separated by commas */
  triggers: string;
  procedure: string;
  mode: SkillDocument["mode"];
  scope: "workspace" | "global";
  /** Only a new skill can still get a name */
  isNew: boolean;
  /** A new skill, or the first own version of another one: it can be for one project or for all */
  placeOpen: boolean;
  /** The built-in skill it replaces. It stays the choice for the same messages */
  standard?: boolean;
}

/** Chats belong to no project, so a skill for Chat is only found there when it is for all projects. */
const placeFor = (mode: SkillDocument["mode"]) => (mode === "code" ? "workspace" : "global");

export const emptyDraft = (mode: SkillDocument["mode"]): SkillDraft => ({
  name: "",
  description: "",
  triggers: "",
  procedure: "",
  mode,
  scope: placeFor(mode),
  isNew: true,
  placeOpen: true,
});

const isOwn = (skill: SkillDocument) => skill.source !== "builtin" && !skill.read_only;

export const draftFrom = (skill: SkillDocument): SkillDraft => ({
  name: skill.name,
  description: skill.description ?? "",
  triggers: (skill.triggers ?? []).join(", "),
  procedure: skill.procedure,
  mode: skill.mode,
  scope: isOwn(skill) ? (skill.source === "global" ? "global" : "workspace") : placeFor(skill.mode),
  isNew: false,
  placeOpen: !isOwn(skill),
  standard: (skill.examples ?? []).length > 0,
});

/** Read what the model has written so far, also while the end is still missing. */
export function readDraft(text: string): Pick<SkillDraft, "name" | "description" | "triggers" | "procedure"> {
  const [, head = "", , body = ""] =
    text.match(/^\s*(?:```\w*\s*\n)?---[ \t]*\n([\s\S]*?)(\n---[ \t]*(?:\n([\s\S]*))?)?$/) ?? [];
  const fact = (key: string) =>
    (head.match(new RegExp(`^${key}:[ \\t]*(.*)$`, "m"))?.[1] ?? "").trim().replace(/^["'[]+|["'\]]+$/g, "");
  return {
    name: fact("name").toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^-+|-+$/g, ""),
    description: fact("description"),
    triggers: fact("triggers"),
    procedure: (head ? body : text).replace(/\n```\s*$/, "").trim(),
  };
}

export const triggerList = (text: string): string[] =>
  text.split(/[,\n]/).map((t) => t.trim()).filter(Boolean);
