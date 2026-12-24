import { type ReactNode, createContext, isValidElement, memo, useContext, useEffect, useMemo, useState } from "react";
import { Check, Copy } from "lucide-react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { PictureBlock, PicturePlaceholder } from "../pictures/PictureBlock";
import { useFormulas } from "../pictures/katex";
import { prepareMath } from "../pictures/math";
import { splitMarkdown } from "./splitMarkdown";

type Highlighter = typeof import("highlight.js/lib/common").default;

let highlighter: Highlighter | null = null;
const MAX_HIGHLIGHTED_CHARS = 40_000;

/** Load the code colours once, after the first code block is on screen. */
function useHighlighter(): Highlighter | null {
  const [ready, setReady] = useState(highlighter);
  useEffect(() => {
    if (ready) return;
    let mounted = true;
    void import("highlight.js/lib/common").then((mod) => {
      highlighter = mod.default;
      if (mounted) setReady(() => mod.default);
    });
    return () => {
      mounted = false;
    };
  }, [ready]);
  return ready;
}

export function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="ghost-btn"
      aria-label={label}
      title={label}
      onClick={() => {
        void navigator.clipboard?.writeText(text).then(() => {
          setCopied(true);
          window.setTimeout(() => setCopied(false), 1400);
        });
      }}
    >
      {copied ? <Check size={14} /> : <Copy size={14} />}
    </button>
  );
}

const CodeBlock = memo(function CodeBlock({ lang, code }: { lang: string; code: string }) {
  const hljs = useHighlighter();
  const colored = useMemo(() => {
    const known = hljs && lang && hljs.getLanguage(lang) && code.length < MAX_HIGHLIGHTED_CHARS;
    // The highlighter escapes the code itself, so its result is safe to insert
    return known ? hljs.highlight(code, { language: lang, ignoreIllegals: true }).value : null;
  }, [hljs, lang, code]);
  return (
    <div className="code-block">
      <div className="code-block-head">
        <span>{lang || "text"}</span>
        <CopyButton text={code} label="Copy code" />
      </div>
      <pre>
        {colored === null ? (
          <code>{code}</code>
        ) : (
          <code dangerouslySetInnerHTML={{ __html: colored }} />
        )}
      </pre>
    </div>
  );
});

function plainText(node: ReactNode): string {
  if (typeof node === "string") return node;
  if (Array.isArray(node)) return node.map(plainText).join("");
  return isValidElement<{ children?: ReactNode }>(node) ? plainText(node.props.children) : "";
}

/** Lets a screen show some links as something else, such as the source numbers of a research */
export const LinkContext = createContext<((href: string, children: ReactNode) => ReactNode) | null>(null);
const QuestionContext = createContext<string | undefined>(undefined);

function Link({ href, children }: { href?: string; children?: ReactNode }) {
  const own = useContext(LinkContext)?.(href ?? "", children);
  return (
    own ?? (
      <a href={href} target="_blank" rel="noreferrer">
        {children}
      </a>
    )
  );
}

function Pre({ children }: { children?: ReactNode }) {
  const question = useContext(QuestionContext);
  const code = isValidElement<{ className?: string; children?: ReactNode }>(children)
    ? children.props
    : {};
  const lang = code.className?.match(/language-(\S+)/)?.[1] ?? "";
  const text = plainText(code.children).replace(/\n$/, "");
  if (lang.toLowerCase() === "picture") {
    return <PictureBlock code={text} question={question} otherwise={<CodeBlock lang="" code={text} />} />;
  }
  return <CodeBlock lang={lang} code={text} />;
}

const COMPONENTS: Components = {
  pre: Pre,
  a: ({ href, children }) => <Link href={href}>{children}</Link>,
  // Loading a picture tells its server that the chat was read, so it stays a link
  img: ({ src, alt }) => (
    <a href={typeof src === "string" ? src : undefined} target="_blank" rel="noreferrer">
      {alt || "picture"}
    </a>
  ),
  table: ({ children }) => (
    <div className="table-scroll">
      <table>{children}</table>
    </div>
  ),
};
const PLUGINS = [remarkGfm];
// A picture whose block is not closed yet
const OPEN_PICTURE_RE = /^[ \t]*(`{3,}|~{3,})[ \t]*picture\b(?![\s\S]*\n[ \t]*\1[`~]*[ \t]*(?:\n|$))[\s\S]*/im;

const Block = memo(function Block({ text }: { text: string }) {
  const found = useMemo(() => prepareMath(text), [text]);
  const formulas = useFormulas(found.math);
  const prepared = useMemo(() => (formulas ? prepareMath(text, formulas.fits) : null), [text, formulas]);
  // If no formula can be drawn, the dollars left in the text are none either
  const drawn = prepared?.math ? formulas : null;
  const shown = prepared?.math ? prepared.text : text;
  return (
    <ReactMarkdown
      remarkPlugins={drawn ? [...PLUGINS, ...drawn.remark] : PLUGINS}
      rehypePlugins={drawn?.rehype}
      components={COMPONENTS}
    >
      {shown}
    </ReactMarkdown>
  );
});

export const Markdown = memo(function Markdown({
  text,
  writing,
  question,
}: {
  text: string;
  writing?: boolean;
  question?: string;
}) {
  const blocks = splitMarkdown(text);
  const last = blocks[blocks.length - 1] ?? "";
  const waiting = writing && OPEN_PICTURE_RE.test(last);
  if (waiting) blocks[blocks.length - 1] = last.replace(OPEN_PICTURE_RE, "");
  return (
    <QuestionContext.Provider value={question}>
      <div className="prose">
        {blocks.map((block, idx) => (
          <Block key={idx} text={block} />
        ))}
        {waiting && <PicturePlaceholder />}
      </div>
    </QuestionContext.Provider>
  );
});
