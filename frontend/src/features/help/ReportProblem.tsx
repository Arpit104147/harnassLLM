import { useEffect, useState } from "react";
import type { HarnassClient } from "../../api/client";
import { problemForm, problems } from "../../utils/problems";
import "./help.css";

/** What helps to find the cause of a problem. The user looks it over and sends it, not the app. */
export function ReportProblem({ client }: { client: HarnassClient | null }) {
  const [text, setText] = useState<string | null>(null);
  const [system, setSystem] = useState("");
  const [copied, setCopied] = useState<"no" | "yes" | "failed">("no");

  useEffect(() => {
    let gone = false;
    const seen = problems();
    void client
      ?.problemReport(seen)
      .then((report) => {
        if (gone) return;
        setText(report.text);
        setSystem(report.system);
      })
      // The form helps even when the backend is what does not work
      .catch(() => !gone && setText(seen.join("\n")));
    return () => {
      gone = true;
    };
  }, [client]);

  const copy = () =>
    Promise.resolve(navigator.clipboard?.writeText(text ?? "") ?? Promise.reject(new Error("no clipboard")))
      .then(() => setCopied("yes"))
      .catch(() => setCopied("failed"));

  return (
    <div className="report">
      <h3>Something does not work?</h3>
      <p className="hint">
        This text helps to find the cause. Your chats and files are not in it, and nothing is sent by itself. Look it
        over, you can change it.
      </p>
      <textarea
        className="input-line mono"
        aria-label="Details for the report"
        spellCheck={false}
        value={text ?? "Collecting the details"}
        readOnly={text === null}
        onChange={(e) => {
          setText(e.target.value);
          setCopied("no");
        }}
      />
      <div className="field-row">
        <a
          className="btn primary"
          href={problemForm(system)}
          target="_blank"
          rel="noreferrer"
          onClick={() => void copy()}
        >
          Copy it and open the form
        </a>
        <button type="button" className="btn" disabled={text === null} onClick={() => void copy()}>
          Only copy
        </button>
        <span role="status">
          {copied === "yes" && "Copied"}
          {copied === "failed" && "Mark the text and copy it with Ctrl+C."}
        </span>
      </div>
      <p className="hint">
        The form is on GitHub, and you need an account there. Paste the text into the field "Error message or log".
      </p>
    </div>
  );
}
