import { Fragment, memo, useEffect, useRef, useState } from "react";
import { AlertTriangle, ChevronDown, ChevronRight, FileText, Pencil, RefreshCw, Shapes } from "lucide-react";
import type { ApprovalScope, Attachment, DocumentSource, SkillDocument } from "../../api/client";
import type { LiveTurn } from "../../state/liveTurn";
import {
  type AssistantEntry,
  type TimelineEntry,
  type TurnPart,
  type UserEntry,
  answerText,
} from "../../state/timeline";
import { dayLines } from "../../utils/days";
import { AttachmentList } from "../composer/AttachmentList";
import { QuestionContext } from "../pictures/PictureBlock";
import { SHOW_IT, leavesOutItsPicture } from "../pictures/copied";
import { placeName, sourceLine } from "../composer/fileFacts";
import { AnswerStats } from "./AnswerStats";
import { CopyButton, Markdown } from "./Markdown";
import { SkillName } from "../skills/SkillName";
import { PermissionCard } from "./PermissionCard";
import { TurnStatus } from "./TurnStatus";
import { WorkBlock, type WorkPart } from "./WorkBlock";

export interface ConversationActions {
  undoEdit: (stepId: number) => void;
  /** Send an earlier message again, changed or as it was */
  resend: (entry: UserEntry, text: string) => void;
  /** Missing while a long job waits, which goes on from its list of tasks */
  continueAnswer?: () => void;
  /** Ask for the last answer as a picture. Only in Chat */
  showPicture?: () => void;
  resolvePermission: (scope: ApprovalScope, note?: string) => void;
  loadAttachment: (item: Attachment) => Promise<Blob>;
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
  actions,
}: {
  entry: UserEntry;
  canEdit: boolean;
  actions: ConversationActions;
}) {
  const [draft, setDraft] = useState<string | null>(null);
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
      <div className="user-bubble">
        <AttachmentList items={entry.attachments} load={actions.loadAttachment} />
        {entry.text}
      </div>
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

const Answer = memo(function Answer({
  entry,
  question,
  live,
  onRetry,
  onContinue,
  onShow,
  actions,
  skills,
}: {
  skills: SkillDocument[];
  entry: AssistantEntry;
  question?: string;
  live?: boolean;
  onRetry?: () => void;
  onContinue?: () => void;
  onShow?: () => void;
  actions: ConversationActions;
}) {
  const text = answerText(entry);
  return (
    <div className="answer">
      {entry.skill && (
        <div className="notice">
          Skill: <SkillName name={entry.skill} skills={skills} />
        </div>
      )}
      {entry.notices.map((note, idx) => (
        <div key={idx} className="notice">
          {note}
        </div>
      ))}
      <QuestionContext.Provider value={question}>
        {toBlocks(entry.parts).map((block, idx) =>
          block.kind === "text" ? (
            <Markdown key={idx} text={block.text} writing={live} />
          ) : (
            <WorkBlock key={idx} parts={block.parts} onUndo={actions.undoEdit} />
          ),
        )}
      </QuestionContext.Provider>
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
      {entry.sources?.map((source) => <Source key={source.file} source={source} />)}
      {!live && (text || onRetry || entry.timing) && (
        <div className="message-actions">
          {text && <CopyButton text={text} label="Copy answer" />}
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

/** The messages of one chat, the answer in progress, and any question it waits on. */
export function Conversation({
  timeline,
  live,
  project,
  canRewrite,
  actions,
  empty,
  lead,
  follows = true,
  skills = [],
}: {
  /** Shown above the messages, such as the report of a research */
  lead?: React.ReactNode;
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
  const lastEntry = timeline[timeline.length - 1];
  const lastId = lastEntry?.id;
  const days = dayLines(timeline);

  // Follow the answer unless the reader scrolled up; a new question always scrolls down
  useEffect(() => {
    if (lastEntry?.kind === "user") atBottom.current = true;
  }, [lastId]);
  useEffect(() => {
    const el = scrollRef.current;
    if (!el || !follows || !atBottom.current) return;
    el.scrollTop = el.scrollHeight;
    lastTop.current = el.scrollTop;
  }, [timeline, live]);

  return (
    <div
      ref={scrollRef}
      className="chat-scroll"
      onScroll={(e) => {
        const el = e.currentTarget;
        const near = el.scrollHeight - el.scrollTop - el.clientHeight < 60;
        // Much may have been added since the last scrolling, so only going up ends the following
        atBottom.current = near || (atBottom.current && el.scrollTop >= lastTop.current);
        lastTop.current = el.scrollTop;
      }}
    >
      <div className="chat-column">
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
            return (
              <div key={entry.id} className="divider">
                {entry.text}
              </div>
            );
          }
          const editable = canRewrite && !live && !entry.archived;
          if (entry.kind === "user") {
            return dated(
              <UserMessage
                entry={entry}
                canEdit={editable && entry.messageId !== undefined}
                actions={actions}
              />,
            );
          }
          const isLast = idx === timeline.length - 1 && !live;
          const question = timeline[idx - 1];
          const retry =
            isLast && editable && question?.kind === "user" && question.messageId !== undefined
              ? () => actions.resend(question, question.text)
              : undefined;
          const canShow = isLast && editable && skills.some((s) => s.name === "show-it" && s.enabled);
          return dated(
            <Answer
              entry={entry}
              question={askedFor(timeline, idx)}
              skills={skills}
              onRetry={retry}
              onContinue={isLast ? actions.continueAnswer : undefined}
              onShow={canShow ? actions.showPicture : undefined}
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
  );
}

