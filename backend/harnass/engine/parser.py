"""Incremental thinking/content stream parser and self-healing tool-call repair."""

from __future__ import annotations

import ast
import json
import re
from typing import Any

from harnass.engine.tool_schemas import PARAMETERS, TEXT_ARGUMENTS, tool_name
from harnass.models import ModelDialect, ParsedModelOutput, ToolCall


_THINK_OPEN_TAGS = (
    ("<|channel>thought\n", "<channel|>"),
    ("<|channel>thought", "<channel|>"),
    ("<ifm|think>", "</ifm|think>"),
    ("<think>", "</think>"),
)
_TOOL_OPEN_TAGS = (
    ("<|tool_call>", "<tool_call|>"),
    ("<ifm|tool_calls>", "</ifm|tool_calls>"),
    ("<tool_call>", "</tool_call>"),
)
_ALL_OPEN_TAGS = tuple(
    [(o, c, "think") for o, c in _THINK_OPEN_TAGS]
    + [(o, c, "tool") for o, c in _TOOL_OPEN_TAGS]
)
_ALL_TAG_PREFIXES = tuple(
    [o for o, _, _ in _ALL_OPEN_TAGS] + [c for _, c, _ in _ALL_OPEN_TAGS]
)
_MAX_TAG_LEN = max(len(t) for t in _ALL_TAG_PREFIXES)
_THINK_CLOSE_TAGS = tuple(dict.fromkeys(c for _, c in _THINK_OPEN_TAGS))
_VISIBLE_MODE_TAGS = (*(o for o, _, _ in _ALL_OPEN_TAGS), *_THINK_CLOSE_TAGS)

_GEMMA_CALL_RE = re.compile(
    r"<\|tool_call>call:([A-Za-z0-9_.\-]+)\s*(\{.*?\}|\(.*?\))\s*<tool_call\|>",
    re.DOTALL,
)
_XML_TOOL_RE = re.compile(
    r"<tool_call>\s*(.*?)\s*</tool_call>",
    re.DOTALL,
)
_QWEN_FN_TAG_RE = re.compile(
    r"<function=([A-Za-z0-9_.\-]+)>(.*?)</function>",
    re.DOTALL,
)
_QWEN_PARAM_TAG_RE = re.compile(
    r"<parameter=([A-Za-z0-9_.\-]+)>(.*?)</parameter>",
    re.DOTALL,
)
# GLM models write `<tool_call>run<arg_key>command</arg_key><arg_value>ls</arg_value></tool_call>`
_GLM_CALL_RE = re.compile(r"([A-Za-z_][\w.\-]*)\s*(<arg_key>.*)?", re.DOTALL)
_GLM_ARG_RE = re.compile(r"<arg_key>(.*?)</arg_key>\s*<arg_value>(.*?)</arg_value>", re.DOTALL)
# How an argument begins, how it ends, and what comes before the next one
_LEFTOVER_FORMS = (
    ("<arg_value>", "</arg_value>", re.compile(r"\s*<arg_key>([^<]*)</arg_key>\s*<arg_value>")),
    ("<parameter", "</parameter>", re.compile(r"\s*<parameter=([^>]*)>")),
)
_END_OF_CALL_RE = re.compile(r"\s*(?:</function>)?\s*(?:</tool_call>)?\s*")
# Whole calls at the very end of the thinking
_CALLS_AT_THE_END_RE = re.compile(
    r"(?:(?:<tool_call>(?:(?!</?tool_call>).)*</tool_call>|<\|tool_call>(?:(?!<tool_call\|>).)*<tool_call\|>)\s*)+\Z",
    re.DOTALL,
)
_GEMMA_STR_TOKEN_RE = re.compile(r'<\|"\|>(.*?)<\|"\|>', re.DOTALL)
_IFM_TOOL_RE = re.compile(
    r"<ifm\|tool_calls>\s*(.*?)\s*</ifm\|tool_calls>",
    re.DOTALL,
)
_CODE_BLOCK_RE = re.compile(r"^[ \t]*```[\w-]*[ \t]*\n(.*?)^[ \t]*```[ \t]*$", re.DOTALL | re.MULTILINE)
_THINK_STRIP_RE = re.compile(
    r"<\|channel>thought\n?.*?<channel\|>|<ifm\|think>.*?</ifm\|think>|<think>.*?</think>",
    re.DOTALL,
)
_THOUGHT_PREFIX = "THOUGHT:"
_THOUGHT_LINE_RE = re.compile(r"(?:^|\n)THOUGHT:[ \t]*")


def _trailing_partial_tag_len(text: str, candidates: tuple[str, ...]) -> int:
    """Return length of any trailing suffix that is a proper prefix of a known tag."""
    max_check = min(len(text), _MAX_TAG_LEN - 1)
    for size in range(max_check, 0, -1):
        suffix = text[-size:]
        if any(tag.startswith(suffix) for tag in candidates):
            return size
    return 0


def _trailing_thought_prefix_len(text: str) -> int:
    """Hold partial `THOUGHT:` prefix at start of line so split chunks do not leak."""
    line_start = text.rfind("\n") + 1
    tail_line = text[line_start:]
    if tail_line and len(tail_line) < len(_THOUGHT_PREFIX) and _THOUGHT_PREFIX.startswith(tail_line):
        return len(tail_line)
    return 0


class StreamSegmenter:
    """Incremental state machine separating thinking and inline tool tags from visible text."""

    def __init__(self, dialect: ModelDialect = ModelDialect.GENERIC_OPENAI) -> None:
        self.dialect = dialect
        self._buf = ""
        self._mode: str = "visible"  # "visible" | "think" | "think_para" | "tool"
        self._close_tag = ""
        self._shown = ""  # visible text handed out so far
        self._thought = False
        self._recalled = ""

    def take_recalled(self) -> str:
        """Return visible text that turned out to be thinking and must be taken back.

        Some chat templates write the opening tag themselves, so the model only sends the
        closing one. Until it arrives, its thinking looks like a normal answer.
        """
        recalled, self._recalled = self._recalled, ""
        return recalled

    def _lone_close_tag(self) -> tuple[int, str] | None:
        """Find a closing think tag that ends thinking which was never opened."""
        if self._thought:
            return None
        opened = [pos for tag, _, _ in _ALL_OPEN_TAGS if (pos := self._buf.find(tag)) != -1]
        found = [(self._buf.find(tag), tag) for tag in _THINK_CLOSE_TAGS]
        for idx, tag in sorted(f for f in found if f[0] != -1):
            if opened and min(opened) < idx:
                return None
            before = self._shown + self._buf[:idx]
            after = self._buf[idx + len(tag) :]
            quoted = before.endswith("`") or before.count("```") % 2 == 1
            alone = before.endswith("\n") or not before or after[:1] in ("", "\n")
            if alone and not quoted:
                return idx, tag
        return None

    def feed(self, text: str) -> tuple[str, str]:
        """Consume a content delta and emit `(visible_content_delta, thinking_delta)`."""
        if not text:
            return "", ""
        self._buf += text
        out_content: list[str] = []
        out_think: list[str] = []

        while self._buf:
            if self._mode == "visible" and (lone := self._lone_close_tag()):
                idx, tag = lone
                self._recalled = self._shown
                out_think.append(self._shown + "".join(out_content) + self._buf[:idx])
                out_content.clear()
                self._shown = ""
                self._buf = self._buf[idx + len(tag) :].lstrip("\n")
                self._thought = True
                continue

            if self._mode in ("think", "tool"):
                idx = self._buf.find(self._close_tag)
                if idx != -1:
                    if self._mode == "think":
                        out_think.append(self._buf[:idx])
                    self._buf = self._buf[idx + len(self._close_tag) :]
                    self._mode = "visible"
                    self._close_tag = ""
                    continue
                hold = _trailing_partial_tag_len(self._buf, (self._close_tag,))
                if hold:
                    emit = self._buf[:-hold]
                    self._buf = self._buf[-hold:]
                    if emit and self._mode == "think":
                        out_think.append(emit)
                    break
                if self._mode == "think":
                    out_think.append(self._buf)
                self._buf = ""
                break

            if self._mode == "think_para":
                para_idx = self._buf.find("\n\n")
                tag_idx = -1
                for open_tag, _, _ in _ALL_OPEN_TAGS:
                    pos = self._buf.find(open_tag)
                    if pos != -1 and (tag_idx == -1 or pos < tag_idx):
                        tag_idx = pos

                if para_idx != -1 and (tag_idx == -1 or para_idx < tag_idx):
                    chunk = _THOUGHT_LINE_RE.sub(
                        lambda m: "\n" if m.group(0).startswith("\n") else "",
                        self._buf[:para_idx],
                    )
                    if chunk:
                        out_think.append(chunk)
                    self._buf = self._buf[para_idx + 2 :]
                    self._mode = "visible"
                    continue

                if tag_idx != -1:
                    chunk = _THOUGHT_LINE_RE.sub(
                        lambda m: "\n" if m.group(0).startswith("\n") else "",
                        self._buf[:tag_idx],
                    )
                    if chunk:
                        out_think.append(chunk)
                    self._buf = self._buf[tag_idx:]
                    self._mode = "visible"
                    continue

                hold_nl = 1 if self._buf.endswith("\n") else 0
                hold_tag = _trailing_partial_tag_len(
                    self._buf, tuple(o for o, _, _ in _ALL_OPEN_TAGS)
                )
                hold = max(hold_nl, hold_tag)
                if hold:
                    emit = self._buf[:-hold]
                    self._buf = self._buf[-hold:]
                    if emit:
                        out_think.append(
                            _THOUGHT_LINE_RE.sub(
                                lambda m: "\n" if m.group(0).startswith("\n") else "",
                                emit,
                            )
                        )
                    break

                out_think.append(
                    _THOUGHT_LINE_RE.sub(
                        lambda m: "\n" if m.group(0).startswith("\n") else "",
                        self._buf,
                    )
                )
                self._buf = ""
                break

            # Visible mode: look for earliest opening tag or line-start `THOUGHT:` block
            earliest_idx = -1
            matched_open = ""
            matched_close = ""
            matched_mode = "visible"
            for open_tag, close_tag, mode in _ALL_OPEN_TAGS:
                pos = self._buf.find(open_tag)
                if pos != -1 and (earliest_idx == -1 or pos < earliest_idx):
                    earliest_idx = pos
                    matched_open = open_tag
                    matched_close = close_tag
                    matched_mode = mode

            thought_match = _THOUGHT_LINE_RE.search(self._buf)
            if thought_match is not None and (
                earliest_idx == -1 or thought_match.start() < earliest_idx
            ):
                if thought_match.start() > 0:
                    out_content.append(self._buf[: thought_match.start()])
                self._buf = self._buf[thought_match.end() :]
                self._mode = "think_para"
                self._close_tag = ""
                continue

            if earliest_idx != -1:
                if earliest_idx > 0:
                    out_content.append(self._buf[:earliest_idx])
                self._buf = self._buf[earliest_idx + len(matched_open) :]
                self._mode = matched_mode
                self._close_tag = matched_close
                continue

            hold_tag = _trailing_partial_tag_len(self._buf, _VISIBLE_MODE_TAGS)
            hold_thought = _trailing_thought_prefix_len(self._buf)
            hold = max(hold_tag, hold_thought)
            if hold:
                emit = self._buf[:-hold]
                self._buf = self._buf[-hold:]
                if emit:
                    out_content.append(emit)
                break

            out_content.append(self._buf)
            self._buf = ""
            break

        visible = "".join(out_content)
        self._shown += visible
        self._thought |= bool(out_think)
        return visible, "".join(out_think)

    def flush(self) -> tuple[str, str]:
        """Flush any buffered trailing characters at end of stream."""
        if not self._buf:
            return "", ""
        rem = self._buf
        self._buf = ""
        if self._mode in ("think", "think_para"):
            cleaned = (
                _THOUGHT_LINE_RE.sub(
                    lambda m: "\n" if m.group(0).startswith("\n") else "",
                    rem,
                )
                if self._mode == "think_para"
                else rem
            )
            return "", cleaned
        if self._mode == "tool":
            return "", ""
        return rem, ""


def _quote_bare_keys(raw: str) -> str:
    """Quote unquoted JS-style object keys `{path: "a"}` outside string literals."""
    out: list[str] = []
    i = 0
    n = len(raw)
    in_str = False
    quote_ch = ""
    while i < n:
        ch = raw[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(raw[i + 1])
                i += 2
                continue
            if ch == quote_ch:
                in_str = False
            i += 1
            continue
        if ch in ('"', "'"):
            in_str = True
            quote_ch = ch
            out.append(ch)
            i += 1
            continue
        if ch in ("{", ","):
            out.append(ch)
            i += 1
            while i < n and raw[i].isspace():
                out.append(raw[i])
                i += 1
            # Check for bare identifier followed by ':'
            m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)\s*:", raw[i:])
            if m:
                out.append(f'"{m.group(1)}":')
                i += len(m.group(0))
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def repair_json_args(raw: str) -> tuple[dict[str, Any], bool, str | None]:
    """Parse tool arguments JSON with deterministic repair for common local LLM errors."""
    text = raw.strip()
    if not text:
        return {}, False, None

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed, False, None
    except json.JSONDecodeError:
        pass

    reasons: list[str] = []
    candidate = text

    # Convert Gemma 4 `<|"|>...<|"|>` special string tokens into standard JSON strings
    if '<|"|>' in candidate:
        candidate = _GEMMA_STR_TOKEN_RE.sub(
            lambda m: json.dumps(m.group(1)), candidate
        )
        reasons.append("gemma4_string_tokens")

    # Strip markdown code fences if wrapped
    if candidate.startswith("```"):
        candidate = re.sub(r"^```[A-Za-z0-9_-]*\s*", "", candidate)
        candidate = re.sub(r"\s*```$", "", candidate).strip()
        reasons.append("stripped_code_fence")

    # Remove trailing commas before } or ]
    no_trailing = re.sub(r",\s*([}\]])", r"\1", candidate)
    if no_trailing != candidate:
        candidate = no_trailing
        reasons.append("removed_trailing_comma")

    # Try clean JSON after basic repairs
    try:
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            return parsed, True, "+".join(reasons) or "json_repaired"
    except json.JSONDecodeError:
        pass

    # Quote bare keys like Gemma 4's {path: "foo.py", start_line: 1}
    quoted = _quote_bare_keys(candidate)
    if quoted != candidate:
        reasons.append("quoted_bare_keys")
        try:
            parsed = json.loads(quoted)
            if isinstance(parsed, dict):
                return parsed, True, "+".join(reasons)
        except json.JSONDecodeError:
            pass

    # Safe Python dict literal fallback (single quotes, True/False/None)
    try:
        py_val = ast.literal_eval(quoted)
        if isinstance(py_val, dict):
            reasons.append("python_literal_eval")
            return py_val, True, "+".join(reasons)
    except (SyntaxError, ValueError):
        pass

    return {"_raw": raw}, True, "unparseable_args_fallback"


def _parse_python_kwargs(inner: str) -> tuple[dict[str, Any], str | None]:
    """Safely parse Gemma 4 degraded kwargs `arg1='val', arg2=10` using AST only."""
    try:
        expr = ast.parse(f"_fn{inner}", mode="eval")
    except SyntaxError:
        return {"_raw": inner}, "gemma4_kwargs_syntax_fallback"
    if not isinstance(expr.body, ast.Call):
        return {"_raw": inner}, "gemma4_kwargs_not_call"

    args_dict: dict[str, Any] = {}
    for kw in expr.body.keywords:
        if kw.arg is None:
            continue
        try:
            args_dict[kw.arg] = ast.literal_eval(kw.value)
        except (ValueError, SyntaxError):
            args_dict[kw.arg] = ast.unparse(kw.value)
    if expr.body.args and not args_dict:
        # Positional fallback e.g. fs_read("foo.py")
        args_dict["_positional"] = [
            ast.literal_eval(a) if isinstance(a, ast.Constant) else ast.unparse(a)
            for a in expr.body.args
        ]
    return args_dict, "gemma4_kwargs_to_json"


def _normalize_tool_dict(
    item: dict[str, Any], idx: int
) -> ToolCall | None:
    """Convert an OpenAI/XML/IFM parsed dict into a normalized ToolCall."""
    if "function" in item and isinstance(item["function"], dict):
        fn = item["function"]
        name = str(fn.get("name", "")).strip()
        raw_args = fn.get("arguments", {})
    else:
        name = str(item.get("name", "")).strip()
        raw_args = item.get("arguments", item.get("parameters", {}))

    if not name:
        return None

    repaired = False
    repair_reason: str | None = None
    if isinstance(raw_args, dict):
        args = raw_args
    elif isinstance(raw_args, str):
        args, repaired, repair_reason = repair_json_args(raw_args)
    else:
        args = {}

    return ToolCall(
        id=str(item.get("id") or f"call_{idx}"),
        name=name,
        arguments=args,
        raw_text=json.dumps(item, ensure_ascii=False),
        repaired=repaired,
        repair_reason=repair_reason,
    )


def _is_json_value(val: Any) -> bool:
    if val is None or isinstance(val, (bool, int, float, str)):
        return True
    if isinstance(val, (list, tuple)):
        return all(_is_json_value(x) for x in val)
    if isinstance(val, dict):
        return all(isinstance(k, str) and _is_json_value(v) for k, v in val.items())
    return False


def _call_from_code(line: ast.stmt) -> ToolCall | None:
    """Read `edit("cart.py", "old text", "new text")`, if it is nothing but the call of a tool."""
    call = line.value if isinstance(line, ast.Expr) else None
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
        return None
    name = tool_name(call.func.id)
    if name not in PARAMETERS:
        return None
    order = PARAMETERS[name]
    if name == "edit" and len(call.args) + len(call.keywords) == 2:
        order = ("path", "new")
    given = [*zip(order, call.args, strict=False), *((kw.arg, kw.value) for kw in call.keywords)]
    if not given or len(call.args) > len(order) or any(key not in PARAMETERS[name] for key, _ in given):
        return None
    try:
        arguments = {str(key): ast.literal_eval(value) for key, value in given}
    except ValueError:  # a variable, so it belongs to a program
        return None
    if not _is_json_value(arguments):
        return None
    return ToolCall(id="", name=name, arguments=arguments, repaired=True, repair_reason="call_written_as_code")


_PATH_SO_FAR = re.compile(r'"path"\s*:\s*"((?:[^"\\]|\\.)*)"')
_LINE_SO_FAR = re.compile(r"(?<!\\)(?:\\\\)*\\n")


def what_is_written(deltas: list[dict[str, Any]]) -> dict[str, Any]:
    """Tell from the pieces of a call that is not finished yet what it is for, and how long its text is so far."""
    index = deltas[-1].get("index", 0)
    parts = [d.get("function") or {} for d in deltas if d.get("index", 0) == index]
    name = next((p["name"] for p in parts if p.get("name")), "")
    text = "".join(p["arguments"] for p in parts if isinstance(p.get("arguments"), str))
    path = _PATH_SO_FAR.search(text[:4000])
    return {
        "tool": tool_name(name),
        "target": path[1] if path else "",
        "lines": len(_LINE_SO_FAR.findall(text.partition('"new"')[2])),
    }


def take_written_calls(answer: str) -> tuple[list[ToolCall], str]:
    """Find tool calls that a model wrote as code in place of calling, and return the text without them.

    Small models do that and think that something has happened. Only a block that holds nothing
    else counts, so that an example for the user is never run.
    """
    calls: list[ToolCall] = []

    def _take(block: re.Match[str]) -> str:
        try:
            found = [_call_from_code(line) for line in ast.parse(block[1]).body]
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return block[0]
        if not found or None in found:
            return block[0]
        calls.extend(tc for tc in found if tc)
        return ""

    return calls, _CODE_BLOCK_RE.sub(_take, answer)


def merge_tool_call_deltas(deltas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Assemble streamed OpenAI/Anthropic `tool_calls` delta fragments by index."""
    by_idx: dict[int, dict[str, Any]] = {}
    for delta in deltas:
        idx = int(delta.get("index", 0))
        entry = by_idx.setdefault(
            idx,
            {
                "id": delta.get("id") or f"call_{idx}",
                "type": "function",
                "function": {"name": "", "arguments": ""},
            },
        )
        if delta.get("id"):
            entry["id"] = delta["id"]
        fn = delta.get("function") or {}
        if fn.get("name"):
            entry["function"]["name"] += fn["name"]
        if fn.get("arguments"):
            entry["function"]["arguments"] += fn["arguments"]
    return [by_idx[k] for k in sorted(by_idx)]


def extract_intent_and_diagnosis(visible_text: str) -> tuple[str | None, str | None]:
    """Extract concise 1-line intent and optional mistake diagnosis from model prose."""
    lines = [ln.strip() for ln in visible_text.splitlines() if ln.strip()]
    if not lines:
        return None, None

    diagnosis: str | None = None
    intent_candidates: list[str] = []
    for ln in lines:
        lower = ln.lower()
        if lower.startswith(("mistake:", "diagnosis:", "error cause:", "root cause:")):
            diagnosis = ln.split(":", 1)[1].strip() or ln
        elif not ln.startswith("```"):
            intent_candidates.append(ln)

    intent = intent_candidates[-1][:180] if intent_candidates else None
    return intent, diagnosis


def _split_leftovers(value: str) -> tuple[str, dict[str, str]] | None:
    """Cut `app.js</arg_value><arg_key>limit</arg_key><arg_value>20` into `app.js` and what follows."""
    for opening, closing, next_one in _LEFTOVER_FORMS:
        own, found, rest = value.partition(closing)
        if not found or opening in own:
            continue  # in a file about such calls, every tag has its counterpart
        more: dict[str, str] = {}
        while following := next_one.match(rest):
            text, _, rest = rest[following.end() :].partition(closing)
            if opening in text:
                return None
            if opening == "<parameter":  # here the line breaks next to the tags are not part of it
                text = text.removeprefix("\n").removesuffix("\n")
            more[following[1].strip()] = text
        return (own, more) if _END_OF_CALL_RE.fullmatch(rest) else None
    return None


def _without_leftovers(call: ToolCall) -> ToolCall:
    """Repair a call whose arguments hold tags of the way GLM or Qwen models write one.

    A service hands them over like that when its own reader misses the first tag.
    """
    clean: dict[str, Any] = {}
    for key, value in call.arguments.items():
        parts = _split_leftovers(value) if isinstance(value, str) and "</" in value else None
        if parts is None:
            clean[key] = value
            continue
        own, more = parts
        clean[key] = own if key in TEXT_ARGUMENTS else own.strip()
        for name, text in more.items():
            if name not in call.arguments:
                clean[name] = _glm_value(name, text)
    if clean != call.arguments:
        call.arguments, call.repaired, call.repair_reason = clean, True, "leftover_tags"
    return call


def _glm_value(key: str, value: str) -> Any:
    """Only what is not text is JSON."""
    if key in TEXT_ARGUMENTS:
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value.strip()


def _call_of_glm(name: str, body: str, number: int, raw: str) -> ToolCall:
    """Read one call the way GLM models write it."""
    arguments = {found[1].strip(): _glm_value(found[1].strip(), found[2]) for found in _GLM_ARG_RE.finditer(body)}
    return ToolCall(
        id=f"call_glm_{number}", name=name, arguments=arguments, raw_text=raw, repaired=True, repair_reason="glm_tool_call"
    )


def parse_model_output(
    raw_content: str,
    api_thinking: str = "",
    api_tool_call_deltas: list[dict[str, Any]] | None = None,
    dialect: ModelDialect = ModelDialect.GENERIC_OPENAI,
    calls_as_code: bool = False,
) -> ParsedModelOutput:
    """Normalize thinking, visible content, tool calls, and intent across all 5 dialects.

    With `calls_as_code`, code blocks that only call tools count as tool calls too.
    """
    segmenter = StreamSegmenter(dialect=dialect)
    vis, tag_think = segmenter.feed(raw_content)
    rem_vis, rem_think = segmenter.flush()
    visible_with_tools = vis + rem_vis
    combined_think = "\n".join(
        part.strip() for part in (api_thinking, tag_think + rem_think) if part.strip()
    )

    tool_calls: list[ToolCall] = []

    # 1. Native API tool_calls
    if api_tool_call_deltas:
        merged = merge_tool_call_deltas(api_tool_call_deltas)
        for idx, item in enumerate(merged):
            tc = _normalize_tool_dict(item, idx)
            if tc is not None:
                tool_calls.append(tc)

    # 2. Inline fallback parsers run against thinking-stripped raw content
    # (StreamSegmenter hides tool tags from `visible_with_tools` during live UI streaming).
    cleaned_visible = visible_with_tools.strip()
    tool_search_source = _THINK_STRIP_RE.sub("", raw_content)
    if not tool_calls:
        # 2a. Gemma 4 `<|tool_call>call:name{...}<tool_call|>` or `(k=v)`
        for idx, m in enumerate(_GEMMA_CALL_RE.finditer(tool_search_source)):
            name, body = m.group(1), m.group(2).strip()
            if body.startswith("{"):
                args, repaired, reason = repair_json_args(body)
                if not repaired:
                    repaired = True
                    reason = "gemma4_call_block"
            else:
                args, reason = _parse_python_kwargs(body)
                repaired = True
            tool_calls.append(
                ToolCall(
                    id=f"call_gemma_{idx}",
                    name=name,
                    arguments=args,
                    raw_text=m.group(0),
                    repaired=repaired,
                    repair_reason=reason,
                )
            )

    if not tool_calls:
        # 2b. Qwen XML `<tool_call>{...}</tool_call>` or `<function=name><parameter=k>v</parameter></function>`
        for idx, m in enumerate(_XML_TOOL_RE.finditer(tool_search_source)):
            inner = m.group(1)
            fn_match = _QWEN_FN_TAG_RE.search(inner)
            if fn_match:
                fn_name = fn_match.group(1).strip()
                fn_body = fn_match.group(2)
                params: dict[str, Any] = {}
                for pm in _QWEN_PARAM_TAG_RE.finditer(fn_body):
                    pk = pm.group(1).strip()
                    if pk in TEXT_ARGUMENTS:  # only the line breaks next to the tags are not part of it
                        params[pk] = pm.group(2).removeprefix("\n").removesuffix("\n")
                        continue
                    pv_raw = pm.group(2).strip()
                    try:
                        params[pk] = json.loads(pv_raw)
                    except json.JSONDecodeError:
                        params[pk] = pv_raw
                tool_calls.append(
                    ToolCall(
                        id=f"call_qwen_xml_{idx}",
                        name=fn_name,
                        arguments=params,
                        raw_text=m.group(0),
                        repaired=True,
                        repair_reason="qwen_xml_parameter_tags",
                    )
                )
                continue
            if glm := _GLM_CALL_RE.fullmatch(inner):
                tool_calls.append(_call_of_glm(glm[1], glm[2] or "", idx, m.group(0)))
                continue
            raw_obj, _, _ = repair_json_args(inner)
            if "name" in raw_obj or "function" in raw_obj:
                tc = _normalize_tool_dict(raw_obj, idx)
                if tc is not None:
                    tc.repaired = True
                    tc.repair_reason = tc.repair_reason or "qwen_xml_tool_call"
                    tool_calls.append(tc)

    if not tool_calls:
        # 2c. IFM K2-Horizon `<ifm|tool_calls>...</ifm|tool_calls>`
        for m in _IFM_TOOL_RE.finditer(tool_search_source):
            body = m.group(1).strip()
            parsed_items: list[dict[str, Any]] = []
            try:
                loaded = json.loads(body)
                if isinstance(loaded, list):
                    parsed_items = [x for x in loaded if isinstance(x, dict)]
                elif isinstance(loaded, dict):
                    parsed_items = [loaded]
            except json.JSONDecodeError:
                obj, _, _ = repair_json_args(body)
                if "name" in obj or "function" in obj:
                    parsed_items = [obj]
            for idx, item in enumerate(parsed_items):
                tc = _normalize_tool_dict(item, idx)
                if tc is not None:
                    tc.repaired = True
                    tc.repair_reason = tc.repair_reason or "ifm_tool_calls"
                    tool_calls.append(tc)

    # Strip any residual thinking/tool tags from visible text
    cleaned_visible = _GEMMA_CALL_RE.sub("", cleaned_visible)
    cleaned_visible = _XML_TOOL_RE.sub("", cleaned_visible)
    cleaned_visible = _IFM_TOOL_RE.sub("", cleaned_visible)
    cleaned_visible = _THINK_STRIP_RE.sub("", cleaned_visible).strip()
    if calls_as_code and not tool_calls:
        tool_calls, cleaned_visible = take_written_calls(cleaned_visible)
        cleaned_visible = cleaned_visible.strip()
    if not tool_calls and not cleaned_visible and (found := _CALLS_AT_THE_END_RE.search(combined_think)):
        # The model wrote its next step into the thinking, and nothing after it. It means that step
        tool_calls = parse_model_output(found[0], dialect=dialect).tool_calls
        if tool_calls:
            combined_think = combined_think[: found.start()].rstrip()
    intent, diagnosis = extract_intent_and_diagnosis(cleaned_visible)

    return ParsedModelOutput(
        thinking=combined_think,
        content=cleaned_visible,
        tool_calls=[_without_leftovers(call) for call in tool_calls],
        intent=intent,
        mistake_diagnosis=diagnosis,
        raw_content=raw_content,
    )
