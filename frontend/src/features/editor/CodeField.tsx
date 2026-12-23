import { type KeyboardEvent, type Ref, useEffect, useImperativeHandle, useLayoutEffect, useRef } from "react";
import { Colouring } from "./colouring";
import type { Language } from "./languages";
import * as ops from "./textOps";

export interface CodeFieldApi {
  focus: () => void;
  value: () => string;
  selection: () => [number, number];
  /** Select a part and scroll it into view. With `keepFocus` the focus stays where it is. */
  select: (from: number, to: number) => void;
  /** Replace a part, so that Ctrl+Z brings it back. The focus returns to where it was. */
  replace: (from: number, to: number, text: string) => void;
  /** Mark these places, such as the hits of a search */
  mark: (places: [number, number][], current: number) => void;
}

/** Change text the way typing does, which keeps the undo history of the browser. */
function insert(field: HTMLTextAreaElement, from: number, to: number, text: string) {
  field.focus({ preventScroll: true });
  field.setSelectionRange(from, to);
  const done = document.execCommand?.(text ? "insertText" : "delete", false, text);
  if (!done) {
    field.setRangeText(text, from, to, "end");
    field.dispatchEvent(new Event("input", { bubbles: true }));
  }
}

/** A rectangle for each part of the text between two places, measured in the coloured lines. */
function rectsOf(layer: HTMLElement, value: string, from: number, to: number): DOMRect[] {
  const [line, column] = ops.lineAndColumn(value, from);
  const node = layer.children[line - 1];
  if (!node || !document.createRange().getBoundingClientRect) return [];
  const range = document.createRange();
  const start = column - 1;
  const end = start + Math.max(0, to - from);
  const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
  let at = 0;
  let begun = false;
  let last: Node | null = null;
  for (let text = walker.nextNode() as Text | null; text; text = walker.nextNode() as Text | null) {
    const next = at + text.length;
    if (!begun && start <= next) {
      range.setStart(text, start - at);
      begun = true;
    }
    if (begun && end <= next) {
      range.setEnd(text, end - at);
      return [...range.getClientRects()];
    }
    at = next;
    last = text;
  }
  if (!begun || !last) return [node.getBoundingClientRect()];
  range.setEnd(last, (last as Text).length);
  return [...range.getClientRects()];
}

const MAX_MARKS = 500;

export function CodeField({
  text,
  language,
  label,
  readOnly = false,
  shown = true,
  onChange,
  onCursor,
  apiRef,
}: {
  /** The content. A change from outside replaces what the field holds. */
  text: string;
  language: Language;
  label: string;
  readOnly?: boolean;
  /** False while another tab is in front */
  shown?: boolean;
  onChange: (text: string) => void;
  onCursor?: (line: number, column: number) => void;
  apiRef?: Ref<CodeFieldApi>;
}) {
  const scroller = useRef<HTMLDivElement | null>(null);
  const field = useRef<HTMLTextAreaElement | null>(null);
  const layer = useRef<HTMLPreElement | null>(null);
  const body = useRef<HTMLDivElement | null>(null);
  const numbers = useRef<HTMLDivElement | null>(null);
  const marks = useRef<HTMLDivElement | null>(null);
  const brackets = useRef<HTMLDivElement | null>(null);
  const colouring = useRef<Colouring | null>(null);
  const known = useRef(text);
  const count = useRef(0);
  const place = useRef({ top: 0, left: 0 });
  const found = useRef<{ places: [number, number][]; current: number }>({ places: [], current: -1 });
  const leaving = useRef(false);

  const draw = (value: string) => {
    colouring.current?.show(value, language.id);
    // A width that is told is far quicker than one that the browser finds in thousands of lines
    body.current!.style.width = `calc(${colouring.current?.columns ?? 0}ch + 64px)`;
    let lines = 1;
    for (let i = value.indexOf("\n"); i >= 0; i = value.indexOf("\n", i + 1)) lines++;
    if (lines !== count.current && numbers.current) {
      count.current = lines;
      numbers.current.style.width = `calc(${Math.max(3, String(lines).length)}ch + 28px)`;
      numbers.current.style.height = `calc(${lines * 20 + 8}px + 40vh)`;
      number(true);
    }
  };

  /** Only the numbers near what is seen are there, so a long file costs no more than a short one */
  const number = (again = false) => {
    const column = numbers.current?.firstElementChild as HTMLElement | null;
    const view = scroller.current;
    if (!column || !view) return;
    const top = Math.floor(view.scrollTop / 20);
    const first = Math.max(0, top - (top % 50) - 50);
    if (!again && column.dataset.first === String(first)) return;
    const last = Math.min(count.current, first + 150 + Math.ceil((view.clientHeight || 800) / 20));
    column.dataset.first = String(first);
    column.style.top = `${first * 20 + 8}px`;
    column.textContent = Array.from({ length: last - first }, (_, i) => first + i + 1).join("\n");
  };

  const boxes = (into: HTMLElement | null, places: [number, number][], current: number) => {
    const code = layer.current;
    const value = field.current?.value ?? "";
    if (!into || !code) return;
    into.textContent = "";
    if (places.length === 0) return;
    const base = into.getBoundingClientRect();
    const first = Math.max(0, Math.min(current - MAX_MARKS / 2, places.length - MAX_MARKS));
    places.slice(first, first + MAX_MARKS).forEach(([from, to], i) => {
      for (const r of rectsOf(code, value, from, to)) {
        const box = document.createElement("span");
        if (first + i === current) box.className = "current";
        box.style.cssText = `left:${r.left - base.left}px;top:${r.top - base.top}px;width:${r.width}px;height:${r.height}px`;
        into.appendChild(box);
      }
    });
  };

  /** Scroll so that a place in the text can be seen */
  const reveal = (from: number, to: number) => {
    const view = scroller.current;
    const value = field.current?.value;
    if (!view || value === undefined || !layer.current) return;
    const end = value.slice(from, to).indexOf("\n");
    const rect = rectsOf(layer.current, value, from, end < 0 ? to : from + end)[0];
    if (!rect) return;
    const box = view.getBoundingClientRect();
    const gutter = numbers.current?.offsetWidth ?? 0;
    if (rect.top < box.top + 20 || rect.bottom > box.bottom - 20) {
      view.scrollTop += rect.top - box.top - view.clientHeight / 3;
    }
    if (rect.left < box.left + gutter + 20 || rect.right > box.left + view.clientWidth - 20) {
      view.scrollLeft += rect.left - box.left - gutter - view.clientWidth / 3;
    }
  };

  const caretMoved = () => {
    const ta = field.current;
    if (!ta) return;
    const at = ta.selectionDirection === "backward" ? ta.selectionStart : ta.selectionEnd;
    onCursor?.(...ops.lineAndColumn(ta.value, at));
    const pair = ta.selectionStart === ta.selectionEnd ? ops.matchBrackets(ta.value, at) : null;
    boxes(brackets.current, pair ? pair.map((p) => [p, p + 1] as [number, number]) : [], -1);
  };

  const changed = () => {
    const ta = field.current!;
    known.current = ta.value;
    draw(ta.value);
    // Signs that are wider than counted: the field says so, as it would scroll by itself
    if (ta.scrollWidth > ta.clientWidth + 1) body.current!.style.width = `${ta.scrollWidth + 48}px`;
    onChange(ta.value);
    // Old marks are in the wrong places now
    found.current = { places: [], current: -1 };
    boxes(marks.current, [], -1);
    caretMoved();
  };

  useLayoutEffect(() => {
    colouring.current = new Colouring(layer.current!);
    field.current!.value = known.current;
    field.current!.setSelectionRange(0, 0);
    return () => colouring.current?.close();
  }, []);

  useLayoutEffect(() => {
    const ta = field.current!;
    if (ta.value !== text) {
      const [from, to] = [ta.selectionStart, ta.selectionEnd];
      ta.value = text;
      ta.setSelectionRange(from, to);
    }
    known.current = text;
    draw(text);
  }, [text, language.id]);

  // A hidden element forgets how far it was scrolled
  useLayoutEffect(() => {
    if (!shown) return;
    const ta = field.current!;
    if (ta.scrollWidth > ta.clientWidth + 1) body.current!.style.width = `${ta.scrollWidth + 48}px`;
    scroller.current!.scrollTop = place.current.top;
    scroller.current!.scrollLeft = place.current.left;
    number(true);
    caretMoved();
  }, [shown]);

  useEffect(() => {
    const move = () => {
      if (document.activeElement === field.current) caretMoved();
    };
    document.addEventListener("selectionchange", move);
    return () => document.removeEventListener("selectionchange", move);
  });

  useImperativeHandle(apiRef, () => ({
    focus: () => field.current?.focus({ preventScroll: true }),
    value: () => field.current?.value ?? "",
    selection: () => [field.current?.selectionStart ?? 0, field.current?.selectionEnd ?? 0],
    select: (from, to) => {
      field.current?.setSelectionRange(from, to);
      reveal(from, to);
      caretMoved();
    },
    replace: (from, to, next) => {
      if (readOnly) return;
      const before = document.activeElement as HTMLElement | null;
      insert(field.current!, from, to, next);
      if (before && before !== field.current) before.focus();
    },
    mark: (places, current) => {
      found.current = { places, current };
      boxes(marks.current, places, current);
    },
  }));

  const apply = (change: ops.Change | null) => {
    if (!change) return;
    const ta = field.current!;
    insert(ta, change.from, change.to, change.text);
    ta.setSelectionRange(...change.select);
    reveal(...change.select);
    caretMoved();
  };

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.nativeEvent.isComposing) return;
    const ta = field.current!;
    const { value, selectionStart: start, selectionEnd: end } = ta;
    const ctrl = e.ctrlKey || e.metaKey;
    // After Escape, Tab leaves the field as it does everywhere else
    if (e.key === "Escape") {
      leaving.current = true;
      return;
    }
    const leave = leaving.current;
    if (e.key !== "Shift") leaving.current = false;
    if (readOnly) return;
    let change: ops.Change | null | undefined;
    if (e.key === "Tab" && !ctrl && !e.altKey && !leave) {
      const unit = ops.indentUnit(value, language.id);
      change = e.shiftKey ? ops.untab(value, start, end, unit) : ops.tab(value, start, end, unit);
    } else if (e.key === "Enter" && !ctrl && !e.altKey && !e.shiftKey) {
      change = ops.newline(value, start, end, ops.indentUnit(value, language.id), language.id);
    } else if (ctrl && !e.altKey && (e.key === "/" || e.code === "Slash")) {
      change = language.comment ? ops.toggleComment(value, start, end, language.comment) : null;
    } else return;
    e.preventDefault();
    apply(change);
  };

  return (
    <div
      ref={scroller}
      className="code-field"
      hidden={!shown}
      onScroll={(e) => {
        number();
        if (shown) place.current = { top: e.currentTarget.scrollTop, left: e.currentTarget.scrollLeft };
      }}
    >
      <div ref={numbers} className="code-numbers" aria-hidden="true">
        <div />
      </div>
      <div ref={body} className="code-body">
        <pre ref={layer} className="code-colours" aria-hidden="true" />
        <div ref={marks} className="code-marks" aria-hidden="true" />
        <div ref={brackets} className="code-marks brackets" aria-hidden="true" />
        <textarea
          ref={field}
          aria-label={label}
          aria-description="Tab indents. Press Escape and then Tab to leave the text."
          readOnly={readOnly}
          spellCheck={false}
          autoCapitalize="off"
          autoComplete="off"
          autoCorrect="off"
          wrap="off"
          onInput={changed}
          onBlur={() => (leaving.current = false)}
          onKeyDown={onKeyDown}
          onKeyUp={caretMoved}
          onPointerUp={caretMoved}
          // The field is as large as its text, so it never scrolls by itself
          onScroll={(e) => {
            e.currentTarget.scrollTop = 0;
            e.currentTarget.scrollLeft = 0;
          }}
        />
      </div>
    </div>
  );
}
