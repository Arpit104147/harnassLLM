import type { Harness } from "../../state/useHarness";
import { workspaceDisplayName } from "../../utils/workspace";
import { Switch } from "../models/load/controls";
import type { PageProps } from "./draft";
import { SettingRow } from "./SettingRow";

export type Prompts = { project_rules: string; project_brief: string };

const TEXTS = [
  ["project_brief", "About this project", "PROJECT_BRIEF.md", 4, "A shop website with a FastAPI server and a React page."],
  ["project_rules", "Rules the model must follow", "PROJECT_RULES.md", 5, "Run the tests after every change. Never touch the migrations folder."],
] as const;

export function ProjectPage({
  draft,
  set,
  h,
  prompts,
  onPrompts,
}: PageProps & { h: Harness; prompts: Prompts; onPrompts: (next: Prompts) => void }) {
  const own = h.projectPrompts?.notes_file ? h.projectPrompts : null;
  const usesNotes = own !== null && !draft.ignored_notes.includes(own.workspace_root);
  const label = `Let the model read ${own?.notes_file}`;
  return (
    <>
      <p className="hint">
        For <strong>{workspaceDisplayName(h.project)}</strong> only. Code mode adds these to the prompt, so short
        texts keep answers fast.
      </p>
      {!h.projectPrompts && (
        <p className="hint" role="status">
          Reading the texts of this project.
        </p>
      )}
      {TEXTS.map(([key, name, file, rows, example]) => (
        <SettingRow key={key} wide name={name} hint={`Saved as .harness/${file}`}>
          {(id, hintId) => (
            <textarea
              id={id}
              aria-describedby={hintId}
              className="input-line"
              rows={rows}
              placeholder={`For example: ${example}`}
              disabled={!h.projectPrompts}
              value={prompts[key]}
              onChange={(e) => onPrompts({ ...prompts, [key]: e.target.value })}
            />
          )}
        </SettingRow>
      ))}
      {own && (
        <>
          <SettingRow
            name={`The project's own ${own.notes_file}`}
            hint={
              <>
                {usesNotes
                  ? `Every new session starts with this, about ${own.notes_tokens} tokens.`
                  : "The model does not get this."}
                {usesNotes && own.notes_shortened && " The file is longer. The model reads the rest when it needs it."}
                {" It informs the model, but cannot change what the model may do."}
              </>
            }
          >
            <Switch
              label={label}
              on={usesNotes}
              onChange={(on) => {
                const others = draft.ignored_notes.filter((path) => path !== own.workspace_root);
                set({ ignored_notes: on ? others : [...others, own.workspace_root] });
              }}
            />
          </SettingRow>
          <pre className="text-box">{own.notes}</pre>
        </>
      )}
    </>
  );
}
