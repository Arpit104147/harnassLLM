import { Fragment, memo, useEffect, useRef, useState } from "react";
import { AlertTriangle, ArrowDown, Calculator, CheckCircle2, ChevronDown, ChevronRight, FileText, GitBranch, Globe, Pencil, RefreshCw, Shapes, X } from "lucide-react";
import type { ApprovalScope, Attachment, ChatCommandResponse, ChatGroundingInfo, DocumentSource, SkillDocument } from "../../api/client";
import type { LiveTurn } from "../../state/liveTurn";
import {
  type AssistantEntry,
  type TimelineEntry,
  type TurnPart,
  type UserEntry,
  answerText,
} from "../../state/timeline";
import { dayLines } from "../../utils/days";
import { showAll } from "../../utils/describe";
import { AttachmentList } from "../composer/AttachmentList";
import { QuestionContext } from "../pictures/PictureBlock";
import { SHOW_IT, leavesOutItsPicture } from "../pictures/copied";
import { worthShowing } from "../pictures/worthShowing";
import { placeName, sourceLine } from "../composer/fileFacts";
import type { ArtifactInput } from "../artifacts/ArtifactPane";
import { AgentsResult } from "./AgentsResult";
import { AnswerStats } from "./AnswerStats";
import { ArtifactPreviewContext, CommandRunnerContext, CopyButton, Markdown } from "./Markdown";
import { ReadAloud } from "../voice/ReadAloud";
import { SHORTEN_NOW, type ShortenNow } from "../settings/shortening";
import { SkillName, skillTitle } from "../skills/SkillName";
import { PermissionCard } from "./PermissionCard";
import { TaskList } from "./TaskList";
import { TurnStatus } from "./TurnStatus";
import { type TaskItem, taskList, withoutTicks } from "../../state/tasks";
import { Charts, WorkBlock, type WorkPart } from "./WorkBlock";
import { CheckLine } from "./CheckLine";
import { type AnswerMemoryNote, MemoryLines } from "./MemoryLines";
import { asText } from "./OldAnimation";

const PASTE_COLLAPSE_LINES = 10;
const PASTE_COLLAPSE_CHARS = 700;

export interface ConversationActions {
  undoEdit: (stepId: number) => void;
  /** Open a file in the built-in Editor */
  openFile?: (path: string) => void;
  /** Send an earlier message again, changed or as it was (optionally forcing skill, e.g. "none") */
  resend: (entry: UserEntry, text: string, skill?: string) => void;
  /** Turn Web search ON and re-ask this Chat question */
  checkOnWeb?: (entry: UserEntry) => void;
  /** Missing while a long job waits, which goes on from its list of tasks */
  continueAnswer?: () => void;
  /** Make the chat shorter now, in one of the three ways */
  shorten?: (way: ShortenNow) => void;
  /** Ask for the last answer as a picture. Only in Chat */
  showPicture?: () => void;
  /** Branch the chat from a non-archived message */
  fork?: (messageId: number) => void;
  /** Show the tasks, where the agents and their work are */
  openTasks?: () => void;
  /** Jump to the parent chat of a branch */
  openParent?: (sessionId: string) => void;
  /** Undo what the app kept in its memory, or say whether a pinned note is still true */
  answerMemoryNote?: AnswerMemoryNote;
  resolvePermission: (scope: ApprovalScope, note?: string) => void;
  loadAttachment: (item: Attachment) => Promise<Blob>;
  /** Run a suggested command directly from a Chat message */
  runCommand?: (command: string, confirmed?: boolean) => Promise<ChatCommandResponse>;
  sendCommandOutput?: (command: string, output: string) => void;
  /** Open HTML/SVG/JSX block in the live Artifact preview pane */
  previewArtifact?: (input: ArtifactInput) => void;
}

type Block = { kind: "text"; text: string } | { kind: "work"; parts: WorkPart[] };

function toBlocks(parts: TurnPart[]): Block[] {
  const blocks: Block[] = [];
  for (const part of parts) {
    const last = blocks[blocks.length - 1];
    if (part.kind === "text") blocks.push({ kind: "text", text: part.text });
    else if (last?.kind === "work") last.parts.push(part);
    else blocks.push({ kind: "work", parts: [part] });
  }
  return blocks;
}

function UserMessage({
  entry,
  canEdit,
  canFork,
  actions,
}: {
  entry: UserEntry;
  canEdit: boolean;
  canFork: boolean;
  actions: ConversationActions;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const [expanded, setExpanded] = useState(false);
  const lines = entry.text.split("\n");
  const isLong = lines.length > PASTE_COLLAPSE_LINES || entry.text.length > PASTE_COLLAPSE_CHARS;
  const shownText =
    isLong && !expanded
      ? lines.length > PASTE_COLLAPSE_LINES
        ? lines.slice(0, PASTE_COLLAPSE_LINES).join("\n")
        : entry.text.slice(0, PASTE_COLLAPSE_CHARS)
      : entry.text;
  if (draft !== null) {
    const send = () => {
      if (!draft.trim()) return;
      setDraft(null);
      actions.resend(entry, draft.trim());
    };
    return (
      <form
        className="user-edit"
        onSubmit={(e) => {
          e.preventDefault();
          send();
        }}
      >
        <textarea
          autoFocus
          aria-label="Edit message"
          rows={Math.min(8, draft.split("\n").length + 1)}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              e.stopPropagation();
              setDraft(null);
            } else if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              send();
            }
          }}
        />
        <div className="user-edit-actions">
          <button type="button" className="btn plain" onClick={() => setDraft(null)}>
            Cancel
          </button>
          <button type="submit" className="btn primary">
            Send
          </button>
        </div>
      </form>
    );
  }
  return (
    <div className="user-message">
      <div className={`user-bubble ${isLong && !expanded ? "collapsed" : ""}`}>
        <AttachmentList items={entry.attachments} load={actions.loadAttachment} />
        {shownText}
        {isLong && !expanded && "…"}
        {isLong && (
          <button
            type="button"
            className="paste-toggle"
            aria-expanded={expanded}
            onClick={() => setExpanded((v) => !v)}
          >
            {expanded ? "Collapse" : showAll(lines.length)}
          </button>
        )}
      </div>
      <MemoryLines notes={entry.memory} onAnswer={actions.answerMemoryNote} />
      <div className="message-actions">
        {canEdit && (
          <button
            type="button"
            className="ghost-btn"
            aria-label="Edit message"
            title="Edit and send again"
            onClick={() => setDraft(entry.text)}
          >
            <Pencil size={14} />
          </button>
        )}
        {canFork && entry.messageId !== undefined && actions.fork && (
          <button
            type="button"
            className="ghost-btn"
            aria-label="Branch from here"
            title="Branch into a new chat from this message"
            onClick={() => actions.fork?.(entry.messageId!)}
          >
            <GitBranch size={14} />
          </button>
        )}
        <CopyButton text={entry.text} label="Copy message" />
      </div>
    </div>
  );
}

/** Where the app looked for an answer; a click shows what the model got. */
function Source({ source }: { source: DocumentSource }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="source">
      <button type="button" className="source-line" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        <FileText size={13} />
        {sourceLine(source)}
        {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
      </button>
      {open &&
        [...new Set(source.passages.map((p) => p.place))].map((place) => (
          <figure key={place} className="source-passage">
            <figcaption>{placeName(source.unit, place)}</figcaption>
            <blockquote>
              {source.passages
                .filter((p) => p.place === place)
                .map((p) => p.text)
                .join("\n…\n")}
            </blockquote>
          </figure>
        ))}
    </div>
  );
}

/** What an answer is about. "Show it" says nothing about that, so then it is the question before. */
function askedFor(timeline: TimelineEntry[], before: number): string | undefined {
  for (let idx = before - 1; idx >= 0; idx--) {
    const entry = timeline[idx];
    if (entry.kind === "user" && entry.text !== SHOW_IT) return entry.text;
  }
}

export function GroundingStrip({
  grounding,
  onCheckOnWeb,
}: {
  grounding?: ChatGroundingInfo;
  onCheckOnWeb?: () => void;
}) {
  if (!grounding) return null;
  const unverifiedUrls = grounding.unverified_urls ?? [];
  const unverifiedQuotes = grounding.unverified_quotes ?? 0;
  const hasCalc = Boolean(grounding.calc_note);
  const showGrounded = grounding.status === "grounded";
  const showCheck = unverifiedUrls.length > 0 || unverifiedQuotes > 0;
  const showDocMiss = Boolean(grounding.doc_miss);
  const showWebNudge = Boolean(grounding.freshness_nudge && onCheckOnWeb);

  if (!hasCalc && !showGrounded && !showCheck && !showDocMiss && !showWebNudge) return null;

  return (
    <div className="v049-grounding-row" role="status" aria-label="Answer grounding">
      {hasCalc && (
        <span className="v049-grounding-pill math" title={grounding.calc_note}>
          <Calculator size={12} />
          <span>Verified math: {grounding.calc_note}</span>
        </span>
      )}
      {showGrounded && (
        <span
          className="v049-grounding-pill ok"
          title="Checked against the retrieved sources and web results in this turn"
        >
          <CheckCircle2 size={12} />
          <span>Grounded in sources</span>
        </span>
      )}
      {unverifiedUrls.length > 0 && (
        <span
          className="v049-grounding-pill warn"
          title={`Not found in retrieved sources: ${unverifiedUrls.join(", ")}`}
        >
          <AlertTriangle size={12} />
          <span>
            {unverifiedUrls.length === 1
              ? `Unverified link: ${unverifiedUrls[0]}`
              : `${unverifiedUrls.length} unverified links`}
          </span>
        </span>
      )}
      {unverifiedQuotes > 0 && (
        <span
          className="v049-grounding-pill warn"
          title="A quoted phrase in this answer did not match the retrieved source passages verbatim"
        >
          <AlertTriangle size={12} />
          <span>
            {unverifiedQuotes === 1 ? "1 quote not matched verbatim" : `${unverifiedQuotes} quotes not matched verbatim`}
          </span>
        </span>
      )}
      {showDocMiss && (
        <span className="v049-grounding-pill muted">
          <span>No exact keyword match in attached file</span>
        </span>
      )}
      {showWebNudge && (
        <button
          type="button"
          className="v049-grounding-btn"
          onClick={onCheckOnWeb}
          title="Enable Web search and check live sources for this question"
        >
          <Globe size={12} />
          <span>Web was off · Check on Web</span>
        </button>
      )}
    </div>
  );
}

const Answer = memo(function Answer({
  entry,
  question,
  live,
  tasks,
  onRetry,
  onCheckOnWeb,
  onDismissSkill,
  onContinue,
  onShorten,
  onShow,
  canFork,
  actions,
  skills,
}: {
  skills: SkillDocument[];
  entry: AssistantEntry;
  question?: string;
  live?: boolean;
  /** In Code: what the message asks for, and how far it is */
  tasks?: TaskItem[];
  onRetry?: () => void;
  onCheckOnWeb?: () => void;
  onDismissSkill?: () => void;
  onContinue?: () => void;
  /** For the latest answer, once it is done */
  onShorten?: (way: ShortenNow) => void;
  onShow?: () => void;
  canFork?: boolean;
  actions: ConversationActions;
}) {
  const text = answerText(entry);
  return (
    <div className="answer">
      {entry.skill && (
        <div className="skill-pill">
          <span>
            {entry.skill.includes(",") ? (
              `Skills: ${entry.skill.split(",").map((name) => skillTitle(name, skills)).join(", ")}`
            ) : (
              <>
                Skill: <SkillName name={entry.skill} skills={skills} />
              </>
            )}
          </span>
          {onDismissSkill && (
            <button
              type="button"
              className="skill-pill-dismiss"
              aria-label="Try again without this skill"
              title="Try again without this skill"
              onClick={onDismissSkill}
            >
              <X size={12} />
            </button>
          )}
        </div>
      )}
      {entry.notices.map((note, idx) => (
        <div key={idx} className="notice">
          {note}
        </div>
      ))}
      {entry.gotLong && (live || onShorten) && (
        <div className="cut-off-row shorten-row" role="note">
          <span>{live ? "This chat is getting long. Once this answer is done or stopped, you can shorten it:" : "This chat is long. Shorten it:"}</span>
          {SHORTEN_NOW.map(([way, name, about]) => (
            <button key={way} type="button" className="btn" title={about} disabled={!onShorten} onClick={() => onShorten?.(way)}>
              {name}
            </button>
          ))}
        </div>
      )}
      <QuestionContext.Provider value={question}>
        <ArtifactPreviewContext.Provider value={actions.previewArtifact ?? null}>
          <CommandRunnerContext.Provider
            value={
              !live && actions.runCommand
                ? { run: actions.runCommand, sendOutput: actions.sendCommandOutput }
                : null
            }
          >
            {toBlocks(entry.parts).map((block, idx) =>
              block.kind === "text" ? (
                <Markdown key={idx} text={tasks ? withoutTicks(block.text) : block.text} writing={live} />
              ) : (
                <Fragment key={idx}>
                  <WorkBlock
                    parts={block.parts}
                    onUndo={actions.undoEdit}
                    onOpenFile={actions.openFile}
                    load={actions.loadAttachment}
                  />
                  <Charts parts={block.parts} load={actions.loadAttachment} />
                </Fragment>
              ),
            )}
          </CommandRunnerContext.Provider>
        </ArtifactPreviewContext.Provider>
      </QuestionContext.Provider>
      {tasks && tasks.length > 1 && <TaskList items={tasks} live={live} />}
      {!live && leavesOutItsPicture(text, question) && (
        <div className="cut-off-row">
          <span>The model copied an example instead of drawing what you asked for, so its picture is left out.</span>
          {onRetry && (
            <button type="button" className="btn" onClick={onRetry}>
              Draw it again
            </button>
          )}
        </div>
      )}
      {entry.error && (
        <div className="stream-error-card" role="alert">
          <AlertTriangle size={15} className="stream-error-icon" />
          <div className="stream-error-text">{entry.error}</div>
        </div>
      )}
      {(entry.cutOff || entry.stopped) && (
        <div className="cut-off-row">
          <span>{entry.stopped ?? "This answer reached the length limit."}</span>
          {onContinue && (
            <button type="button" className="btn" onClick={onContinue}>
              Continue
            </button>
          )}
        </div>
      )}
      <MemoryLines notes={entry.memory} onAnswer={actions.answerMemoryNote} />
      {entry.sources?.map((source) => <Source key={source.file} source={source} />)}
      {!live && <GroundingStrip grounding={entry.grounding} onCheckOnWeb={onCheckOnWeb} />}
      {!live && (text || onRetry || entry.timing) && (
        <div className="message-actions">
          {text && <CopyButton text={asText(text)} label="Copy answer" />}
          {text && <ReadAloud id={entry.id} text={text} />}
          {canFork && entry.messageId !== undefined && actions.fork && (
            <button
              type="button"
              className="ghost-btn"
              aria-label="Branch from here"
              title="Branch into a new chat from this answer"
              onClick={() => actions.fork?.(entry.messageId!)}
            >
              <GitBranch size={14} />
            </button>
          )}
          {onRetry && (
            <button
              type="button"
              className="ghost-btn"
              aria-label="Try again"
              title="Try again"
              onClick={onRetry}
            >
              <RefreshCw size={14} />
            </button>
          )}
          {text && onShow && (
            <button type="button" className="ghost-btn" title="Show this answer as a picture" onClick={onShow}>
              <Shapes size={14} /> Show it
            </button>
          )}
          {entry.timing && entry.timing.written_tokens > 0 && <AnswerStats timing={entry.timing} />}
        </div>
      )}
    </div>
  );
});

/** A finished answer does not change any more, so its list is made once */
const finished = new WeakMap<TimelineEntry, TaskItem[]>();

/** The task list up to an answer: everything since the message, also what came after a check of the app. */
function tasksAt(timeline: TimelineEntry[], idx: number, answer: AssistantEntry | null): TaskItem[] {
  const known = answer ? undefined : finished.get(timeline[idx]);
  if (known) return known;
  const from = timeline.slice(0, idx + 1).map((entry) => entry.kind).lastIndexOf("user");
  const asked = timeline[from];
  const answers = [...timeline.slice(from + 1, idx + 1), ...(answer ? [answer] : [])];
  const parts = answers.flatMap((entry) => (entry.kind === "assistant" ? entry.parts : []));
  const items = taskList(asked?.kind === "user" ? (asked.tasks ?? []) : [], parts, answer !== null);
  if (!answer) finished.set(timeline[idx], items);
  return items;
}

/** The messages of one chat, the answer in progress, and any question it waits on. */
export function Conversation({
  timeline,
  live,
  project,
  canRewrite,
  actions,
  empty,
  lead,
  parentSession,
  follows = true,
  skills = [],
}: {
  /** Shown above the messages, such as the report of a research */
  lead?: React.ReactNode;
  /** Parent chat metadata if this chat is a branch */
  parentSession?: { id: string; title: string } | null;
  /** Whether the view moves along with what is added */
  follows?: boolean;
  skills?: SkillDocument[];
  timeline: TimelineEntry[];
  live: LiveTurn | null;
  project: string;
  /** Chats can retry and edit; code sessions cannot, because files were already changed */
  canRewrite: boolean;
  actions: ConversationActions;
  empty: React.ReactNode;
}) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const atBottom = useRef(true);
  const lastTop = useRef(0);
  const [scrolledUp, setScrolledUp] = useState(false);
  const [hasNewOutput, setHasNewOutput] = useState(false);
  const lastEntry = timeline[timeline.length - 1];
  const lastId = lastEntry?.id;
  const days = dayLines(timeline);

  // Follow the answer unless the reader scrolled up; a new question always scrolls down
  useEffect(() => {
    if (lastEntry?.kind === "user") {
      atBottom.current = true;
      setScrolledUp(false);
      setHasNewOutput(false);
    }
  }, [lastId]);
  useEffect(() => {
    const el = scrollRef.current;
    if (!el || !follows) return;
    if (!atBottom.current) {
      if (scrolledUp) setHasNewOutput(true);
      return;
    }
    const scrollToEnd = () => {
      if (!atBottom.current) return;
      el.scrollTop = el.scrollHeight;
      lastTop.current = el.scrollTop;
    };
    if (!live || typeof requestAnimationFrame !== "function") {
      scrollToEnd();
      return;
    }
    const id = requestAnimationFrame(scrollToEnd);
    return () => cancelAnimationFrame(id);
  }, [timeline, live]);

  const jumpToBottom = () => {
    const el = scrollRef.current;
    if (!el) return;
    atBottom.current = true;
    setScrolledUp(false);
    setHasNewOutput(false);
    el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
    lastTop.current = el.scrollHeight;
  };

  return (
    <div className="chat-scroll-wrap">
      <div
        ref={scrollRef}
        className="chat-scroll"
        onScroll={(e) => {
          const el = e.currentTarget;
          const dist = el.scrollHeight - el.scrollTop - el.clientHeight;
          const near = dist < 60;
          // Much may have been added since the last scrolling, so only going up ends the following
          atBottom.current = near || (atBottom.current && el.scrollTop >= lastTop.current);
          lastTop.current = el.scrollTop;
          const up = dist > 120;
          setScrolledUp(up);
          if (!up) setHasNewOutput(false);
        }}
      >
        <div className="chat-column">
          {parentSession && (
            <div className="divider branch-divider">
              <span>Branched from </span>
              {actions.openParent ? (
                <button
                  type="button"
                  className="branch-link"
                  onClick={() => actions.openParent?.(parentSession.id)}
                >
                  {parentSession.title}
                </button>
              ) : (
                <span>{parentSession.title}</span>
              )}
            </div>
          )}
          {lead}
          {timeline.length === 0 && !live && !lead && empty}
          {timeline.map((entry, idx) => {
            const day = days.get(entry.id);
            const dated = (message: React.ReactNode) => (
              <Fragment key={entry.id}>
                {day && <div className="divider">{day}</div>}
                {message}
              </Fragment>
            );
            if (entry.kind === "divider") {
              if (entry.tone) return <CheckLine key={entry.id} entry={entry} />;
              return (
                <div key={entry.id} className="divider">
                  {entry.text}
                </div>
              );
            }
            const editable = canRewrite && !live && !entry.archived;
            const forkable = !live && !entry.archived && Boolean(actions.fork);
            if (entry.kind === "user") {
              return dated(
                <UserMessage
                  entry={entry}
                  canEdit={editable && entry.messageId !== undefined}
                  canFork={forkable && entry.messageId !== undefined}
                  actions={actions}
                />,
              );
            }
            if (entry.agents) {
              const id = entry.messageId;
              const fork = actions.fork;
              const onFork = forkable && id !== undefined && fork ? () => fork(id) : undefined;
              return dated(<AgentsResult entry={entry} onFork={onFork} onOpenTasks={actions.openTasks} />);
            }
            const isLast = idx === timeline.length - 1 && !live;
            const question = timeline[idx - 1];
            const canRetry = isLast && editable && question?.kind === "user" && question.messageId !== undefined;
            const retry = canRetry ? () => actions.resend(question, question.text) : undefined;
            const checkWeb =
              canRetry && actions.checkOnWeb ? () => actions.checkOnWeb?.(question) : undefined;
            const dismissSkill =
              canRetry && entry.skill ? () => actions.resend(question, question.text, "none") : undefined;
            const asked = askedFor(timeline, idx);
            const canShow =
              isLast &&
              editable &&
              skills.some((s) => s.name === "show-it" && s.enabled) &&
              worthShowing(answerText(entry), asked);
            // Checks of the app part an answer into several. The list stands below the last one
            const next = timeline.slice(idx + 1).find((e) => e.kind !== "divider");
            const endsHere = next ? next.kind === "user" || Boolean(next.agents) : !live;
            return dated(
              <Answer
                entry={entry}
                question={asked}
                tasks={canRewrite || !endsHere ? undefined : tasksAt(timeline, idx, null)}
                skills={skills}
                onRetry={retry}
                onCheckOnWeb={checkWeb}
                onDismissSkill={dismissSkill}
                onContinue={isLast ? actions.continueAnswer : undefined}
                onShorten={entry.gotLong && !live && !next ? actions.shorten : undefined}
                onShow={canShow ? actions.showPicture : undefined}
                canFork={forkable && entry.messageId !== undefined}
                actions={actions}
              />,
            );
          })}
          {live && (
            <>
              <Answer
                entry={live.answer}
                question={askedFor(timeline, timeline.length)}
                skills={skills}
                live
                tasks={canRewrite || live.job || live.research ? undefined : tasksAt(timeline, timeline.length, live.answer)}
                actions={actions}
              />
              {live.permissionPrompt && (
                <PermissionCard
                  key={live.permissionPrompt.request_id}
                  prompt={live.permissionPrompt}
                  project={project}
                  onResolve={actions.resolvePermission}
                />
              )}
              <TurnStatus turn={live} />
            </>
          )}
        </div>
      </div>
      {scrolledUp && (
        <button type="button" className="jump-bottom-btn" onClick={jumpToBottom}>
          <ArrowDown size={14} />
          <span>{hasNewOutput ? "New output" : "Jump to bottom"}</span>
        </button>
      )}
    </div>
  );
}

