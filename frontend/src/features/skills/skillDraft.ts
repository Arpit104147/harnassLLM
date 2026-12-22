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
  /** Only a new skill can still get a name and a place */
  isNew: boolean;
  /** The built-in skill it replaces. It stays the choice for the same messages */
  standard?: boolean;
}

export const emptyDraft = (mode: SkillDocument["mode"]): SkillDraft => ({
  name: "",
  description: "",
  triggers: "",
  procedure: "",
  mode,
  scope: "workspace",
  isNew: true,
});

export const draftFrom = (skill: SkillDocument): SkillDraft => ({
  name: skill.name,
  description: skill.description ?? "",
  triggers: (skill.triggers ?? []).join(", "),
  procedure: skill.procedure,
  mode: skill.mode,
  scope: skill.source === "global" ? "global" : "workspace",
  isNew: false,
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
