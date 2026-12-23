import type { SkillDocument } from "../../api/client";

/** The title of a skill. One without a title shows its name as words: `my-notes` as "My notes". */
export function skillTitle(name: string, skills: SkillDocument[]): string {
  const title = skills.find((s) => s.name === name)?.title;
  if (title) return title;
  const words = name.replace(/[-_]+/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** The title, and small beside it what one types to choose the skill. */
export function SkillName({ name, skills }: { name: string; skills: SkillDocument[] }) {
  return (
    <>
      {skillTitle(name, skills)} <small className="skill-command">/{name}</small>
    </>
  );
}
