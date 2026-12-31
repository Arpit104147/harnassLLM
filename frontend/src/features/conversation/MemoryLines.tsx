import { Fragment, useRef, useState } from "react";
import type { MemoryAnswer, MemoryDeed } from "../../api/v049";
import type { KeptNote } from "../../state/timeline";

export type AnswerMemoryNote = (note: KeptNote, deed: MemoryDeed) => Promise<MemoryAnswer>;

const MOST_LETTERS = 120;
const shorten = (text: string) => (text.length > MOST_LETTERS ? `${text.slice(0, MOST_LETTERS - 1).trimEnd()}…` : text);

const UNDO: [MemoryDeed, string][] = [["undo", "Undo"]];
const STILL: [MemoryDeed, string][] = [["still_true", "Still true"], ["remove", "Remove"]];

/** One memory with its buttons, and what came of the one that was pressed. */
function Note({ note, buttons, onAnswer }: { note: KeptNote; buttons: [MemoryDeed, string][]; onAnswer?: AnswerMemoryNote }) {
  const [said, setSaid] = useState("");
  const [answered, setAnswered] = useState(false);
  const asking = useRef(false);
  const saidRef = useRef<HTMLSpanElement | null>(null);
  const press = async (deed: MemoryDeed) => {
    if (!onAnswer || asking.current) return;
    asking.current = true;
    try {
      setSaid((await onAnswer(note, deed)).text);
      saidRef.current?.focus(); // the buttons go away
      setAnswered(true);
    } catch (err) {
      setSaid(err instanceof Error ? err.message : String(err));
    } finally {
      asking.current = false;
    }
  };
  const text = shorten(note.text);
  return (
    <>
      <span title={text === note.text ? undefined : note.text}>{text}</span>
      {onAnswer && !answered &&
        buttons.map(([deed, label]) => (
          <button key={deed} type="button" className="ghost-btn" aria-label={`${label}: ${text}`} onClick={() => void press(deed)}>
            {label}
          </button>
        ))}
      <span ref={saidRef} role="status" tabIndex={-1}>
        {said}
      </span>
    </>
  );
}

/** Below a message: what the app kept in its memory from it, in one line, and which pinned notes may be out of date. */
export function MemoryLines({ notes = [], onAnswer }: { notes?: KeptNote[]; onAnswer?: AnswerMemoryNote }) {
  const kept = [true, false]
    .map((project) => notes.filter((note) => note.kind === "kept" && note.project === project))
    .filter((list) => list.length > 0);
  return (
    <>
      {kept.length > 0 && (
        <p className="memory-line">
          {kept.map((list, idx) => (
            <Fragment key={idx}>
              <span>
                {idx > 0 ? "And for" : "Remembered for"} {list[0].project ? "this project" : "all projects"}:
              </span>
              {list.map((note) => (
                <Note key={note.memory_id} note={note} buttons={UNDO} onAnswer={onAnswer} />
              ))}
            </Fragment>
          ))}
        </p>
      )}
      {notes
        .filter((note) => note.kind === "changed")
        .map((note) => (
          <p key={note.memory_id} className="memory-line">
            <span>A pinned note may be out of date, because {note.why}:</span>
            <Note note={note} buttons={STILL} onAnswer={onAnswer} />
          </p>
        ))}
    </>
  );
}
