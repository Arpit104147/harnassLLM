import type { SkillDocument } from "../api/client";

/** A skill as the server describes it. */
export function aSkill(name: string, extra: Partial<SkillDocument> = {}): SkillDocument {
  return {
    name,
    title: "",
    description: `About ${name}`,
    procedure: "1. Do it.",
    raw_markdown: "1. Do it.",
    path: `/skills/${name}/SKILL.md`,
    source: "builtin",
    group: "Fix",
    mode: "code",
    changes: true,
    triggers: ["one!", "two words"],
    examples: [],
    tokens: 60,
    enabled: true,
    read_only: false,
    ...extra,
  };
}
