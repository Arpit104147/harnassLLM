import { type ReactNode, type RefObject, useEffect, useRef, useState } from "react";
import { ArrowUp, Clapperboard, FileText, Globe, ListTodo, LoaderCircle, Mic, MicOff, Plus, Square, SquareTerminal, X } from "lucide-react";
import type { FileFacts, SkillDocument, TerminalMode } from "../../api/client";
import { SkillName } from "../skills/SkillName";
import type { AppMode } from "../../state/useHarness";
import { FileCard, type FileUse } from "./FileCard";
import { PictureChip } from "./PictureChip";
import { ANIMATION } from "../animation/arrival";
import { SkillChips, type SkillMatch } from "./SkillChips";
import { pastedFiles, pictureType, ready } from "../../utils/outsideFiles";
import { PermissionMenu } from "./PermissionMenu";
import { type Choices, ResearchChoices } from "../research/ResearchChoices";

export interface SendOptions {
  files?: File[];
  planMode?: boolean;
  /** Skills by name, with commas between them, or "none" to send the message without one */
  skill?: string;
  /** The text is a whole job that the app splits into tasks */
  job?: boolean;
  /** Explain it with an animation instead of a text */
  animation?: boolean;
  /** For each file, how the user wants the model to get it; empty where the app decides */
  uses?: (FileUse | "")[];
}

/** What stands in the message box, with everything that was chosen for it */
export interface Written {
  text: string;
  files: File[];
  uses: Map<File, FileUse>;
  picked: string[];
  leftOut: string[];
  longJob: boolean;
  animation: boolean;
}

/** What was written but not sent yet, up to the moment of sending, and what was put in from outside last */
export interface Unsent extends Written {
  /** The skills belong to the mode they were chosen in */
  mode?: AppMode;
  draftId: number;
  returnedId: number;
}

export const justText = (text: string): Unsent => ({
  text, files: [], uses: new Map(), picked: [], leftOut: [], longJob: false, animation: false, draftId: 0, returnedId: 0,
});

interface SlashCommand {
  cmd: string;
  desc: string;
  modes: AppMode[];
  /** Waits for text after the command instead of running at once */
  takesText?: boolean;
}

export const SLASH_COMMANDS: SlashCommand[] = [
  { cmd: "/plan", desc: "Make a plan first, then wait for your OK", modes: ["code"], takesText: true },
  { cmd: "/job", desc: "Let the app split a big job into tasks", modes: ["code"] },
  { cmd: "/checkpoint", desc: "Archive the finished task and start light", modes: ["code"] },
  { cmd: "/graph", desc: "Rebuild the project map and show it", modes: ["code"] },
  { cmd: "/animate", desc: "Explain something with an animation, step by step", modes: ["chat"], takesText: true },
  { cmd: "/web", desc: "Turn web search on or off", modes: ["chat", "research", "code"] },
  { cmd: "/commands", desc: "Turn terminal commands on or off", modes: ["chat"] },
  { cmd: "/remember", desc: "Save a preference or fact across chats", modes: ["chat", "research", "code"], takesText: true },
  { cmd: "/forget", desc: "Delete matching saved memories", modes: ["chat", "research", "code"], takesText: true },
  { cmd: "/archive", desc: "Save older messages to disk (0 LLM, instant)", modes: ["chat", "research", "code"] },
  { cmd: "/fast-compress", desc: "Key-details summary + archive (0 LLM, instant)", modes: ["chat", "research", "code"] },
  { cmd: "/compress", desc: "Smart low-budget summary + archive (uses model)", modes: ["chat", "research", "code"] },
  { cmd: "/export", desc: "Save this conversation as a Markdown file", modes: ["chat", "research", "code"] },
  { cmd: "/clear", desc: "Start a new conversation", modes: ["chat", "research", "code"] },
  { cmd: "/skills", desc: "See, change and add skills", modes: ["chat", "research", "code"] },
];

/** Find the skills that fit while a message is being written. */
function useFittingSkills(
  text: string,
  find: (text: string, signal: AbortSignal) => Promise<SkillMatch[]>,
): SkillMatch[] {
  const [fits, setFits] = useState<SkillMatch[]>([]);
  useEffect(() => {
    if (text.trim().length < 4 || text.startsWith("/")) {
      setFits([]);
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

/** What the user chose, as long as it fits, else what the app would do. */
function shownUse(known: FileFacts, chosen?: FileUse): FileUse {
  if (chosen === "parts" || (chosen === "whole" && known.fits_whole)) return chosen;
  return known.use || "whole";
}

export function Composer({
  mode,
  busy,
  placeholder,
  modelMenu,
  webEnabled,
  shellEnabled,
  terminalMode,
  canSeeImages,
  jobProblem,
  research,
  draft,
  returned,
  incomingFiles,
  unsent,
  skills,
  onFindSkill,
  onFindFiles,
  onToggleWeb,
  onToggleShell,
  onChangeTerminalMode,
  onSend,
  onStop,
  onSlash,
  onInspectFile,
  onProblem,
  voice,
}: {
  voice?: { active: boolean; onToggle: () => void };
  /** Says how large a file is before it is sent */
  onInspectFile?: (file: File) => Promise<FileFacts>;
  /** Shows why a file could not be added */
  onProblem?: (text: string) => void;
  mode: AppMode;
  busy: boolean;
  placeholder: string;
  modelMenu: ReactNode;
  webEnabled: boolean;
  shellEnabled?: boolean;
  terminalMode: TerminalMode;
  /** null when the engine does not say */
  canSeeImages: boolean | null;
  /** Why no long job can begin in this session */
  jobProblem: string | null;
  /** Set while the next message starts a research: how it should work */
  research?: { value: Choices; onChange: (value: Choices) => void };
  /** Text put in from outside, such as a suggestion */
  draft: { id: number; text: string } | null;
  /** A message that did not reach the server */
  returned?: { id: number; written: Written } | null;
  /** Files dropped on the chat window, the message box included */
  incomingFiles?: { id: number; files: File[] } | null;
  /** Kept by the app, because the message box is gone while another page is open */
  unsent: RefObject<Unsent>;
  skills: SkillDocument[];
  onFindSkill: (text: string, signal: AbortSignal) => Promise<SkillMatch[]>;
  onFindFiles: (query: string) => Promise<string[]>;
  onToggleWeb: () => void;
  onToggleShell?: () => void;
  onChangeTerminalMode: (mode: TerminalMode) => void;
  onSend: (text: string, opts: SendOptions) => void;
  onStop: () => void;
  onSlash: (cmd: string, arg: string) => void;
}) {
  const [text, setText] = useState(() => unsent.current.text);
  const [files, setFiles] = useState(() => unsent.current.files);
  /** How many times something was pasted or picked that is not here yet */
  const [arriving, setArriving] = useState(0);
  const [facts, setFacts] = useState<Map<File, FileFacts>>(new Map());
  const [uses, setUses] = useState(() => unsent.current.uses);
  const [slashClosed, setSlashClosed] = useState(false);
  const [found, setFound] = useState<string[]>([]);
  const [at, setAt] = useState<[number, number] | null>(null);
  const [activeIdx, setActiveIdx] = useState(0);
  /** Skills the user chose. Without any, those that fit are used, except the ones the user left out */
  const [chosenBefore] = useState(() => (unsent.current.mode === mode ? unsent.current : null));
  const [picked, setPicked] = useState(chosenBefore?.picked ?? []);
  const [leftOut, setLeftOut] = useState(chosenBefore?.leftOut ?? []);
  const [wantsAnimation, setWantsAnimation] = useState(chosenBefore?.animation ?? false);
  const [wantsJob, setWantsJob] = useState(() => unsent.current.longJob);
  const fits = useFittingSkills(text, onFindSkill);
  const areaRef = useRef<HTMLTextAreaElement | null>(null);
  const pickerRef = useRef<HTMLInputElement | null>(null);
  const findSeqRef = useRef(0);

  const slashOpen = !slashClosed && text.startsWith("/") && !/\s/.test(text);
  const typed = text.slice(1).toLowerCase();
  const usable = research ? [] : skills.filter((s) => s.mode === "any" || s.mode === (mode === "code" ? "code" : "chat"));
  const slashMatches = slashOpen
    ? [
        ...SLASH_COMMANDS.filter((c) => c.modes.includes(mode) && c.cmd.startsWith(`/${typed}`)),
        ...usable
          .filter((s) => {
            const found = typed.length > 1 && `${s.name} ${s.title}`.toLowerCase().includes(typed);
            return found || s.name.startsWith(typed);
          })
          .map((s) => ({ cmd: `/${s.name}`, desc: s.description ?? "", skill: s.name })),
      ]
    : [];
  const menuKind = at && found.length > 0 ? "at" : slashMatches.length > 0 ? "slash" : null;
  const menuLength = menuKind === "at" ? found.length : menuKind === "slash" ? slashMatches.length : 0;
  const safeIdx = menuLength > 0 ? Math.min(activeIdx, menuLength - 1) : 0;
  const activeOptionId =
    menuKind === "slash"
      ? `composer-slash-opt-${safeIdx}`
      : menuKind === "at"
        ? `composer-at-opt-${safeIdx}`
        : undefined;
  // The words ask for an animation themselves. A click on the button says no to that
  const animated = wantsAnimation || (mode === "chat" && fits[0]?.name === ANIMATION && !picked.length && !leftOut.includes(ANIMATION));
  const going: SkillMatch[] = picked.length
    ? picked.map((name) => ({ name, reasons: [], tokens: skills.find((s) => s.name === name)?.tokens ?? 0 }))
    : fits.filter((s) => !leftOut.includes(s.name));
  const longJob = mode === "code" && (wantsJob || /^\/job\s+\S/i.test(text));
  const problem = !longJob
    ? research && files.some(pictureType)
      ? "Pictures cannot be used as sources. Attach PDF, Word or text files."
      : null
    : files.length > 0
      ? "A long job begins with text only. Put the files into the project and name them here."
      : jobProblem;
  const unreadable = files.some((f) => facts.get(f)?.problem);
  const canSend = !busy && !problem && !unreadable && !arriving && (text.trim().length > 0 || (files.length > 0 && !research));
  const hasPicture = files.some(pictureType);

  // Again for another model, because what fits whole depends on it
  useEffect(() => {
    let current = true;
    for (const file of files) {
      void onInspectFile?.(file)
        .then((found) => current && setFacts((prev) => new Map(prev).set(file, found)))
        .catch(() => {}); // sending says what is wrong
    }
    return () => {
      current = false;
    };
  }, [files, onInspectFile]);

  // A skill for Code does not work in Chat, and the other way round
  const chosenIn = useRef(mode);
  useEffect(() => {
    if (chosenIn.current === mode) return;
    chosenIn.current = mode;
    setPicked([]);
    setLeftOut([]);
    setWantsAnimation(false);
  }, [mode]);

  useEffect(() => {
    if (!draft || draft.id === unsent.current.draftId) return;
    unsent.current.draftId = draft.id;
    findSeqRef.current += 1;
    setText(draft.text);
    setAt(null);
    setFound([]);
    areaRef.current?.focus();
  }, [draft, unsent]);
  // It comes back in front of what was typed since then
  useEffect(() => {
    if (!returned || returned.id === unsent.current.returnedId) return;
    unsent.current.returnedId = returned.id;
    const { written } = returned;
    setText((now) => [written.text, now].filter((part) => part.trim()).join("\n\n"));
    setFiles((now) => [...written.files, ...now]);
    setUses((now) => new Map([...written.uses, ...now]));
    setPicked((now) => [...new Set([...written.picked, ...now])]);
    setLeftOut((now) => [...new Set([...written.leftOut, ...now])]);
    if (written.longJob) setWantsJob(true);
    if (written.animation) setWantsAnimation(true);
  }, [returned, unsent]);
  useEffect(() => {
    Object.assign(unsent.current, { text, files, uses, picked, leftOut, longJob: wantsJob, animation: wantsAnimation, mode });
  }, [text, files, uses, picked, leftOut, wantsJob, wantsAnimation, mode, unsent]);

  useEffect(() => {
    const el = areaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(220, Math.max(28, el.scrollHeight))}px`;
  }, [text]);

  const change = (value: string) => {
    setText(value);
    setSlashClosed(false);
    setActiveIdx(0);
    if (!value) setLeftOut([]);
    const match = mode === "code" ? value.match(/(?:^|\s)@(\S*)$/) : null;
    if (!match) {
      findSeqRef.current += 1;
      setAt(null);
      setFound([]);
      return;
    }
    const seq = ++findSeqRef.current;
    setAt([value.length - match[1].length - 1, value.length]);
    void onFindFiles(match[1])
      .then((list) => {
        if (findSeqRef.current === seq) setFound(list.slice(0, 8));
      })
      .catch(() => {
        if (findSeqRef.current === seq) setFound([]);
      });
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
      setPicked((prev) => (prev.includes(command.skill) ? prev : [...prev, command.skill]));
      areaRef.current?.focus();
    } else if (command.takesText) {
      setText(`${command.cmd} `);
      areaRef.current?.focus();
    } else if (command.cmd === "/job") {
      setText("");
      setWantsJob(true);
      areaRef.current?.focus();
    } else {
      setText("");
      onSlash(command.cmd, "");
    }
  };

  const send = () => {
    if (!canSend) return;
    const sent = { files, ...(uses.size > 0 && { uses: files.map((f) => uses.get(f) ?? "") }) };
    const value = text.trim().replace(/^\/skill\s+(?=\S)/i, "/");
    const [, cmd, rest = ""] = value.match(/^(\/[a-z0-9_-]+)(?:\s+([\s\S]*))?$/i) ?? [];
    const known = SLASH_COMMANDS.find((c) => c.cmd === cmd?.toLowerCase() && c.modes.includes(mode));
    const named = usable.find((s) => `/${s.name}` === cmd?.toLowerCase());
    if (known?.cmd === "/job" && !rest) {
      pickCommand(known);
      return;
    }
    if (known && !(["/plan", "/job", "/animate"].includes(known.cmd) && rest)) {
      setText("");
      onSlash(known.cmd, rest);
      return;
    }
    if (named && !rest) {
      pickCommand({ cmd, skill: named.name });
      return;
    }
    if (known?.cmd === "/plan") onSend(rest, { ...sent, planMode: true });
    else if (known?.cmd === "/animate" || wantsAnimation) onSend(known ? rest : value, { ...sent, animation: true });
    else if (known || (longJob && !named)) onSend(known ? rest : value, { job: true });
    else if (named) onSend(rest, { ...sent, skill: [...picked.filter((n) => n !== named.name), named.name].join(",") });
    else {
      const chosen = picked.length > 0 || leftOut.some((name) => name !== ANIMATION);
      const still = leftOut.includes(ANIMATION) ? { animation: false } : {};
      onSend(value, { ...sent, ...still, ...(chosen && { skill: going.map((s) => s.name).join(",") || "none" }) });
    }
    findSeqRef.current += 1;
    setText("");
    setPicked([]);
    setLeftOut([]);
    setWantsJob(false);
    setWantsAnimation(false);
    setFiles([]);
    setFacts(new Map());
    setUses(new Map());
    setAt(null);
    setFound([]);
  };

  const addFiles = (list: FileList | File[] | null | undefined) => {
    // Copied at once: the list of the picker is emptied before React gets to it
    const added = [...(list ?? [])];
    if (added.length) void wait(Promise.all(added.map(ready)).then((good) => setFiles((prev) => [...prev, ...good].slice(0, 20))));
  };
  /** Nothing is sent before it is here, or the picture would be missing */
  const wait = (work: Promise<void>) => {
    setArriving((n) => n + 1);
    return work
      .catch((err) => onProblem?.(err instanceof Error ? err.message : String(err)))
      .finally(() => setArriving((n) => n - 1));
  };
  const paste = (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const pasted = pastedFiles(e.clipboardData);
    if (!pasted) return;
    e.preventDefault();
    const words = e.clipboardData.getData("text/plain") || e.clipboardData.getData("text/uri-list");
    const { selectionStart: from, selectionEnd: to } = e.currentTarget;
    void wait(
      pasted.then(({ files: found, problem: why }) => {
        addFiles(found);
        if (why) onProblem?.(why);
        // It was no file after all, such as the address of a page
        if (!found.length && !why && words) setText((now) => now.slice(0, from) + words + now.slice(to));
      }),
    );
  };

  useEffect(() => {
    if (!incomingFiles?.files.length) return;
    addFiles(incomingFiles.files);
    areaRef.current?.focus();
  }, [incomingFiles?.id]);

  return (
    <div className="composer">
      {slashMatches.length > 0 && (
        <div className="menu composer-menu" role="listbox" aria-label="Commands">
          {slashMatches.map((c, idx) => (
            <button
              key={"skill" in c ? `skill ${c.cmd}` : c.cmd}
              id={`composer-slash-opt-${idx}`}
              type="button"
              role="option"
              aria-selected={idx === safeIdx}
              className={`menu-item ${idx === safeIdx ? "active" : ""}`}
              onMouseEnter={() => setActiveIdx(idx)}
              onClick={() => pickCommand(c)}
            >
              <span className="menu-label">
                {"skill" in c ? <SkillName name={c.skill} skills={skills} /> : c.cmd}
              </span>
              <span className="menu-hint">{c.desc}</span>
            </button>
          ))}
        </div>
      )}
      {at && found.length > 0 && (
        <div className="menu composer-menu" role="listbox" aria-label="Files in this project">
          {found.map((path, idx) => (
            <button
              key={path}
              id={`composer-at-opt-${idx}`}
              type="button"
              role="option"
              aria-selected={idx === safeIdx}
              className={`menu-item ${idx === safeIdx ? "active" : ""}`}
              onMouseEnter={() => setActiveIdx(idx)}
              onClick={() => insertFile(path)}
            >
              <span className="menu-label">@{path}</span>
            </button>
          ))}
        </div>
      )}

      {(files.length > 0 || arriving > 0) && (
        <div className="attachments">
          {files.map((file, idx) => {
            const known = facts.get(file);
            const remove = (
              <button
                type="button"
                aria-label={`Remove ${file.name}`}
                onClick={() => setFiles((prev) => prev.filter((_, i) => i !== idx))}
              >
                <X size={13} />
              </button>
            );
            const key = `${file.name}_${idx}`;
            if (pictureType(file) && !known?.problem) {
              return (
                <PictureChip key={key} file={file}>
                  {remove}
                </PictureChip>
              );
            }
            if (!known || (!known.tokens && !known.problem)) {
              const inspectingPdf = !known && file.name.toLowerCase().endsWith(".pdf");
              return (
                <span key={key} className="file-chip">
                  <FileText size={14} />
                  {file.name}
                  {inspectingPdf && <span className="muted"> · Reading scanned pages…</span>}
                  {remove}
                </span>
              );
            }
            // A short text file simply goes into the message
            const choose = known.kind === "document" || known.use === "parts" || !known.fits_whole;
            return (
              <FileCard
                key={key}
                name={file.name}
                pages={known.pages ?? 0}
                tokens={known.tokens ?? 0}
                problem={known.problem ?? ""}
                ocr={known.ocr}
                ocrPages={known.ocr_pages}
                choice={
                  choose
                    ? {
                        value: shownUse(known, uses.get(file)),
                        fitsWhole: known.fits_whole ?? true,
                        whyNot: known.why_not ?? "",
                        onChange: (use) => setUses((prev) => new Map(prev).set(file, use)),
                      }
                    : undefined
                }
              >
                {remove}
              </FileCard>
            );
          })}
          {arriving > 0 && (
            <span className="file-chip" role="status">
              <LoaderCircle size={14} className="spin" aria-hidden="true" />
              Adding
            </span>
          )}
        </div>
      )}
      {hasPicture && canSeeImages === false && (
        <p className="composer-warning">This model cannot see pictures. Choose one that can.</p>
      )}
      {problem && <p className="composer-warning">{problem}</p>}

      <textarea
        ref={areaRef}
        rows={1}
        placeholder={longJob ? "Describe the whole job. The app splits it into tasks." : placeholder}
        aria-label="Message"
        aria-activedescendant={activeOptionId}
        value={text}
        onChange={(e) => change(e.target.value)}
        onPaste={paste}
        onKeyDown={(e) => {
          if (menuKind && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
            e.preventDefault();
            const delta = e.key === "ArrowDown" ? 1 : -1;
            setActiveIdx((i) => (Math.min(i, menuLength - 1) + delta + menuLength) % menuLength);
          } else if (e.key === "Escape") {
            if (at || slashMatches.length > 0) {
              e.preventDefault();
              e.stopPropagation();
              findSeqRef.current += 1;
              setAt(null);
              setFound([]);
              setSlashClosed(true);
              setActiveIdx(0);
            }
          } else if (e.key === "Tab" && !e.shiftKey && ((at && found.length > 0) || slashMatches.length > 0)) {
            e.preventDefault();
            if (at && found.length > 0) insertFile(found[safeIdx]);
            else if (slashMatches[safeIdx]) pickCommand(slashMatches[safeIdx]);
          } else if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            // "/fast" is the start of a name and no message
            if (slashMatches.length > 0 && !slashMatches.some((c) => c.cmd === text.toLowerCase())) {
              pickCommand(slashMatches[safeIdx]);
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
          aria-label="Add documents, pictures or text files"
          title="Add documents, pictures or text files"
          onClick={() => pickerRef.current?.click()}
        >
          <Plus size={16} />
        </button>
        {mode === "code" && <PermissionMenu mode={terminalMode} onChange={onChangeTerminalMode} />}
        {mode === "code" && (
          <button
            type="button"
            className={`chip ${longJob ? "on" : ""}`}
            aria-label="Long job"
            aria-pressed={longJob}
            title="The app splits a big job into tasks and works through them"
            onClick={() => {
              setWantsJob(!longJob);
              areaRef.current?.focus();
            }}
          >
            <ListTodo size={14} />
            <span>Long job</span>
          </button>
        )}
        {research ? (
          <ResearchChoices {...research} />
        ) : (
        <>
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
          {mode === "chat" && (
            <button
              type="button"
              className={`chip ${animated ? "on" : ""}`}
              aria-pressed={animated}
              title={animated ? "This message is answered with an animation" : "Explain something with an animation"}
              onClick={() => {
                setWantsAnimation(!animated);
                setLeftOut((prev) => (animated ? [...prev, ANIMATION] : prev.filter((name) => name !== ANIMATION)));
              }}
            >
              <Clapperboard size={14} />
              <span>Animation</span>
            </button>
          )}
          {mode === "chat" && onToggleShell && (
            <button
              type="button"
              className={`chip ${shellEnabled ? "on" : ""}`}
              aria-pressed={Boolean(shellEnabled)}
              title={
                shellEnabled
                  ? "Terminal commands are on (safe checks run; installs ask approval)"
                  : "Terminal commands are off"
              }
              onClick={onToggleShell}
            >
              <SquareTerminal size={14} />
              <span>Commands</span>
            </button>
          )}
        </>
        )}
        {!longJob && !research && !animated && (
          <SkillChips
            shown={going}
            skills={skills}
            byHand={picked.length > 0}
            onLeaveOut={(name) =>
              picked.length > 0
                ? setPicked(picked.filter((n) => n !== name))
                : setLeftOut((prev) => [...prev, name])
            }
          />
        )}
        <span className="grow" />
        {modelMenu}
        {voice && (
          <button
            type="button"
            className={`chip icon-only ${voice.active ? "on" : ""}`}
            aria-label={voice.active ? "Stop voice mode" : "Start voice mode"}
            aria-pressed={voice.active}
            title={voice.active ? "Voice mode is on (click to stop)" : "Start real-time voice mode"}
            onClick={voice.onToggle}
          >
            {voice.active ? <MicOff size={15} /> : <Mic size={15} />}
          </button>
        )}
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
