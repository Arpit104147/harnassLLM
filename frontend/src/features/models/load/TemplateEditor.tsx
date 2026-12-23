import { useEffect, useState } from "react";

/** The chat template, shown from the model file until the user writes an own one. */
export function TemplateEditor({
  own,
  onRead,
  onUse,
}: {
  /** The template set by the user, empty for the one in the file */
  own: string;
  onRead: () => Promise<string>;
  /** Takes over a template, or the one in the file for an empty text */
  onUse: (template: string) => void;
}) {
  const [template, setTemplate] = useState<string | null>(own || null);
  const [problem, setProblem] = useState("");
  useEffect(() => {
    if (!own) void onRead().then(setTemplate, (err) => setProblem(err instanceof Error ? err.message : String(err)));
  }, []);
  return (
    <div className="lw-template">
      <p className="hint">
        How messages are put together for the model. A mistake here makes answers bad or impossible, so change
        it only if you know what you need.
      </p>
      {problem && <p className="error-text">{problem}</p>}
      <textarea
        className="input-line mono"
        aria-label="Chat template"
        spellCheck={false}
        value={template ?? ""}
        onChange={(e) => setTemplate(e.target.value)}
      />
      <div className="lw-buttons">
        {own && (
          <button type="button" className="btn" onClick={() => onUse("")}>
            Use the one in the file
          </button>
        )}
        <button type="button" className="btn" disabled={template === null} onClick={() => onUse(template ?? "")}>
          Use this template
        </button>
      </div>
    </div>
  );
}
