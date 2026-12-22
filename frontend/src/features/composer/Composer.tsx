import { type ReactNode, type RefObject, useEffect, useRef, useState } from "react";
import { ArrowUp, BookOpen, FileText, Globe, Image as ImageIcon, Plus, Square, X } from "lucide-react";
import type { SkillDocument, SkillTry, TerminalMode } from "../../api/client";
import type { AppMode } from "../../state/useHarness";

export interface SendOptions {
  files?: File[];
  planMode?: boolean;
  /** A skill by name, or "none" to send the message without one */
  skill?: string;
}
type SkillMatch = SkillTry["matches"][number];

/** What was typed but not sent yet, and the last text that was put in from outside */
export interface Unsent {
  text: string;
  draftId: number;
}

interface SlashCommand {
  cmd: string;
  desc: string;
  modes: AppMode[];
  /** Waits for text after the command instead of running at once */
  takesText?: boolean;
}

export const SLASH_COMMANDS: SlashCommand[] = [
  { cmd: "/plan", desc: "Make a plan first, then wait for your OK", modes: ["code"], takesText: true },
  { cmd: "/checkpoint", desc: "Archive the finished task and start light", modes: ["code"] },
  { cmd: "/graph", desc: "Rebuild the project map and show it", modes: ["code"] },
  { cmd: "/web", desc: "Turn web search on or off", modes: ["chat", "code"] },
  { cmd: "/compress", desc: "Archive older messages to save space", modes: ["chat", "code"] },
  { cmd: "/export", desc: "Save this conversation as a Markdown file", modes: ["chat", "code"] },
  { cmd: "/clear", desc: "Start a new conversation", modes: ["chat", "code"] },
  { cmd: "/skills", desc: "See, change and add skills", modes: ["chat", "code"] },
];

const TERMINAL_MODES: [TerminalMode, string][] = [
  ["advanced", "Ask before changes"],
  ["basic", "Only read and test"],
  ["bypass", "Full access"],
];

/** Find the skill that fits while a message is being written. */
function useFittingSkill(
  text: string,
  find: (text: string, signal: AbortSignal) => Promise<SkillMatch | null>,
): SkillMatch | null {
  const [fits, setFits] = useState<SkillMatch | null>(null);
  useEffect(() => {
    if (text.trim().length < 4 || text.startsWith("/")) {
      setFits(null);
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void find(text, controller.signal)
        .then(setFits)
        .catch(() => {});
    }, 250);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [text, find]);
  return fits;
}

export function Composer({
  mode,
  busy,
  placeholder,
  modelMenu,
  webEnabled,
  terminalMode,
  canSeeImages,
  draft,
  unsent,
  skills,
  onFindSkill,
  onFindFiles,
  onToggleWeb,
  onChangeTerminalMode,
  onSend,
  onStop,
  onSlash,
}: {
  mode: AppMode;
  busy: boolean;
  placeholder: string;
  modelMenu: ReactNode;
  webEnabled: boolean;
  terminalMode: TerminalMode;
  /** null when the engine does not say */
  canSeeImages: boolean | null;
  /** Text put in from outside, such as a suggestion */
  draft: { id: number; text: string } | null;
  /** Kept by the app, because the message box is gone while another page is open */
  unsent: RefObject<Unsent>;
  skills: SkillDocument[];
  onFindSkill: (text: string, signal: AbortSignal) => Promise<SkillMatch | null>;
  onFindFiles: (query: string) => Promise<string[]>;
  onToggleWeb: () => void;
  onChangeTerminalMode: (mode: TerminalMode) => void;
  onSend: (text: string, opts: SendOptions) => void;
  onStop: () => void;
  onSlash: (cmd: string, arg: string) => void;
}) {
  const [text, setText] = useState(() => unsent.current.text);
  const [files, setFiles] = useState<File[]>([]);
  const [slashClosed, setSlashClosed] = useState(false);
  const [found, setFound] = useState<string[]>([]);
  const [at, setAt] = useState<[number, number] | null>(null);
  const [dragging, setDragging] = useState(false);
  /** What the user decided about the skill: a name, "none", or null for the one that fits */
  const [skillChoice, setSkillChoice] = useState<string | null>(null);
  const fits = useFittingSkill(text, onFindSkill);
  const areaRef = useRef<HTMLTextAreaElement | null>(null);
  const pickerRef = useRef<HTMLInputElement | null>(null);

  const slashOpen = !slashClosed && text.startsWith("/") && !/\s/.test(text);
  const typed = text.slice(1).toLowerCase();
  const usable = skills.filter((s) => s.mode === "any" || s.mode === mode);
  const slashMatches = slashOpen
    ? [
        ...SLASH_COMMANDS.filter((c) => c.modes.includes(mode) && c.cmd.startsWith(`/${typed}`)),
        ...usable
          .filter((s) => s.name.startsWith(typed) || (typed.length > 1 && s.name.includes(typed)))
          .map((s) => ({ cmd: `/${s.name}`, desc: s.description ?? "", skill: s.name })),
      ]
    : [];
  const skillShown = skillChoice === "none" ? null : (skillChoice ?? fits?.name ?? null);
  const canSend = !busy && (text.trim().length > 0 || files.length > 0);
  const hasPicture = files.some((f) => f.type.startsWith("image/"));

  // A skill for Code does not work in Chat, and the other way round
  useEffect(() => setSkillChoice(null), [mode]);

  useEffect(() => {
    if (!draft || draft.id === unsent.current.draftId) return;
    unsent.current.draftId = draft.id;
    setText(draft.text);
    setAt(null);
    areaRef.current?.focus();
  }, [draft, unsent]);
  useEffect(() => {
    unsent.current.text = text;
  }, [text, unsent]);

  useEffect(() => {
    const el = areaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(220, Math.max(28, el.scrollHeight))}px`;
  }, [text]);

  const change = (value: string) => {
    setText(value);
    setSlashClosed(false);
    if (!value && skillChoice === "none") setSkillChoice(null);
    const match = mode === "code" ? value.match(/(?:^|\s)@(\S*)$/) : null;
    if (!match) {
      setAt(null);
      setFound([]);
      return;
    }
    setAt([value.length - match[1].length - 1, value.length]);
    void onFindFiles(match[1])
      .then((list) => setFound(list.slice(0, 8)))
      .catch(() => setFound([]));
  };

  const insertFile = (path: string) => {
    if (!at) return;
    setText(`${text.slice(0, at[0])}@${path} ${text.slice(at[1])}`);
    setAt(null);
    setFound([]);
    areaRef.current?.focus();
  };

  const pickCommand = (command: SlashCommand | { cmd: string; skill: string }) => {
    if ("skill" in command) {
      setText("");
      setSkillChoice(command.skill);
      areaRef.current?.focus();
    } else if (command.takesText) {
      setText(`${command.cmd} `);
      areaRef.current?.focus();
    } else {
      setText("");
      onSlash(command.cmd, "");
    }
  };

  const send = () => {
    if (!canSend) return;
    const value = text.trim().replace(/^\/skill\s+(?=\S)/i, "/");
    const [, cmd, rest = ""] = value.match(/^(\/[a-z0-9_-]+)(?:\s+([\s\S]*))?$/i) ?? [];
    const known = SLASH_COMMANDS.find((c) => c.cmd === cmd?.toLowerCase() && c.modes.includes(mode));
    const named = usable.find((s) => `/${s.name}` === cmd?.toLowerCase());
    if (known && !(known.cmd === "/plan" && rest)) {
      setText("");
      onSlash(known.cmd, rest);
      return;
    }
    if (named && !rest) {
      pickCommand({ cmd, skill: named.name });
      return;
    }
    if (known) onSend(rest, { files, planMode: true });
    else if (named) onSend(rest, { files, skill: named.name });
    else onSend(value, { files, ...(skillChoice && { skill: skillChoice }) });
    setText("");
    setSkillChoice(null);
    setFiles([]);
    setAt(null);
  };

  const addFiles = (list: FileList | null | undefined) => {
    if (list?.length) setFiles((prev) => [...prev, ...list].slice(0, 20));
  };

  return (
    <div
      className={`composer ${dragging ? "dragging" : ""}`}
      onDragOver={(e) => {
        if (!e.dataTransfer.types.includes("Files")) return;
        e.preventDefault();
        setDragging(true);
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={(e) => {
        e.preventDefault();
        setDragging(false);
        addFiles(e.dataTransfer.files);
      }}
    >
      {slashMatches.length > 0 && (
        <div className="menu composer-menu" role="listbox" aria-label="Commands">
          {slashMatches.map((c) => (
            <button key={"skill" in c ? `skill ${c.cmd}` : c.cmd} type="button" className="menu-item" onClick={() => pickCommand(c)}>
              <span className="menu-label">{c.cmd}</span>
              <span className="menu-hint">{c.desc}</span>
            </button>
          ))}
        </div>
      )}
      {at && found.length > 0 && (
        <div className="menu composer-menu" role="listbox" aria-label="Files in this project">
          {found.map((path) => (
            <button key={path} type="button" className="menu-item" onClick={() => insertFile(path)}>
              <span className="menu-label">@{path}</span>
            </button>
          ))}
        </div>
      )}

      {files.length > 0 && (
        <div className="attachments">
          {files.map((file, idx) => (
            <span key={`${file.name}_${idx}`} className="file-chip">
              {file.type.startsWith("image/") ? <ImageIcon size={14} /> : <FileText size={14} />}
              {file.name}
              <button
                type="button"
                aria-label={`Remove ${file.name}`}
                onClick={() => setFiles((prev) => prev.filter((_, i) => i !== idx))}
              >
                <X size={13} />
              </button>
            </span>
          ))}
        </div>
      )}
      {hasPicture && canSeeImages === false && (
        <p className="composer-warning">This model cannot see pictures. Choose one that can.</p>
      )}

      <textarea
        ref={areaRef}
        rows={1}
        placeholder={placeholder}
        aria-label="Message"
        value={text}
        onChange={(e) => change(e.target.value)}
        onPaste={(e) => {
          if (e.clipboardData.files.length) {
            e.preventDefault();
            addFiles(e.clipboardData.files);
          }
        }}
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            if (at || slashMatches.length > 0) {
              e.preventDefault();
              e.stopPropagation();
              setAt(null);
              setSlashClosed(true);
            }
          } else if (e.key === "Tab" && !e.shiftKey && (found.length > 0 || slashMatches.length > 0)) {
            e.preventDefault();
            if (at && found.length > 0) insertFile(found[0]);
            else pickCommand(slashMatches[0]);
          } else if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            // "/fast" is the start of a name and no message
            if (slashMatches.length > 0 && !slashMatches.some((c) => c.cmd === text.toLowerCase())) {
              pickCommand(slashMatches[0]);
            } else send();
          }
        }}
      />

      <div className="composer-row">
        <input
          ref={pickerRef}
          type="file"
          multiple
          hidden
          aria-label="Add files"
          onChange={(e) => {
            addFiles(e.target.files);
            e.target.value = "";
          }}
        />
        <button
          type="button"
          className="chip icon-only"
          aria-label="Add pictures or text files"
          title="Add pictures or text files"
          onClick={() => pickerRef.current?.click()}
        >
          <Plus size={16} />
        </button>
        {mode === "code" && (
          <select
            className={`chip ${terminalMode === "bypass" ? "careful" : ""}`}
            aria-label="Permissions"
            title="What the model may do without asking"
            value={terminalMode}
            onChange={(e) => onChangeTerminalMode(e.target.value as TerminalMode)}
          >
            {TERMINAL_MODES.map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        )}
        <button
          type="button"
          className={`chip ${webEnabled ? "on" : ""}`}
          aria-pressed={webEnabled}
          title={webEnabled ? "Web search is on" : "Web search is off"}
          onClick={onToggleWeb}
        >
          <Globe size={14} />
          <span>Web</span>
        </button>
        {skillShown && (
          <span
            className="chip skill-chip"
            title={
              skillChoice
                ? "You chose this skill for your next message"
                : `This skill fits: ${fits?.reasons.join(", ")}. It adds ${fits?.tokens} tokens.`
            }
          >
            <BookOpen size={14} />
            <span>{skillShown}</span>
            <button
              type="button"
              aria-label={`Send without the skill ${skillShown}`}
              onClick={() => setSkillChoice("none")}
            >
              <X size={13} />
            </button>
          </span>
        )}
        <span className="grow" />
        {modelMenu}
        {busy ? (
          <button type="button" className="send-button" aria-label="Stop" title="Stop (Esc)" onClick={onStop}>
            <Square size={13} fill="currentColor" />
          </button>
        ) : (
          <button
            type="button"
            className="send-button"
            aria-label="Send"
            title="Send (Enter)"
            disabled={!canSend}
            onClick={send}
          >
            <ArrowUp size={17} />
          </button>
        )}
      </div>
    </div>
  );
}
