import type { Research } from "../../api/client";

/** The user's files of a research, and in which of them something was found. */
export function OwnFiles({ research }: { research: Research }) {
  if (!research.files.length) return null;
  const used = new Set(research.sources.filter((s) => s.kind === "file").map((s) => s.url.split("#")[0]));
  const done = research.status === "done";
  return (
    <section aria-label="Your files">
      <h3>Your files</h3>
      <ul>
        {research.files.map((file) => (
          <li key={file.id}>
            {file.name}
            {(done || used.has(`file:${file.id}`)) && (
              <span className="source-site"> · {used.has(`file:${file.id}`) ? "used" : "nothing found"}</span>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
