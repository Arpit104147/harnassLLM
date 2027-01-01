"""KV-cache-stable prompt assembly, minimal tool schemas, and token estimation."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.constitution import with_constitution
from harnass.engine.extra_tools import EXTRA_TOOLS_NOTE, ExtraTool
from harnass.engine.kept_thoughts import with_thoughts
from harnass.engine.old_animations import without_animations
from harnass.engine.doc_text import in_message
from harnass.engine.recall import with_note
from harnass.engine.repeats import same_results
from harnass.engine.session_start import SessionStart, profile_text
from harnass.engine.tool_schemas import build_tool_schemas
from harnass.models import (
    IMAGE_TOKENS,
    Attachment,
    ChatMessage,
    ContextBreakdown,
    SessionInfo,
    StepRecord,
    ToolCall,
)
from harnass.runtime.browser_runtime import find
from harnass.storage.layout import WorkspaceLayout


_IGNORED_SCAN_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        "graphify-out",
        ".harness",
        "target",
        "dist",
        "build",
        ".mypy_cache",
        ".ruff_cache",
    }
)

_PRIMARY_CODE_EXTENSIONS = frozenset(
    {
        ".py",
        ".pyi",
        ".ts",
        ".tsx",
        ".mts",
        ".cts",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".go",
        ".rs",
        ".java",
        ".kt",
        ".kts",
        ".c",
        ".cpp",
        ".cc",
        ".cxx",
        ".h",
        ".hpp",
        ".cs",
        ".rb",
        ".php",
        ".swift",
        ".scala",
        ".lua",
        ".zig",
        ".ex",
        ".exs",
        ".jl",
        ".vue",
        ".svelte",
        ".astro",
        ".dart",
        ".sh",
        ".bash",
        ".sql",
    }
)


def _blocked_non_code_roots() -> set[Path]:
    home = Path.home().resolve()
    candidates = [
        Path("/"),
        Path("/tmp"),
        Path("/var"),
        Path("/etc"),
        Path("/usr"),
        Path("/home"),
        home,
        home / "Downloads",
        home / "Desktop",
        home / "Documents",
        home / "Pictures",
        home / "Music",
        home / "Videos",
    ]
    out: set[Path] = set()
    for p in candidates:
        with contextlib.suppress(OSError):
            out.add(p.resolve())
    return out


def workspace_has_code(workspace_root: Path | str, *, max_files: int = 250) -> bool:
    """Fast bounded check returning True if workspace contains any primary code file."""
    with contextlib.suppress(OSError):
        ws = Path(workspace_root).expanduser().resolve()
        if not ws.is_dir() or ws in _blocked_non_code_roots():
            return False
        seen = 0
        for _root, dirs, files in os.walk(ws, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d not in _IGNORED_SCAN_DIRS)
            for fname in files:
                seen += 1
                if Path(fname).suffix.lower() in _PRIMARY_CODE_EXTENSIONS:
                    return True
                if seen >= max_files:
                    return False
    return False


_HOST_OS = "Windows" if sys.platform == "win32" else "macOS" if sys.platform == "darwin" else "Ubuntu"
# Models write bash by themselves. Windows PowerShell knows neither && nor heredocs
_SHELL_NOTE = "Shell: PowerShell. " if sys.platform == "win32" else ""
SYSTEM_PROMPT = with_constitution(
    f"{_HOST_OS} coding agent. {_SHELL_NOTE}"
    "Search and read before you edit; reuse helpers, no stubs. "
    "Verify with run. "
    "Ignore `.harness` (files of this app) unless told."
)

CHAT_SYSTEM_PROMPT = with_constitution(
    "Do exactly what the latest message asks, in its language and form. "
    "Be brief and direct."
)

CHAT_SHELL_NOTE = (
    "Shell commands are ON in the user's home folder: call `run` directly for system checks "
    "or requested package installs (installs ask user approval)."
)


def estimate_tokens(text: str) -> int:
    """Fast local subword token approximation (~3.7 chars/token) with zero HTTP latency."""
    if not text:
        return 0
    return max(1, (len(text) * 10 + 36) // 37)


# Text files are cut here so one file cannot fill a small model's whole context
MAX_ATTACHED_TEXT_CHARS = 24_000


def _content_with_attachments(
    text: str, attachments: list[Attachment]
) -> str | list[dict[str, Any]]:
    """Add attached files to a user message: text inline, images as OpenAI content parts."""
    texts = [text]
    images: list[dict[str, Any]] = []
    for item in attachments:
        if item.kind == "document":
            texts.append(in_message(item))
            continue
        try:
            raw = Path(item.path).read_bytes()
        except OSError:
            texts.append(f"[File {item.name} is no longer available]")
            continue
        if item.kind == "image":
            url = f"data:{item.mime};base64,{base64.b64encode(raw).decode('ascii')}"
            images.append({"type": "image_url", "image_url": {"url": url}})
            continue
        if item.use:
            texts.append(in_message(item))
            continue
        body = raw.decode("utf-8", errors="replace")
        if len(body) > MAX_ATTACHED_TEXT_CHARS:
            cut = len(body) - MAX_ATTACHED_TEXT_CHARS
            body = f"{body[:MAX_ATTACHED_TEXT_CHARS]}\n[{cut:,} more characters were left out]"
        texts.append(f"[File: {item.name}]\n{body}")
    joined = "\n\n".join(t for t in texts if t)
    return [{"type": "text", "text": joined}, *images] if images else joined


KEPT_TOOL_PICTURES = 2


def _pictures(message: ChatMessage) -> list[dict[str, Any]]:
    """The pictures of a tool's result as image parts. A tool message itself can only hold text."""
    parts = []
    for item in message.attachments:
        if item.kind != "image":
            continue
        try:
            raw = Path(item.path).read_bytes()
        except OSError:
            continue
        parts.append({"type": "image_url", "image_url": {"url": f"data:{item.mime};base64,{base64.b64encode(raw).decode('ascii')}"}})
    return parts


def _tool_pictures(parts: list[dict[str, Any]]) -> dict[str, Any]:
    return {"role": "user", "content": [{"type": "text", "text": "[The picture the tool took]"}, *parts]}


def _content_tokens(content: Any) -> int:
    if isinstance(content, list):
        return sum(
            estimate_tokens(part.get("text", "")) if part.get("type") == "text" else IMAGE_TOKENS
            for part in content
        )
    return estimate_tokens(str(content or ""))


def _without_image_data(message: dict[str, Any]) -> dict[str, Any]:
    """Copy a message for the debug file, without the pictures' data."""
    if not isinstance(message.get("content"), list):
        return message
    parts = [p if p.get("type") == "text" else {"type": p.get("type")} for p in message["content"]]
    return {**message, "content": parts}


def estimate_messages_tokens(
    messages: list[dict[str, Any]], tools: list[dict[str, Any]]
) -> int:
    """Estimate total tokens across messages and JSON tool schemas."""
    total = estimate_tokens(json.dumps(tools, separators=(",", ":"))) if tools else 0
    for msg in messages:
        total += 6  # role + template framing overhead
        total += _content_tokens(msg.get("content"))
        if msg.get("reasoning_content"):
            total += estimate_tokens(str(msg["reasoning_content"]))
        if msg.get("tool_calls"):
            total += estimate_tokens(
                json.dumps(msg["tool_calls"], separators=(",", ":"))
            )
    return total


def format_handoff_block(steps: list[StepRecord], previous_model: str) -> str:
    """Render concise model-switch handoff context from recent disk steps."""
    if not steps:
        return ""
    lines = [f"[MODEL HANDOFF FROM `{previous_model}` — RECENT STEPS]"]
    for st in steps[-6:]:
        err = f" | Err: {st.error_snippet}" if st.error_snippet else ""
        diag = f" | Mistake: {st.mistake_diagnosis}" if st.mistake_diagnosis else ""
        lines.append(
            f"- Step {st.step_number} ({st.status}): {st.action} `{st.target}` "
            f"— {st.intent}{diag}{err}"
        )
    lines.append("Read `.harness/HANDOFF.md` or `WORKLOG.md` if more history is needed.")
    return "\n".join(lines)


def _answer_open_tool_calls(messages: list[ChatMessage]) -> list[ChatMessage]:
    """Add a placeholder result after any tool call that never got one.

    A crash in the middle of a tool can leave a call open in the saved chat, and strict
    engines then reject every later request in that chat.
    """
    out: list[ChatMessage] = []
    open_calls: dict[str, ToolCall] = {}

    def _close_open_calls() -> None:
        for call_id, tc in open_calls.items():
            out.append(
                ChatMessage(
                    role="tool",
                    name=tc.name,
                    tool_call_id=call_id,
                    content="ERROR: No result was saved; the turn ended before this tool finished.",
                )
            )
        open_calls.clear()

    for msg in messages:
        if msg.role == "tool":
            open_calls.pop(msg.tool_call_id or "", None)
        else:
            _close_open_calls()
        out.append(msg)
        if msg.role == "assistant":
            open_calls.update({tc.id: tc for tc in msg.tool_calls})
    _close_open_calls()
    return out


_LAST_PROMPT_HASH_CACHE: dict[Path, str] = {}


@dataclass(frozen=True)
class AssembledPrompt:
    """Complete outbound message/tool payload plus KV-prefix hash tracking."""

    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    static_prefix_hash: str
    kv_hit_check_hash: str
    full_payload_hash: str
    full_message_count: int
    estimated_tokens: int
    breakdown: ContextBreakdown | None = None

    def tokens_from(self, index: int) -> int:
        """Estimate the tokens from message `index` on, which a cached prefix does not cover."""
        return estimate_messages_tokens(self.messages[index:], [])

    @staticmethod
    def hash_prefix(
        messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> str:
        """Compute deterministic SHA256 prefix hash for KV-cache comparison."""
        raw = json.dumps(
            {"messages": messages, "tools": tools},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:16]


class PromptAssembler:
    """Builds strictly KV-cache-stable prompt payloads (`Slots 0..4`)."""

    @staticmethod
    def format_project_sections(
        project_rules: str = "",
        project_brief: str = "",
    ) -> list[str]:
        """Format non-empty per-project brief & rules blocks for Slot 3."""
        sections: list[str] = []
        if project_brief.strip():
            sections.append(f"[PROJECT BRIEF]\n{project_brief.strip()}")
        if project_rules.strip():
            sections.append(f"[PROJECT RULES — MUST FOLLOW]\n{project_rules.strip()}")
        return sections

    @staticmethod
    def basis(config: HarnessConfig, layout: WorkspaceLayout, session: SessionInfo) -> dict[str, Any]:
        """Return the arguments of `assemble` that stay the same while a session goes on."""
        use_notes = str(layout.workspace_root) not in config.ignored_notes
        is_new = session.last_prefix_len == 0
        profile = profile_text(config) if session.chat_only or config.profile_in_code else ""
        start = SessionStart.of(layout, session.id, use_notes=use_notes, is_new=is_new, profile=profile)
        if start.profile is not None:
            profile = start.profile
        else:
            # A session from before the profile goes on as it did: instructions in Chat, nothing in Code
            profile = config.chat_instructions if session.chat_only else ""
        same = {
            "workspace_root": layout.workspace_root,
            "web_enabled": session.web_enabled,
            "shell_enabled": session.shell_enabled,
            "chat_only": session.chat_only,
            "preserve_thinking": session.preserve_thinking,
            "profile": profile,
            "extra_tools": start.extra_tools,
            "compressed_summary": session.compressed_summary,
        }
        if session.chat_only:
            return same
        rules, brief = layout.read_project_prompts()
        return same | {
            "has_map": start.has_map,
            "explore_enabled": config.explore_tool,
            "browser_enabled": config.browser_tool and find(config.global_config_dir) is not None,
            # A model on another server is usually a big one
            "many_edits": config.benchmark_mode or session.provider == ProviderType.OPENAI_COMPAT,
            "project_notes": "\n\n".join(p for p in (start.notes, start.style_hint) if p),
            "project_rules": rules,
            "project_brief": brief,
        }

    @classmethod
    def assemble(
        cls,
        *,
        workspace_root: Path,
        active_messages: list[ChatMessage],
        web_enabled: bool = False,
        shell_enabled: bool = False,
        chat_only: bool = False,
        has_map: bool = False,
        explore_enabled: bool = False,
        many_edits: bool = False,
        browser_enabled: bool = False,
        extra_tools: Sequence[ExtraTool] = (),
        compressed_summary: str = "",
        archive_manifest: str = "",
        handoff_block: str = "",
        project_notes: str = "",
        project_rules: str = "",
        project_brief: str = "",
        profile: str = "",
        space_instructions: str = "",
        pinned_memory_block: str = "",
        data_enabled: bool = False,
        servers_enabled: bool = False,
        injected_skill_note: str = "",
        preserve_thinking: bool = False,
        thought_letters: int = 0,
        previous_prefix_len: int = 0,
        last_prompt_path: Path | None = None,
    ) -> AssembledPrompt:
        """Assemble Slots 0..4 preserving byte-identical prefix between rollovers."""
        system_prompt = CHAT_SYSTEM_PROMPT if chat_only else SYSTEM_PROMPT
        tools = build_tool_schemas(
            web_enabled=web_enabled,
            chat_only=chat_only,
            has_map=has_map,
            explore_enabled=explore_enabled,
            many_edits=many_edits,
            extra=[t.definition for t in extra_tools],
            shell_enabled=shell_enabled,
            data_enabled=data_enabled,
            servers_enabled=servers_enabled,
            browser_enabled=browser_enabled,
        )
        sys_base_parts = [system_prompt, profile, pinned_memory_block]
        if chat_only and shell_enabled:
            sys_base_parts.append(CHAT_SHELL_NOTE)
        if space_instructions.strip():
            sys_base_parts.append(f"[SPACE INSTRUCTIONS]\n{space_instructions.strip()}")
        if not chat_only:
            sys_base_parts.append(f"CWD: {workspace_root.resolve()} (use relative paths)")
        if extra_tools:
            sys_base_parts.append(EXTRA_TOOLS_NOTE)

        summary_block = (
            f"[COMPRESSED SESSION SUMMARY]\n{compressed_summary.strip()}"
            if compressed_summary.strip()
            else ""
        )

        note_parts: list[str] = []
        if not chat_only:
            note_parts.append(project_notes)
            note_parts.extend(cls.format_project_sections(project_rules, project_brief))
        note_parts.extend([summary_block, archive_manifest, handoff_block])

        parts = [system_prompt, profile, pinned_memory_block]
        if chat_only and shell_enabled:
            parts.append(CHAT_SHELL_NOTE)
        if space_instructions.strip():
            parts.append(f"[SPACE INSTRUCTIONS]\n{space_instructions.strip()}")
        if not chat_only:
            parts.append(f"CWD: {workspace_root.resolve()} (use relative paths)")
            parts.append(project_notes)
            parts.extend(cls.format_project_sections(project_rules, project_brief))
        parts += [EXTRA_TOOLS_NOTE if extra_tools else "", summary_block, archive_manifest, handoff_block]

        outbound: list[dict[str, Any]] = [
            {"role": "system", "content": "\n\n".join(p.strip() for p in parts if p.strip())},
        ]

        active_messages = with_thoughts(same_results(_answer_open_tool_calls(active_messages)), thought_letters)

        # Append active messages deterministically; attach one-turn skill note only
        # to the latest user message if supplied so earlier turns remain byte-identical.
        last_user_idx = -1
        if injected_skill_note.strip():
            for i in range(len(active_messages) - 1, -1, -1):
                if active_messages[i].role == "user":
                    last_user_idx = i
                    break

        skills_toks = 0
        files_toks = 0
        # Pictures that tools took, such as the browser's screenshots. Only the latest few: each one is large
        seen = [
            i for i, m in enumerate(active_messages) if m.role == "tool" and any(a.kind == "image" for a in m.attachments)
        ][-KEPT_TOOL_PICTURES:]
        pictures: list[dict[str, Any]] = []
        for idx, msg in enumerate(active_messages):
            if pictures and msg.role != "tool":
                outbound.append(_tool_pictures(pictures))
                files_toks += len(pictures) * IMAGE_TOKENS
                pictures = []
            if idx in seen:
                pictures += _pictures(msg)
            content_text = without_animations(msg.content) if msg.role == "assistant" else msg.content
            note = msg.skill_note.strip()
            if not note and idx == last_user_idx and injected_skill_note.strip():
                note = injected_skill_note.strip()
            if note and msg.role == "user":
                skills_toks += estimate_tokens(note)
                content_text = with_note(msg.content, note)
            elif note and msg.role == "tool":  # what the app says about this step
                content_text = f"{content_text}\n{note}"

            if msg.role == "user" and msg.attachments:
                with_att = _content_with_attachments(content_text, msg.attachments)
                files_toks += max(0, _content_tokens(with_att) - estimate_tokens(content_text))
                content_payload: str | list[dict[str, Any]] = with_att
            else:
                content_payload = content_text

            payload_msg: dict[str, Any] = {
                "role": msg.role,
                # A research report holds the pages it is from. They are only searched
                "content": content_payload,
            }
            if preserve_thinking and msg.role == "assistant" and msg.thinking.strip():
                payload_msg["reasoning_content"] = msg.thinking
            if msg.role == "assistant" and msg.tool_calls:
                payload_msg["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                        },
                    }
                    for tc in msg.tool_calls
                ]
            if msg.role == "tool":
                if msg.tool_call_id:
                    payload_msg["tool_call_id"] = msg.tool_call_id
                if msg.name:
                    payload_msg["name"] = msg.name
            outbound.append(payload_msg)
        if pictures:
            outbound.append(_tool_pictures(pictures))
            files_toks += len(pictures) * IMAGE_TOKENS

        static_bytes = json.dumps(
            {"system": system_prompt, "tools": tools},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        static_hash = hashlib.sha256(static_bytes).hexdigest()[:16]

        # Exact byte-stability check: slice outbound[:previous_prefix_len] and compare
        # against the previously cached full payload hash (including prior assistant turn).
        if 0 < previous_prefix_len <= len(outbound):
            kv_check_hash = AssembledPrompt.hash_prefix(
                outbound[:previous_prefix_len], tools
            )
        else:
            kv_check_hash = ""
        full_hash = AssembledPrompt.hash_prefix(outbound, tools)

        est_tokens = estimate_messages_tokens(outbound, tools)

        if last_prompt_path is not None:
            resolved_lp = last_prompt_path.resolve()
            if (
                _LAST_PROMPT_HASH_CACHE.get(resolved_lp) != full_hash
                or not last_prompt_path.exists()
            ):
                last_prompt_path.parent.mkdir(parents=True, exist_ok=True)
                last_prompt_path.write_text(
                    json.dumps(
                        {
                            "static_prefix_hash": static_hash,
                            "kv_hit_check_hash": kv_check_hash,
                            "full_payload_hash": full_hash,
                            "estimated_tokens": est_tokens,
                            "tools": tools,
                            "messages": [_without_image_data(m) for m in outbound],
                        },
                        separators=(",", ":"),
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                _LAST_PROMPT_HASH_CACHE[resolved_lp] = full_hash

        tools_toks = estimate_tokens(json.dumps(tools, separators=(",", ":"))) if tools else 0
        system_toks = estimate_tokens("\n\n".join(p.strip() for p in sys_base_parts if p.strip()))
        notes_toks = estimate_tokens("\n\n".join(p.strip() for p in note_parts if p.strip()))
        history_toks = max(0, est_tokens - system_toks - tools_toks - notes_toks - skills_toks - files_toks)
        breakdown = ContextBreakdown(
            system_tokens=system_toks,
            tools_tokens=tools_toks,
            notes_tokens=notes_toks,
            skills_tokens=skills_toks,
            files_tokens=files_toks,
            history_tokens=history_toks,
            free_tokens=0,
        )

        return AssembledPrompt(
            messages=outbound,
            tools=tools,
            static_prefix_hash=static_hash,
            kv_hit_check_hash=kv_check_hash,
            full_payload_hash=full_hash,
            full_message_count=len(outbound),
            estimated_tokens=est_tokens,
            breakdown=breakdown,
        )


def scale_context_breakdown(
    breakdown: ContextBreakdown | None,
    prompt_tokens: int,
    limit: int,
) -> ContextBreakdown | None:
    """Scale estimated slices proportionally to exact engine prompt_tokens and compute free headroom."""
    if breakdown is None:
        return None
    keys = ("system_tokens", "tools_tokens", "notes_tokens", "skills_tokens", "files_tokens", "history_tokens")
    raw_total = sum(getattr(breakdown, k) for k in keys)
    target = max(0, prompt_tokens)
    if raw_total <= 0 or target <= 0:
        return ContextBreakdown(free_tokens=max(0, limit - target))
    if raw_total == target:
        return breakdown.model_copy(update={"free_tokens": max(0, limit - target)})
    scale = target / raw_total
    scaled = {k: int(round(getattr(breakdown, k) * scale)) for k in keys}
    # Put rounding remainder into history (or the largest non-zero bucket) so totals match exactly.
    diff = target - sum(scaled.values())
    if diff != 0:
        target_key = "history_tokens" if scaled["history_tokens"] > 0 else max(keys, key=lambda k: scaled[k])
        scaled[target_key] = max(0, scaled[target_key] + diff)
    return ContextBreakdown(**scaled, free_tokens=max(0, limit - target))
