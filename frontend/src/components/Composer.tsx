import { useEffect, useRef, useState } from "react";
import { Command, CornerDownLeft, Square } from "lucide-react";
import type { ReasoningMode, SkillDocument, TerminalMode } from "../api/client";
import type { ChatPhase } from "../state/chatFsm";
import { canSubmitPrompt, isTurnActive } from "../state/chatFsm";

export const SLASH_COMMANDS = [
  { cmd: "/plan", desc: "Force plan-task checklist for next task" },
  { cmd: "/checkpoint", desc: "Archive finished subtask & reset hot context (~1.5k)" },
  { cmd: "/compress", desc: "Archive oldest turns now (rollover to ~2.8k)" },
  { cmd: "/web", desc: "Toggle Web Search ON / OFF" },
  { cmd: "/graph", desc: "Rebuild Graphify AST & open Repo Map tab" },
  { cmd: "/skill", desc: "Force a specific .md skill: /skill <name> <prompt>" },
  { cmd: "/clear", desc: "Start a fresh session in current workspace" },
  { cmd: "/export", desc: "Export full lossless Markdown transcript" },
] as const;

interface ComposerProps {
  phase: ChatPhase;
  reasoningMode: ReasoningMode;
  webEnabled: boolean;
  terminalMode: TerminalMode;
  skills: SkillDocument[];
  onFetchWorkspaceFiles: (q: string) => Promise<string[]>;
  onChangeReasoningMode: (mode: ReasoningMode) => void;
  onToggleWeb: () => void;
  onChangeTerminalMode: (mode: TerminalMode) => void;
  onSendMessage: (
    text: string,
    opts?: { planMode?: boolean; forcedSkill?: string },
  ) => void;
  onSlashAction: (cmd: string, arg: string) => void;
  onStopStream: () => void;
  onOpenPalette: () => void;
}

export function Composer({
  phase,
  reasoningMode,
  webEnabled,
  terminalMode,
  skills,
  onFetchWorkspaceFiles,
  onChangeReasoningMode,
  onToggleWeb,
  onChangeTerminalMode,
  onSendMessage,
  onSlashAction,
  onStopStream,
  onOpenPalette,
}: ComposerProps) {
  const [text, setText] = useState("");
  const [fileSuggestions, setFileSuggestions] = useState<string[]>([]);
  const [atTokenRange, setAtTokenRange] = useState<[number, number] | null>(
    null,
  );
  const taRef = useRef<HTMLTextAreaElement | null>(null);

  const activeTurn = isTurnActive(phase);
  const canSend = canSubmitPrompt(phase) && Boolean(text.trim());

  const showSlashMenu =
    text.startsWith("/") && !text.includes(" ") && !atTokenRange;
  const slashMatches = showSlashMenu
    ? SLASH_COMMANDS.filter((item) =>
        item.cmd.startsWith(text.trim().toLowerCase()),
      )
    : [];

  useEffect(() => {
    const el = taRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(180, Math.max(44, el.scrollHeight))}px`;
  }, [text]);

  const handleTextChange = (val: string) => {
    setText(val);
    const match = val.match(/(?:^|\s)@([^\s]*)$/);
    if (match) {
      const start = val.length - match[1].length - 1;
      setAtTokenRange([start, val.length]);
      void onFetchWorkspaceFiles(match[1]).then((files) =>
        setFileSuggestions(files.slice(0, 10)),
      );
    } else {
      setAtTokenRange(null);
      if (fileSuggestions.length > 0) setFileSuggestions([]);
    }
  };

  const applyFileSuggestion = (relPath: string) => {
    if (!atTokenRange) return;
    const [start, end] = atTokenRange;
    const next = `${text.slice(0, start)}@${relPath} ${text.slice(end)}`;
    setText(next);
    setAtTokenRange(null);
    setFileSuggestions([]);
    taRef.current?.focus();
  };

  const submitPrompt = () => {
    const trimmed = text.trim();
    if (!trimmed || !canSubmitPrompt(phase)) return;

    if (trimmed.startsWith("/")) {
      const spaceIdx = trimmed.indexOf(" ");
      const cmd = (spaceIdx === -1 ? trimmed : trimmed.slice(0, spaceIdx)).toLowerCase();
      const arg = spaceIdx === -1 ? "" : trimmed.slice(spaceIdx + 1).trim();

      if (cmd === "/plan" && arg) {
        setText("");
        onSendMessage(arg, { planMode: true });
        return;
      }
      if (cmd === "/skill") {
        const sp2 = arg.indexOf(" ");
        if (sp2 > 0) {
          const skName = arg.slice(0, sp2).trim();
          const prompt = arg.slice(sp2 + 1).trim();
          if (prompt) {
            setText("");
            onSendMessage(prompt, { forcedSkill: skName });
            return;
          }
        }
      }
      setText("");
      onSlashAction(cmd, arg);
      return;
    }

    setText("");
    setFileSuggestions([]);
    setAtTokenRange(null);
    onSendMessage(trimmed);
  };

  return (
    <div className="composer-outer">
      <div className="composer-inner">
        {slashMatches.length > 0 && (
          <div className="popover-menu" role="listbox" aria-label="Slash commands">
            {slashMatches.map((item) => (
              <button
                key={item.cmd}
                type="button"
                className="popover-item"
                onClick={() => {
                  if (item.cmd === "/plan" || item.cmd === "/skill") {
                    setText(`${item.cmd} `);
                    taRef.current?.focus();
                  } else {
                    setText("");
                    onSlashAction(item.cmd, "");
                  }
                }}
              >
                <span className="mono" style={{ fontWeight: 600 }}>
                  {item.cmd}
                </span>
                <span style={{ color: "var(--text-muted)", fontSize: 11.5 }}>
                  {item.desc}
                </span>
              </button>
            ))}
          </div>
        )}

        {fileSuggestions.length > 0 && atTokenRange && (
          <div className="popover-menu" role="listbox" aria-label="Attach workspace file">
            {fileSuggestions.map((fp) => (
              <button
                key={fp}
                type="button"
                className="popover-item mono"
                onClick={() => applyFileSuggestion(fp)}
              >
                <span>@{fp}</span>
              </button>
            ))}
          </div>
        )}

        <textarea
          ref={taRef}
          className="composer-textarea"
          placeholder="Message local model... (/ for commands, @ for files, Esc to stop)"
          value={text}
          disabled={phase === "AWAITING_PERMISSION"}
          onChange={(e) => handleTextChange(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Escape" && activeTurn) {
              e.preventDefault();
              onStopStream();
              return;
            }
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              submitPrompt();
            }
          }}
        />

        <div className="composer-controls">
          <div className="control-group">
            <select
              className="select-pill"
              value={reasoningMode}
              onChange={(e) => onChangeReasoningMode(e.target.value as ReasoningMode)}
              aria-label="Reasoning mode"
              title="Fast vs Think mode per turn"
            >
              <option value="fast">Mode: Fast</option>
              <option value="think">Mode: Think</option>
            </select>

            <button
              type="button"
              className={`icon-btn ${webEnabled ? "primary" : ""}`}
              onClick={onToggleWeb}
              aria-pressed={webEnabled}
              title="Toggle offline vs live ddgs + trafilatura Web Search"
            >
              Web: {webEnabled ? "ON" : "OFF"}
            </button>

            <select
              className="select-pill"
              value={terminalMode}
              onChange={(e) => onChangeTerminalMode(e.target.value as TerminalMode)}
              aria-label="Terminal isolation mode"
              title="3-Mode Terminal Policy (Basic / Advanced / Bypass)"
            >
              <option value="basic">Term: Basic</option>
              <option value="advanced">Term: Advanced</option>
              <option value="bypass">Term: Bypass</option>
            </select>

            <span
              className="mono"
              style={{ fontSize: 11, color: "var(--text-muted)" }}
              title={`${skills.length} editable .md skills available`}
            >
              {skills.length} skills
            </span>
          </div>

          <div className="control-group">
            <button
              type="button"
              className="icon-btn"
              onClick={onOpenPalette}
              title="Command Palette (Ctrl+K)"
            >
              <Command size={12} />
              Ctrl+K
            </button>

            {activeTurn ? (
              <button
                type="button"
                className="icon-btn"
                style={{ color: "var(--err)", borderColor: "var(--err)" }}
                onClick={onStopStream}
              >
                <Square size={12} />
                Stop
              </button>
            ) : (
              <button
                type="button"
                className="icon-btn primary"
                disabled={!canSend}
                onClick={submitPrompt}
              >
                <CornerDownLeft size={12} />
                Send
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
