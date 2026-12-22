import { type ReactNode, useEffect, useRef, useState } from "react";
import { ArrowUp, FileText, Globe, Image as ImageIcon, Plus, Square, X } from "lucide-react";
import type { TerminalMode } from "../../api/client";
import type { AppMode } from "../../state/useHarness";

export interface SendOptions {
  files?: File[];
  planMode?: boolean;
  forcedSkill?: string;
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
  { cmd: "/skill", desc: "Use a certain skill: /skill name task", modes: ["code"], takesText: true },
  { cmd: "/checkpoint", desc: "Archive the finished task and start light", modes: ["code"] },
  { cmd: "/graph", desc: "Rebuild the project map and show it", modes: ["code"] },
  { cmd: "/web", desc: "Turn web search on or off", modes: ["chat", "code"] },
  { cmd: "/compress", desc: "Archive older messages to save space", modes: ["chat", "code"] },
  { cmd: "/export", desc: "Save this conversation as a Markdown file", modes: ["chat", "code"] },
  { cmd: "/clear", desc: "Start a new conversation", modes: ["chat", "code"] },
];

const TERMINAL_MODES: [TerminalMode, string][] = [
  ["advanced", "Ask before changes"],
  ["basic", "Only read and test"],
  ["bypass", "Full access"],
];

export function Composer({
  mode,
  busy,
  placeholder,
  modelMenu,
  webEnabled,
  terminalMode,
  canSeeImages,
  draft,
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
  onFindFiles: (query: string) => Promise<string[]>;
  onToggleWeb: () => void;
  onChangeTerminalMode: (mode: TerminalMode) => void;
  onSend: (text: string, opts: SendOptions) => void;
  onStop: () => void;
  onSlash: (cmd: string, arg: string) => void;
}) {
  const [text, setText] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [slashClosed, setSlashClosed] = useState(false);
  const [found, setFound] = useState<string[]>([]);
  const [at, setAt] = useState<[number, number] | null>(null);
  const [dragging, setDragging] = useState(false);
  const areaRef = useRef<HTMLTextAreaElement | null>(null);
  const pickerRef = useRef<HTMLInputElement | null>(null);

  const slashOpen = !slashClosed && text.startsWith("/") && !/\s/.test(text);
  const slashMatches = slashOpen
    ? SLASH_COMMANDS.filter((c) => c.modes.includes(mode) && c.cmd.startsWith(text.toLowerCase()))
    : [];
  const canSend = !busy && (text.trim().length > 0 || files.length > 0);
  const hasPicture = files.some((f) => f.type.startsWith("image/"));

  useEffect(() => {
    if (!draft) return;
    setText(draft.text);
    setAt(null);
    areaRef.current?.focus();
  }, [draft]);

  useEffect(() => {
    const el = areaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(220, Math.max(28, el.scrollHeight))}px`;
  }, [text]);

  const change = (value: string) => {
    setText(value);
    setSlashClosed(false);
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

  const pickCommand = (command: SlashCommand) => {
    if (command.takesText) {
      setText(`${command.cmd} `);
      areaRef.current?.focus();
    } else {
      setText("");
      onSlash(command.cmd, "");
    }
  };

  const send = () => {
    if (!canSend) return;
    const value = text.trim();
    const [, cmd, rest = ""] = value.match(/^(\/[a-z]+)(?:\s+([\s\S]*))?$/i) ?? [];
    const known = SLASH_COMMANDS.find((c) => c.cmd === cmd?.toLowerCase() && c.modes.includes(mode));
    if (known) {
      const [, skill, task] = rest.match(/^(\S+)\s+([\s\S]+)$/) ?? [];
      if (known.cmd === "/plan" && rest) onSend(rest, { files, planMode: true });
      else if (known.cmd === "/skill" && task) onSend(task, { files, forcedSkill: skill });
      else {
        setText("");
        onSlash(known.cmd, rest);
        return;
      }
    } else {
      onSend(value, { files });
    }
    setText("");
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
            <button key={c.cmd} type="button" className="menu-item" onClick={() => pickCommand(c)}>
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
            send();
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
