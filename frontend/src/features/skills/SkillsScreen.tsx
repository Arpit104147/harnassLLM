import { SkillName, skillTitle } from "./SkillName";
import { useEffect, useRef, useState } from "react";
import { FolderInput, Plus, ShieldCheck, Sparkles } from "lucide-react";
import { type SkillDocument, type SkillTry, pickWorkspaceViaDesktopDialog } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { Field } from "../../components/Field";
import type { Harness } from "../../state/useHarness";
import { workspaceDisplayName } from "../../utils/workspace";
import { MODES, SkillForm, SkillInfo } from "./SkillPanel";
import { type SkillDraft, draftFrom, emptyDraft, readDraft, triggerList } from "./skillDraft";

const GROUPS = [
  "Your own", "Understand", "Plan", "Build", "Change", "Fix", "Check", "Ship", "Data", "Chat", "Long sessions",
];
const place = (group: string) => (GROUPS.indexOf(group) + 1 || GROUPS.length + 1) + group;

function byGroup(skills: SkillDocument[]): [string, SkillDocument[]][] {
  const groups = new Map<string, SkillDocument[]>();
  for (const skill of skills) {
    const group = skill.source === "builtin" ? (skill.group ?? "") : "Your own";
    groups.set(group, [...(groups.get(group) ?? []), skill]);
  }
  return [...groups].sort(([a], [b]) => place(a).localeCompare(place(b), undefined, { numeric: true }));
}

/** Type a message and see which skills it would get. */
function TryBox({ h, onOpen }: { h: Harness; onOpen: (name: string) => void }) {
  const { client, web, project } = h;
  const mode = h.mode === "code" ? "code" : "chat";
  const [text, setText] = useState("");
  const [found, setFound] = useState<SkillTry | null>(null);
  useEffect(() => {
    if (!client || !text.trim()) {
      setFound(null);
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void client
        .trySkills(text, { chatOnly: mode === "chat", web, workspaceRoot: project }, controller.signal)
        .then(setFound)
        .catch(() => {});
    }, 200);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [client, text, mode, web, project, h.skills]);

  return (
    <section className="try-box" aria-label="Try a message">
      <p>
        <strong>Try a message</strong>{" "}
        <span className="muted">
          See which skills it would get in {mode === "chat" ? "Chat" : "Code"}. Nothing is sent to the model.
        </span>
      </p>
      <div className="field-row wrap">
        <input
          className="input-line grow"
          aria-label="Message to try"
          placeholder="plz fix teh login bug"
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
        <span className="field-row" role="status">
          {found && found.chosen.length === 0 && <span className="muted">No skill needed</span>}
          {[...(found?.chosen ?? []), ...(found?.others ?? [])].map((m, idx) => {
            const used = idx < (found?.chosen.length ?? 0);
            return (
              <button
                key={m.name}
                type="button"
                className={`chip ${used ? "on" : ""}`}
                title={`${used ? "Would be used" : "Fits less"}: ${m.reasons.join(", ")}`}
                onClick={() => onOpen(m.name)}
              >
                <SkillName name={m.name} skills={h.skills} />
              </button>
            );
          })}
        </span>
      </div>
    </section>
  );
}

/** The rules that every model gets in every mode. They cannot be switched off, but everybody can read them. */
function AlwaysOn({ h }: { h: Harness }) {
  const [rules, setRules] = useState<{ text: string; tokens: number } | null>(null);
  useEffect(() => {
    void h.client?.constitution().then(setRules).catch(() => {});
  }, [h.client]);
  if (!rules) return null;
  const lines = rules.text.split("\n").filter((line) => /^\d/.test(line));
  return (
    <details className="always-on">
      <summary>
        <ShieldCheck size={15} />
        <strong>Always on: the constitution</strong>
        <span className="muted">
          {lines.length} {lines.length === 1 ? "rule" : "rules"} for every model, in every mode
        </span>
        <span className="grow" />
        <span className="muted skill-cost">{rules.tokens} tokens</span>
      </summary>
      <ol>
        {lines.map((line) => (
          <li key={line}>{line.replace(/^\d+\.\s*/, "")}</li>
        ))}
      </ol>
    </details>
  );
}

function ImportDialog({ onImport, onClose }: { onImport: (path: string) => Promise<void>; onClose: () => void }) {
  const [path, setPath] = useState("");
  const [error, setError] = useState<string | null>(null);
  const run = (from: string) =>
    void onImport(from.trim()).catch((err) => setError(err instanceof Error ? err.message : String(err)));
  return (
    <Dialog title="Import a skill" size="small" onClose={onClose}>
      <form
        className="dialog-body"
        onSubmit={(e) => {
          e.preventDefault();
          run(path);
        }}
      >
        <Field
          label="Folder with a SKILL.md, or a Markdown file"
          hint="It is copied into your own skills. Skills in a project's .claude/skills or .agents/skills folder are found without importing them."
        >
          <input
            className="input-line mono"
            data-focus
            placeholder="/home/you/skills/pdf-forms"
            value={path}
            onChange={(e) => {
              setPath(e.target.value);
              setError(null);
            }}
          />
        </Field>
        {error && (
          <p role="alert" className="error-text">
            {error}
          </p>
        )}
        <div className="field-row">
          <span className="grow" />
          {Boolean(window.__TAURI_INTERNALS__) && (
            <button
              type="button"
              className="btn"
              onClick={() => void pickWorkspaceViaDesktopDialog().then((folder) => folder && run(folder))}
            >
              Choose a folder
            </button>
          )}
          <button type="submit" className="btn primary" disabled={!path.trim()}>
            Import
          </button>
        </div>
      </form>
    </Dialog>
  );
}

/** Skills: what they say, when they are used and what they cost. */
export function SkillsScreen({ h }: { h: Harness }) {
  const { client, skills, project, activeSession, live, refreshSkills, setBanner } = h;
  const mode = h.mode === "code" ? "code" : "chat";
  const [selected, setSelected] = useState<string | null>(null);
  const [draft, setDraft] = useState<SkillDraft | null>(null);
  const [importing, setImporting] = useState(false);
  const [writing, setWriting] = useState(false);
  const shownDraft = useRef(draft);
  shownDraft.current = draft;
  const writer = useRef<AbortController | null>(null);
  useEffect(() => () => writer.current?.abort(), []);

  const shown = useRef<HTMLLIElement | null>(null);
  useEffect(() => {
    // In brackets, because browsers may return a promise here, which React would take for a cleanup
    shown.current?.scrollIntoView?.({ block: "nearest" });
  }, [selected]);

  const skill = skills.find((s) => s.name === selected);
  const used = skills.filter((s) => s.enabled).length;
  const origin = (s: SkillDocument) =>
    s.source === "builtin" ? "Built in" : s.source === "global" ? "All projects" : workspaceDisplayName(project);

  const open = (name: string | null) => {
    writer.current?.abort();
    setDraft(null);
    setSelected(name);
  };
  const change = (work: Promise<unknown> | undefined) =>
    void work?.then(refreshSkills).catch((err) => setBanner(err instanceof Error ? err.message : String(err)));

  const save = async () => {
    if (!client || !draft) return;
    const { name, triggers, description, procedure, mode: worksIn, scope } = draft;
    if (draft.isNew && skills.some((s) => s.name === name.trim())) {
      throw new Error("There is a skill with this name already. Open it to change it.");
    }
    const parts = { description, procedure, mode: worksIn, scope, triggers: triggerList(triggers) };
    const saved = await client.saveSkill(name.trim(), parts, project);
    await refreshSkills();
    if (shownDraft.current === draft) return open(saved.name);
    // Something was typed meanwhile, here or in another form, and stays
    setDraft((now) => (now?.isNew && now.name.trim() === saved.name ? { ...now, isNew: false } : now));
  };

  const writeFromSession = async () => {
    if (!client || !activeSession) return;
    open(null);
    const controller = new AbortController();
    writer.current = controller;
    setDraft(emptyDraft(mode));
    setWriting(true);
    try {
      await client.draftSkill(
        activeSession.id,
        (text) => setDraft((before) => before && { ...before, ...readDraft(text) }),
        controller.signal,
      );
    } catch (err) {
      if (!controller.signal.aborted) {
        setDraft(null);
        setBanner(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setWriting(false);
    }
  };

  return (
    <>
      <header className="topbar">
        <h1>Skills</h1>
        <span className="muted">
          {used} of {skills.length} switched on
        </span>
        <span className="grow" />
        <button type="button" className="btn" onClick={() => setImporting(true)}>
          <FolderInput size={15} />
          Import
        </button>
        <button
          type="button"
          className="btn"
          disabled={!activeSession || live !== null || writing}
          title={activeSession ? `Your model writes it from "${activeSession.title}"` : "Open a conversation first"}
          onClick={() => void writeFromSession()}
        >
          <Sparkles size={15} />
          Make from this {mode === "chat" ? "chat" : "session"}
        </button>
        <button
          type="button"
          className="btn primary"
          onClick={() => {
            open(null);
            setDraft(emptyDraft(mode));
          }}
        >
          <Plus size={15} />
          New skill
        </button>
      </header>
      <div className={`models-layout ${draft || skill ? "with-panel" : ""}`}>
        <div className="skills-scroll">
          <p className="hint">
            Short instructions for the model. The app adds only those that fit your message, so the others cost
            nothing. In Code there can be several, as many as you allow in Settings, General. Type / in the message
            box to choose some yourself.
          </p>
          <AlwaysOn h={h} />
          <TryBox h={h} onOpen={open} />
          {byGroup(skills).map(([group, list]) => (
            <section key={group} aria-label={group}>
              <h2 className="list-label">{group}</h2>
              <ul className="skill-list">
                {list.map((s) => (
                  <li
                    key={s.name}
                    ref={s.name === selected ? shown : undefined}
                    className={`${s.name === selected ? "active" : ""} ${s.enabled ? "" : "is-off"}`}
                  >
                    <button type="button" className="skill-open" onClick={() => open(s.name)}>
                      <strong>
                        <SkillName name={s.name} skills={skills} />
                      </strong>
                      <small>{s.description}</small>
                    </button>
                    {s.source !== "builtin" && <span className="tag">{origin(s)}</span>}
                    {s.mode === "any" && <span className="tag">{MODES.any}</span>}
                    <span className="muted skill-cost">{s.tokens} tokens</span>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={s.enabled}
                      aria-label={`Use ${skillTitle(s.name, skills)}`}
                      className={`switch ${s.enabled ? "on" : ""}`}
                      onClick={() => change(client?.switchSkill(s.name, !s.enabled))}
                    />
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </div>
        {draft ? (
          <SkillForm
            draft={draft}
            writing={writing}
            onChange={setDraft}
            onSave={save}
            onStopWriting={() => writer.current?.abort()}
            onClose={() => open(null)}
          />
        ) : (
          skill && (
            <SkillInfo
              key={skill.name}
              skill={skill}
              origin={origin(skill)}
              onEdit={() => setDraft(draftFrom(skill))}
              onDelete={async () => {
                await client?.deleteSkill(skill.name, project).catch((err) => setBanner(String(err.message ?? err)));
                await refreshSkills();
              }}
              onClose={() => open(null)}
            />
          )
        )}
      </div>
      {importing && (
        <ImportDialog
          onClose={() => setImporting(false)}
          onImport={async (path) => {
            const added = await client?.importSkill(path);
            await refreshSkills();
            setImporting(false);
            if (added) open(added.name);
          }}
        />
      )}
    </>
  );
}
