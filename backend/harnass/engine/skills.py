"""Zero-static-token `.md` skill loader, seeder, and deterministic intent router."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from harnass.storage import WorkspaceLayout


DEFAULT_SKILL_TEMPLATES: dict[str, str] = {
    "repo-explore": """---
name: repo-explore
description: Explore codebase structure and trace dependencies with minimal tokens.
---
## Procedure
1. Check `graph_query(mode="overview")` first if a repo graph exists.
2. Query `graph_query(mode="god_nodes")` or `mode="query"` / `mode="neighbors"` before broad directory scans.
3. Fall back to `fs_search(mode="glob")` -> `fs_search(mode="grep")` if no graph exists.
4. Read ONLY relevant 40-120 line slices via `fs_read`; cite exact `file:line` spans.
""",
    "plan-task": """---
name: plan-task
description: Create concise, accurate, dependency-ordered execution plans for multi-step or architectural tasks.
---
## Procedure
1. Map target symbols and callers via `graph_query` (or `fs_search`) and read ONLY bounded slices with `fs_read` first—never plan from guesses.
2. Output a crisp numbered plan specifying: (a) exact `file:line` targets, (b) dependency order, (c) edge cases/risks, and (d) the exact check command per step.
3. Keep steps atomic so each change is individually reversible via snapshots and logged cleanly in `WORKLOG.md`.
4. Confirm with the user in `/plan` mode before mutating files; otherwise execute step-by-step verifying each step.
""",
    "safe-edit": """---
name: safe-edit
description: Apply minimal, verified edits using Hashline anchors without corrupting surrounding code.
---
## Procedure
1. Read target section (+/-15 lines) with `fs_read` to obtain fresh `line:hash` anchors (`42:a3|`).
2. Check callers via `graph_query(mode="neighbors")` or `fs_search` if changing signatures.
3. Call `fs_edit` using `start_anchor`/`end_anchor` hashes (or minimal exact match if creating). Never emit placeholder comments.
4. Keep edits scoped strictly to the request; immediately run the tightest check via `exec_cmd`.
""",
    "debug-verify": """---
name: debug-verify
description: Analyze per-step mistakes, isolate root causes, and verify fixes deterministically.
---
## Procedure
1. State explicitly what mistake or mismatch caused the previous step to fail before choosing the next action.
2. Reproduce first or read the offloaded `.harness/scratch/` log slice, plus +/-30 lines around stack-trace frames via `fs_read`.
3. Verify the root cause, apply the minimal Hashline fix, then re-run exact + adjacent tests via `exec_cmd`.
""",
    "web-research": """---
name: web-research
description: Perform live web lookups using ddgs and clean markdown extraction when Web Search is activated.
---
## Procedure
1. Only use `web` when Web Search is activated by the user; if disabled, ask the user to enable `[Web]`.
2. Call `web(target="<library + version/error query>")` first; inspect snippets before fetching pages.
3. Call `web(target="https://...", start_line=1)` on at most 1-2 official URLs if snippets lack syntax details; cite exact URLs.
""",
    "chat-recall": """---
name: chat-recall
description: Recover exact details from archived conversation chunks on disk using search-then-slice.
---
## Procedure
1. Check `[COMPRESSED HISTORY MANIFEST]` for matching chunk paths and keywords.
2. Run `fs_search(mode="grep", pattern="<keyword>", path=".harness/sessions/<id>/archive")` to get exact line numbers.
3. Read ONLY a 40-80 line slice with `fs_read`—never load an entire archive chunk into context.
""",
    "model-handoff": """---
name: model-handoff
description: Resume cleanly after another model worked on the task without repeating failed attempts.
---
## Procedure
1. Read `.harness/HANDOFF.md` and tail 80 lines of `.harness/sessions/<id>/WORKLOG.md` via `fs_read`.
2. Note: (a) previous model, (b) touched files, (c) exact failing errors & prior mistake diagnoses, (d) dead-end attempts to avoid repeating.
3. Re-read modified files with `fs_read` to obtain fresh `line:hash` anchors before editing.
""",
}


class SkillDocument(BaseModel):
    """Parsed `.md` skill definition."""

    name: str
    description: str = ""
    procedure: str
    raw_markdown: str
    path: str
    source: Literal["workspace", "global"] = "workspace"
    triggers: list[str] = Field(default_factory=list)


class RoutedSkill(BaseModel):
    """Single selected skill block for the active user turn."""

    skill: SkillDocument
    reason: str
    injected_block: str


_SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9\-_]{0,63}$")
_RECALL_RE = re.compile(
    r"\b(?:earlier|remember|recall|previous turn|before|last time|archived?|chunk_\d+|task_\d+|what port|what did we)\b",
    re.IGNORECASE,
)
_DEBUG_RE = re.compile(
    r"\b(?:debug|traceback|stack ?trace|exception|failing|failed|pytest error|bug|broken|crash(?:ed|ing)?|assertionerror|error in)\b",
    re.IGNORECASE,
)
_WEB_RE = re.compile(
    r"(?:https?://|\b(?:search(?: the)? web|web search|look up|latest (?:version|release|docs)|online docs|official docs)\b)",
    re.IGNORECASE,
)
_PLAN_RE = re.compile(
    r"\b(?:make a plan|plan out|execution plan|design plan|roadmap|step[- ]by[- ]step plan|architect(?:ure)? plan|design a|migration plan|break down(?: the)? steps)\b",
    re.IGNORECASE,
)
_EDIT_RE = re.compile(
    r"\b(?:edit|modify|update|refactor|patch|implement|fix(?:\s+(?:the|this|a))?|add(?:\s+(?:a|the))?|create(?:\s+(?:a|the))?|write(?:\s+(?:a|the))?|rename|remove|replace|change(?:\s+(?:the|this))?)\b",
    re.IGNORECASE,
)
_EXPLORE_RE = re.compile(
    r"\b(?:explore|codebase|repo(?:sitory)? structure|where is|find(?: all)? callers|who calls|trace|graph|overview|how does|which file|show architecture)\b",
    re.IGNORECASE,
)


def parse_skill_markdown(
    raw_markdown: str,
    *,
    fallback_name: str,
    path: Path,
    source: Literal["workspace", "global"],
) -> SkillDocument:
    """Parse optional YAML frontmatter and procedure body from a `.md` skill file."""
    text = raw_markdown.strip()
    name = fallback_name
    description = ""
    triggers: list[str] = []
    body = text

    if text.startswith("---"):
        lines = text.splitlines()
        end_idx = -1
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                end_idx = i
                break
        if end_idx != -1:
            for fm_line in lines[1:end_idx]:
                if ":" not in fm_line:
                    continue
                k, v = fm_line.split(":", 1)
                key = k.strip().lower()
                val = v.strip().strip('"').strip("'")
                if key == "name" and val:
                    name = val
                elif key == "description":
                    description = val
                elif key == "triggers" and val:
                    triggers = [t.strip() for t in val.strip("[]").split(",") if t.strip()]
            body = "\n".join(lines[end_idx + 1 :]).strip()

    return SkillDocument(
        name=name,
        description=description,
        procedure=body,
        raw_markdown=raw_markdown,
        path=str(path),
        source=source,
        triggers=triggers,
    )


class SkillRegistry:
    """Seeds default `.md` skills and loads workspace + global skill overrides."""

    @staticmethod
    def seed_defaults(layout: WorkspaceLayout) -> None:
        """Create missing default `.md` skill templates without overwriting edits."""
        layout.ensure_initialized()
        for name, content in DEFAULT_SKILL_TEMPLATES.items():
            fpath = layout.skills_dir / f"{name}.md"
            if not fpath.exists():
                fpath.write_text(content, encoding="utf-8")

    @classmethod
    def load_all(cls, layout: WorkspaceLayout) -> dict[str, SkillDocument]:
        """Load global skills overridden by workspace `.harness/skills/*.md`."""
        cls.seed_defaults(layout)
        loaded: dict[str, SkillDocument] = {}

        global_dir = layout.global_config_dir / "skills"
        for src_label, directory in (
            ("global", global_dir),
            ("workspace", layout.skills_dir),
        ):
            if not directory.exists():
                continue
            for md_file in sorted(directory.glob("*.md")):
                try:
                    raw = md_file.read_text(encoding="utf-8")
                except OSError:
                    continue
                doc = parse_skill_markdown(
                    raw,
                    fallback_name=md_file.stem,
                    path=md_file.resolve(),
                    source=src_label,  # type: ignore[arg-type]
                )
                loaded[doc.name] = doc
        return loaded

    @classmethod
    def save_skill(
        cls,
        layout: WorkspaceLayout,
        name: str,
        markdown_content: str,
        *,
        scope: Literal["workspace", "global"] = "workspace",
    ) -> SkillDocument:
        """Validate name and persist an editable `.md` skill template."""
        clean_name = name.strip().lower()
        if not _SKILL_NAME_RE.match(clean_name):
            raise ValueError(
                f"Invalid skill name `{name}`; expected lowercase alphanumeric/hyphen/underscore."
            )
        cls.seed_defaults(layout)
        target_dir = (
            layout.skills_dir
            if scope == "workspace"
            else (layout.global_config_dir / "skills")
        )
        target_dir.mkdir(parents=True, exist_ok=True)
        target_file = target_dir / f"{clean_name}.md"
        target_file.write_text(markdown_content.rstrip() + "\n", encoding="utf-8")
        return parse_skill_markdown(
            markdown_content,
            fallback_name=clean_name,
            path=target_file.resolve(),
            source=scope,
        )


class IntentSkillRouter:
    """Routes at most one matching `.md` skill inline per turn (0 static preprompt tokens)."""

    @staticmethod
    def _wrap(skill: SkillDocument) -> str:
        body = skill.procedure.strip()
        return f"[SKILL CHECKLIST: {skill.name}]\n{body}"

    @classmethod
    def route(
        cls,
        *,
        user_text: str,
        skills: dict[str, SkillDocument],
        web_enabled: bool = False,
        chat_only: bool = False,
        has_archives: bool = False,
        model_switched: bool = False,
        recent_error: bool = False,
        plan_mode: bool = False,
        forced_skill: str | None = None,
    ) -> RoutedSkill | None:
        """Select the highest-priority single skill matching active turn signals."""
        def _pick(name: str, reason: str) -> RoutedSkill | None:
            doc = skills.get(name)
            if doc is None:
                return None
            return RoutedSkill(
                skill=doc, reason=reason, injected_block=cls._wrap(doc)
            )

        if forced_skill:
            key = forced_skill.strip().lower()
            if key in skills:
                return _pick(key, f"Explicitly requested `/skill {key}`")
            return None

        if chat_only:
            if web_enabled and _WEB_RE.search(user_text):
                return _pick("web-research", "Web search enabled with online lookup intent")
            return None

        if plan_mode:
            return _pick("plan-task", "Explicit `/plan` mode requested")

        if model_switched:
            return _pick("model-handoff", "Active model changed; load prior handoff steps")

        if has_archives and _RECALL_RE.search(user_text):
            return _pick("chat-recall", "Historical recall requested with archived chunks")

        if recent_error or _DEBUG_RE.search(user_text):
            return _pick("debug-verify", "Debugging or unresolved error recovery needed")

        if web_enabled and _WEB_RE.search(user_text):
            return _pick("web-research", "Web search enabled with online lookup intent")

        if _PLAN_RE.search(user_text):
            return _pick("plan-task", "Planning/architecture task detected")

        if _EDIT_RE.search(user_text):
            return _pick("safe-edit", "Code modification/creation intent detected")

        if _EXPLORE_RE.search(user_text):
            return _pick("repo-explore", "Codebase exploration intent detected")

        lower_text = user_text.lower()
        for doc in skills.values():
            if doc.triggers and any(trig.lower() in lower_text for trig in doc.triggers):
                return _pick(doc.name, f"Matched custom skill trigger for `{doc.name}`")

        return None
