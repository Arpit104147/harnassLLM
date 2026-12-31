import { useEffect, useState } from "react";
import type { Requirement } from "../../api/client";
import type { Harness } from "../../state/useHarness";

type Status = Requirement["status"];

/** The word on the badge, and what it means */
export const STATUS_WORDS: Record<Status, [string, string]> = {
  pending: ["To do", "Nothing shows yet that this is done."],
  implemented: ["Built", "The code is there, but nothing the app ran has shown that it works."],
  verified: ["Verified", "A test, a look at the page or a measurement showed that it works."],
  failed: ["Failed", "A test, a look at the page or a measurement showed that it does not work."],
  unverified: ["Can't check", "No code can show this, such as how fast something feels."],
  blocked: ["Blocked", "This cannot be done now."],
};

const METHOD_WORDS: Record<Requirement["method"], string> = {
  test: "Test",
  browser: "Page",
  measurement: "Measured",
  code: "Code",
  none: "Said",
};

function Badge({ status }: { status: Status }) {
  const [word, means] = STATUS_WORDS[status];
  return (
    <span className={`req-badge ${status}`} title={means}>
      {word}
    </span>
  );
}

function Details({ item }: { item: Requirement }) {
  return (
    <div className="req-details">
      <p className="muted">{STATUS_WORDS[item.status][1]}</p>
      {item.evidence.length > 0 && (
        <ul aria-label="What showed it">
          {item.evidence.map((proof, at) => (
            <li key={at} className={proof.passed ? "ok-text" : "error-text"}>
              <strong>{METHOD_WORDS[proof.method]}:</strong> {proof.text}
            </li>
          ))}
        </ul>
      )}
      {item.concerns.map((concern) => (
        <p key={concern} className="warn-text">
          {concern}
        </p>
      ))}
      {item.depends.length > 0 && <p>Waits for {item.depends.join(", ")}</p>}
      {item.files.length > 0 && <p className="mono">{item.files.join(", ")}</p>}
    </div>
  );
}

/** The list of what the user asked for, each with how far it is. A click or Enter shows what showed it. */
export function RequirementList({ items }: { items: Requirement[] }) {
  const verified = items.filter((item) => item.status === "verified").length;
  return (
    <section className="requirements" aria-label="What you asked for">
      <div className="field-row">
        <strong>What you asked for</strong>
        <span className="grow" />
        <span className="muted">
          {verified} of {items.length} verified
        </span>
      </div>
      <ul className="req-list">
        {items.map((item) => (
          <li key={item.id}>
            <details>
              <summary aria-label={`${item.id}: ${item.text}. ${STATUS_WORDS[item.status][0]}`}>
                <span className="req-id">{item.id}</span>
                <span className="req-text">{item.text}</span>
                <Badge status={item.status} />
              </summary>
              <Details item={item} />
            </details>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** Loads the list again whenever an answer or a job has ended. Without one, it shows nothing. */
export function Requirements({ h }: { h: Harness }) {
  const sessionId = h.activeSession?.id;
  const idle = h.live === null;
  const jobState = `${h.job.current?.status}${h.job.current?.updated_at}`;
  const [items, setItems] = useState<Requirement[]>([]);
  useEffect(() => {
    if (!sessionId || !h.client) return;
    let current = true;
    h.client
      .getRequirements(sessionId)
      .then((got) => current && setItems(got.items))
      .catch(() => current && setItems([])); // an older server has no such list
    return () => {
      current = false;
    };
  }, [h.client, sessionId, idle, jobState]);
  return items.length ? <RequirementList items={items} /> : null;
}
