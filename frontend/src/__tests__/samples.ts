import type { Job, JobTask, SkillDocument } from "../api/client";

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

/** A task of a long job as the server describes it. */
export function aTask(id: string, extra: Partial<JobTask> = {}): JobTask {
  return {
    id, title: `Task ${id}`, details: "", status: "open", result: "", check: "", tries: 0, save_point: null,
    started_at: extra.save_point ? "2026-12-23T09:00:00Z" : null, ended_at: null, depends_on: [], blocked_reason: "",
    ...extra,
  };
}

export function aJob(extra: Partial<Job> = {}): Job {
  return {
    id: "j1", session_id: "s1", goal: "Better notes", status: "ready", tasks: [], check_command: "", note: "", most_tries: 3,
    can_undo: false, free_order: false, worked_seconds: 0, created_at: "2026-12-23T09:00:00Z", updated_at: "2026-12-23T10:00:00Z", ...extra,
  };
}
