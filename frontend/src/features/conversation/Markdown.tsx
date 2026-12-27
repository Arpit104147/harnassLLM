import { Children, type ReactNode, createContext, isValidElement, memo, useContext, useEffect, useMemo, useState } from "react";
import { Check, ChevronDown, ChevronRight, Copy, Eye, MessageSquarePlus, Play } from "lucide-react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import type { ChatCommandResponse } from "../../api/client";
import type { ArtifactInput } from "../artifacts/ArtifactPane";
import { AnimationBlock } from "../animation/AnimationBlock";
import { PictureBlock, PicturePlaceholder } from "../pictures/PictureBlock";
import { useFormulas } from "../pictures/katex";
import { prepareMath } from "../pictures/math";
import { splitMarkdown } from "./splitMarkdown";
import { showAll } from "../../utils/describe";

type Highlighter = typeof import("highlight.js/lib/common").default;

let highlighter: Highlighter | null = null;
const MAX_HIGHLIGHTED_CHARS = 40_000;

/** Load the code colours once, after the first code block is on screen. */
function useHighlighter(): Highlighter | null {
  const [ready, setReady] = useState(highlighter);
  useEffect(() => {
    if (ready) return;
    let mounted = true;
    void import("highlight.js/lib/common")
      .then((mod) => {
        highlighter = mod.default;
        if (mounted) setReady(() => mod.default);
      })
      .catch(() => {});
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
        void navigator.clipboard
          ?.writeText(text)
          .then(() => {
            setCopied(true);
            window.setTimeout(() => setCopied(false), 1400);
          })
          .catch(() => {});
      }}
    >
      {copied ? <Check size={14} /> : <Copy size={14} />}
    </button>
  );
}

export interface CommandRunner {
  run: (command: string, confirmed?: boolean) => Promise<ChatCommandResponse>;
  sendOutput?: (command: string, output: string) => void;
}

/**Provided in Chat mode so suggested shell commands can be run in one click. */
export const CommandRunnerContext = createContext<CommandRunner | null>(null);
/** Provided in Chat and Code modes so HTML/SVG/JSX blocks can open in the live ArtifactPane. */
export const ArtifactPreviewContext = createContext<((input: ArtifactInput) => void) | null>(null);
const PREVIEWABLE_LANGS = new Set(["html", "htm", "svg", "jsx", "tsx"]);

const SHELL_LANGS = new Set(["bash", "sh", "shell", "zsh", "console", "terminal"]);
const SHELL_HEAD_RE =
  /^(?:sudo|pkexec|apt|apt-get|brew|snap|flatpak|free|df|du|uname|lscpu|lsblk|lspci|lsusb|glxinfo|vulkaninfo|inxi|hostnamectl|uptime|nproc|ps|ls|cat|head|tail|wc|grep|rg|find|ip|ss|ping|curl|wget|systemctl|journalctl|dmesg|git|python3?|pip|uv|npm|node|cargo|docker)(?:\s+|$)/;

export function extractRunnableCommand(lang: string, code: string): string | null {
  const trimmed = code.trim();
  if (!trimmed || trimmed.length > 600) return null;
  const lines = trimmed
    .split("\n")
    .map((ln) => ln.trim())
    .filter((ln) => ln && !ln.startsWith("#"));
  if (lines.length === 0) return null;
  const cleaned = lines.map((ln) => ln.replace(/^\$\s+/, "")).join("\n");
  if (SHELL_LANGS.has(lang.toLowerCase())) return cleaned;
  if (!lang && lines.length === 1 && SHELL_HEAD_RE.test(cleaned)) return cleaned;
  return null;
}

function useCommandExecution(command: string | null) {
  const runner = useContext(CommandRunnerContext);
  const [running, setRunning] = useState(false);
  const [confirmPrompt, setConfirmPrompt] = useState<{ risk: string; reason: string } | null>(null);
  const [result, setResult] = useState<ChatCommandResponse | null>(null);

  const execute = async (confirmed = false) => {
    if (!runner || !command || running) return;
    setRunning(true);
    setConfirmPrompt(null);
    try {
      const res = await runner.run(command, confirmed);
      if (res.needs_confirmation) {
        setConfirmPrompt({ risk: res.risk ?? "mutating", reason: res.reason ?? "" });
      } else {
        setResult(res);
      }
    } catch (err) {
      setResult({
        needs_confirmation: false,
        risk: "safe",
        reason: "",
        ok: false,
        output: "",
        error: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setRunning(false);
    }
  };

  return { runner, running, confirmPrompt, setConfirmPrompt, result, setResult, execute };
}

const LONG_OUTPUT_LINES = 12;
const LONG_OUTPUT_CHARS = 1000;

function CommandFeedback({
  command,
  state,
}: {
  command: string;
  state: ReturnType<typeof useCommandExecution>;
}) {
  const { runner, running, confirmPrompt, setConfirmPrompt, result, setResult, execute } = state;
  const outText = [result?.output, result?.error].filter(Boolean).join("\n").trim();
  const lines = outText ? outText.split("\n") : [];
  const isLong = lines.length > LONG_OUTPUT_LINES || outText.length > LONG_OUTPUT_CHARS;
  const [toggled, setToggled] = useState<{ text: string; open: boolean } | null>(null);
  const expanded = toggled?.text === outText ? toggled.open : !isLong;

  if (!confirmPrompt && !result) return null;
  const shownText = !isLong || expanded ? outText : lines.slice(0, 4).join("\n");
  return (
    <div className="cmd-run-panel">
      {confirmPrompt && (
        <div className="cmd-confirm-bar" role="region" aria-label="Confirm command">
          <span>
            {confirmPrompt.risk === "elevated"
              ? "Run this package command? Your system will ask for your password."
              : "Run this command in your home folder?"}
          </span>
          <div className="cmd-confirm-actions">
            <button type="button" className="btn small primary" disabled={running} onClick={() => void execute(true)}>
              Run
            </button>
            <button type="button" className="btn small plain" onClick={() => setConfirmPrompt(null)}>
              Cancel
            </button>
          </div>
        </div>
      )}
      {result && (
        <div className={`cmd-output-box ${result.ok ? "ok" : "err"} ${isLong && !expanded ? "collapsed" : ""}`}>
          <div className="cmd-output-head">
            <span className={`cmd-status-pill ${result.ok ? "ok" : "err"}`}>
              {result.ok ? "OK" : "Error"}
            </span>
            <span className="muted cmd-line-count">
              {lines.length === 1 ? "1 line" : `${lines.length} lines`}
            </span>
            <span className="grow" />
            {isLong && (
              <button
                type="button"
                className="ghost-btn cmd-expand-btn"
                aria-expanded={expanded}
                onClick={() => setToggled({ text: outText, open: !expanded })}
              >
                {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                <span>{expanded ? "Collapse" : showAll(lines.length)}</span>
              </button>
            )}
            {outText && <CopyButton text={outText} label="Copy output" />}
          </div>
          <pre>{shownText || "(no output)"}</pre>
          <div className="cmd-output-actions">
            {runner?.sendOutput && outText && (
              <button
                type="button"
                className="btn small"
                onClick={() => runner.sendOutput?.(command, outText)}
              >
                <MessageSquarePlus size={13} />
                <span>Send output to chat</span>
              </button>
            )}
            <button type="button" className="btn small plain" onClick={() => setResult(null)}>
              Hide
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

const CodeBlock = memo(function CodeBlock({ lang, code }: { lang: string; code: string }) {
  const hljs = useHighlighter();
  const preview = useContext(ArtifactPreviewContext);
  const canPreview = Boolean(preview && PREVIEWABLE_LANGS.has(lang.toLowerCase()));
  const runnable = useMemo(() => extractRunnableCommand(lang, code), [lang, code]);
  const exec = useCommandExecution(runnable);
  const colored = useMemo(() => {
    const known = hljs && lang && hljs.getLanguage(lang) && code.length < MAX_HIGHLIGHTED_CHARS;
    // The highlighter escapes the code itself, so its result is safe to insert
    return known ? hljs.highlight(code, { language: lang, ignoreIllegals: true }).value : null;
  }, [hljs, lang, code]);
  return (
    <div className="code-block">
      <div className="code-block-head">
        <span>{lang || "text"}</span>
        <div className="code-block-actions">
          {canPreview && (
            <button
              type="button"
              className="ghost-btn run-cmd-btn"
              aria-label={`Preview ${lang} artifact`}
              title="Open live sandboxed preview"
              onClick={() => preview?.({ title: `${lang.toUpperCase()} Preview`, lang, code })}
            >
              <Eye size={13} />
              <span>Preview</span>
            </button>
          )}
          {exec.runner && runnable && (
            <button
              type="button"
              className="ghost-btn run-cmd-btn"
              aria-label={`Run ${runnable}`}
              title="Run this command"
              disabled={exec.running}
              onClick={() => void exec.execute(false)}
            >
              <Play size={13} />
              <span>{exec.running ? "Running…" : "Run"}</span>
            </button>
          )}
          <CopyButton text={code} label="Copy code" />
        </div>
      </div>
      <pre>
        {colored === null ? (
          <code>{code}</code>
        ) : (
          <code dangerouslySetInnerHTML={{ __html: colored }} />
        )}
      </pre>
      {runnable && <CommandFeedback command={runnable} state={exec} />}
    </div>
  );
});

function InlineCommandParagraph({ code }: { code: string }) {
  const exec = useCommandExecution(code);
  return (
    <div className="inline-cmd-wrap">
      <div className="inline-cmd-row">
        <code>{code}</code>
        <CopyButton text={code} label="Copy command" />
        {exec.runner && (
          <button
            type="button"
            className="ghost-btn run-cmd-btn"
            aria-label={`Run ${code}`}
            title="Run this command"
            disabled={exec.running}
            onClick={() => void exec.execute(false)}
          >
            <Play size={13} />
            <span>{exec.running ? "Running…" : "Run"}</span>
          </button>
        )}
      </div>
      <CommandFeedback command={code} state={exec} />
    </div>
  );
}

function plainText(node: ReactNode): string {
  if (typeof node === "string") return node;
  if (Array.isArray(node)) return node.map(plainText).join("");
  return isValidElement<{ children?: ReactNode }>(node) ? plainText(node.props.children) : "";
}

/** Lets a screen show some links as something else, such as the source numbers of a research */
export const LinkContext = createContext<((href: string, children: ReactNode) => ReactNode) | null>(null);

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

function Paragraph({ children }: { children?: ReactNode }) {
  const runner = useContext(CommandRunnerContext);
  if (runner) {
    const items = Children.toArray(children).filter(
      (c) => !(typeof c === "string" && !c.trim()),
    );
    if (items.length === 1 && isValidElement<{ children?: ReactNode }>(items[0]) && items[0].type === "code") {
      const text = plainText(items[0].props.children);
      const cmd = extractRunnableCommand("", text);
      if (cmd) return <InlineCommandParagraph code={cmd} />;
    }
  }
  return <p>{children}</p>;
}

const COMPONENTS: Components = {
  p: ({ children }) => <Paragraph>{children}</Paragraph>,
  pre({ children }) {
    const code = isValidElement<{ className?: string; children?: ReactNode }>(children)
      ? children.props
      : {};
    const lang = code.className?.match(/language-(\S+)/)?.[1] ?? "";
    const text = plainText(code.children).replace(/\n$/, "");
    if (lang === "animation") return <AnimationBlock code={text} />;
    if (lang.toLowerCase() === "picture") {
      return <PictureBlock code={text} otherwise={<CodeBlock lang="" code={text} />} />;
    }
    return <CodeBlock lang={lang} code={text} />;
  },
  a: ({ href, children }) => <Link href={href}>{children}</Link>,
  // Loading a picture tells its server that the chat was read, so it stays a link.
  // One without an address is a chart that the model repeats, and that the app has already shown
  img: ({ src, alt }) =>
    src ? (
      <a href={typeof src === "string" ? src : undefined} target="_blank" rel="noreferrer">
        {alt || "picture"}
      </a>
    ) : null,
  table: ({ children }) => (
    <div className="table-scroll">
      <table>{children}</table>
    </div>
  ),
};
const PLUGINS = [remarkGfm];
// A picture whose block is not closed yet
const OPEN_PICTURE_RE = /^[ \t]*(`{3,}|~{3,})[ \t]*picture\b(?![\s\S]*\n[ \t]*\1[`~]*[ \t]*(?:\n|$))[\s\S]*/im;

const HAS_MATH_RE = /\$|\\\(|\\\[/;

const Block = memo(function Block({ text }: { text: string }) {
  const hasMath = HAS_MATH_RE.test(text);
  const found = useMemo(() => (hasMath ? prepareMath(text) : null), [text, hasMath]);
  const formulas = useFormulas(found?.math ?? false);
  const prepared = useMemo(
    () => (hasMath && formulas ? prepareMath(text, formulas.fits) : null),
    [text, hasMath, formulas],
  );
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

export const Markdown = memo(function Markdown({ text, writing }: { text: string; writing?: boolean }) {
  const rawBlocks = useMemo(() => splitMarkdown(text), [text]);
  const last = rawBlocks[rawBlocks.length - 1] ?? "";
  const waiting = Boolean(writing && OPEN_PICTURE_RE.test(last));
  const blocks = useMemo(() => {
    if (!waiting) return rawBlocks;
    const copy = rawBlocks.slice();
    copy[copy.length - 1] = last.replace(OPEN_PICTURE_RE, "");
    return copy;
  }, [rawBlocks, waiting, last]);
  return (
    <div className="prose">
      {blocks.map((block, idx) => (
        <Block key={idx} text={block} />
      ))}
      {waiting && <PicturePlaceholder />}
    </div>
  );
});
