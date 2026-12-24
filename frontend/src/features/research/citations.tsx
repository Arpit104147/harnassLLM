import { useState } from "react";
import { saveTextFile } from "../../utils/exportChat";

export type Cite = (format: "bibtex" | "text") => Promise<string>;

/** Under the sources: take them along into a text of your own. */
export function CitationButtons({ cite }: { cite: Cite }) {
  const [said, setSaid] = useState("");
  const tried = (work: () => Promise<void>) => () =>
    void work().catch(() => setSaid("That did not work. Try again."));
  return (
    <div className="research-actions">
      <button
        type="button"
        className="btn"
        onClick={tried(async () => {
          await navigator.clipboard.writeText(await cite("text"));
          setSaid("Copied.");
        })}
      >
        Copy references
      </button>
      <button
        type="button"
        className="btn"
        onClick={tried(async () => saveTextFile("references.bib", await cite("bibtex")))}
      >
        Save BibTeX
      </button>
      <span role="status">{said}</span>
    </div>
  );
}
