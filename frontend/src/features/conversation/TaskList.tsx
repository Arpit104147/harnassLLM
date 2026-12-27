import { useState } from "react";
import { Check, ChevronDown, ChevronRight, CircleDashed, LoaderCircle, Minus } from "lucide-react";
import type { TaskItem, TaskState } from "../../state/tasks";

const SIGNS: Record<TaskState, [typeof Check, string]> = {
  done: [Check, "Done"],
  told: [Check, "The model says that it is done, but the app saw no change for it"],
  active: [LoaderCircle, "At work"],
  open: [CircleDashed, "Still to do"],
  unseen: [Minus, "The app saw nothing that was done for this"],
};

/** The tasks of a message in a small block. Open while the model works, one line when everything is done. */
export function TaskList({ items, live }: { items: TaskItem[]; live?: boolean }) {
  const done = items.filter((i) => i.state === "done").length;
  const all = done === items.length;
  const [chosen, setChosen] = useState<boolean | null>(null);
  const open = chosen ?? (live || !all);
  return (
    <section className={`task-list ${live ? "live" : ""}`} aria-label="Tasks">
      <button type="button" className="task-list-head" aria-expanded={open} onClick={() => setChosen(!open)}>
        {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        <span>
          {done} of {items.length} tasks done
        </span>
      </button>
      {open && (
        <ol>
          {items.map((item, idx) => {
            const [Sign, says] = SIGNS[item.state];
            return (
              <li key={idx} className={item.state}>
                <span role="img" aria-label={says} title={says}>
                  <Sign size={13} className={item.state === "active" ? "spin" : undefined} />
                </span>
                <span>
                  {item.text}
                  {item.state === "told" && <small> (says the model)</small>}
                </span>
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}
