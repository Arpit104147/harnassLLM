import { Fragment, memo, useState } from "react";
import { parseMarkdownBlocks, type MarkdownBlock } from "../utils/streamBlocks";

function renderInline(text: string): React.ReactNode[] {
  const parts: React.ReactNode[] = [];
  const tokenRe = /(\*\*[^*]+\*\*|```[^`]+```|``[^`]+``|`[^`]+`|\[[^\]]+\]\(https?:\/\/[^)]+\))/g;
  let last = 0;
  let match: RegExpExecArray | null;
  let keyIdx = 0;

  while ((match = tokenRe.exec(text)) !== null) {
    if (match.index > last) {
      parts.push(text.slice(last, match.index));
    }
    const raw = match[0];
    if (raw.startsWith("**") && raw.endsWith("**")) {
      parts.push(<strong key={keyIdx++}>{raw.slice(2, -2)}</strong>);
    } else if (raw.startsWith("`") && raw.endsWith("`")) {
      parts.push(<code key={keyIdx++}>{raw.replace(/^`+|`+$/g, "")}</code>);
    } else if (raw.startsWith("[")) {
      const m = raw.match(/^\[([^\]]+)\]\((https?:\/\/[^)]+)\)$/);
      if (m) {
        parts.push(
          <a
            key={keyIdx++}
            href={m[2]}
            target="_blank"
            rel="noreferrer"
            style={{ color: "var(--accent)", textDecoration: "underline" }}
          >
            {m[1]}
          </a>,
        );
      } else {
        parts.push(raw);
      }
    }
    last = match.index + raw.length;
  }
  if (last < text.length) {
    parts.push(text.slice(last));
  }
  return parts;
}

const CodeBlock = memo(function CodeBlock({
  lang,
  content,
}: {
  lang?: string;
  content: string;
}) {
  const [copied, setCopied] = useState(false);

  const handleCopy = () => {
    void navigator.clipboard?.writeText(content).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1400);
    });
  };

  return (
    <div className="code-block-wrap">
      <div className="code-block-head">
        <span className="mono">{lang || "code"}</span>
        <button type="button" className="icon-btn" onClick={handleCopy}>
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre>
        <code>{content}</code>
      </pre>
    </div>
  );
});

const MemoizedBlock = memo(function MemoizedBlock({
  block,
}: {
  block: MarkdownBlock;
}) {
  if (block.kind === "code") {
    return <CodeBlock lang={block.lang} content={block.content} />;
  }
  if (block.kind === "heading") {
    if (block.level === 1) return <h1>{renderInline(block.content)}</h1>;
    if (block.level === 2) return <h2>{renderInline(block.content)}</h2>;
    return <h3>{renderInline(block.content)}</h3>;
  }
  if (block.kind === "list") {
    const items = block.content.split("\n");
    return (
      <ul>
        {items.map((item, idx) => (
          <li key={idx}>{renderInline(item)}</li>
        ))}
      </ul>
    );
  }
  const lines = block.content.split("\n");
  return (
    <p>
      {lines.map((ln, idx) => (
        <Fragment key={idx}>
          {idx > 0 && <br />}
          {renderInline(ln)}
        </Fragment>
      ))}
    </p>
  );
});

export const MarkdownCanvas = memo(function MarkdownCanvas({
  content,
}: {
  content: string;
}) {
  const blocks = parseMarkdownBlocks(content);
  if (blocks.length === 0) return null;
  return (
    <div className="assistant-prose">
      {blocks.map((block) => (
        <MemoizedBlock key={block.id} block={block} />
      ))}
    </div>
  );
});
