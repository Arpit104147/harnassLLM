"""What the prompt of a session starts with: the user's profile, the project's own notes and map, extra tools.

This is decided with the first message and then stays the same. The engine keeps what it has
already read, but only up to the first difference. A change at the start of the prompt would make
it read the whole conversation again.
"""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError

from harnass.config import HarnessConfig
from harnass.engine.extra_tools import ExtraTool, ticked_tools
from harnass.permissions.protected import is_sensitive_path, is_within_workspace
from harnass.scrubber import SecretScrubber
from harnass.storage.layout import WorkspaceLayout


NOTES_FILES = ("AGENTS.md", "CLAUDE.md")
# About 600 tokens. The model reads this before its first answer in every session
MAX_NOTES_CHARS = 2_200


class ProjectNotes(BaseModel):
    """What a project tells coding agents about itself."""

    file: str
    text: str
    # Only the first part is used, because the file is long
    shortened: bool = False

    @property
    def section(self) -> str:
        """Return the notes as they appear in the prompt."""
        rest = f"\n[The rest is in {self.file}. Read it if you need it.]" if self.shortened else ""
        return f"[ABOUT THIS PROJECT, from {self.file}]\n{self.text}{rest}"


def read_project_notes(workspace_root: Path) -> ProjectNotes | None:
    """Read the project's AGENTS.md, or else its CLAUDE.md."""
    for name in NOTES_FILES:
        path = workspace_root / name
        # A link could point to a private file, whose text would then be in every prompt
        if not path.is_file() or not is_within_workspace(path, workspace_root) or is_sensitive_path(path.resolve()):
            continue
        try:
            with path.open(encoding="utf-8", errors="replace") as file:
                raw = file.read(MAX_NOTES_CHARS * 4)
        except OSError:
            continue
        text = SecretScrubber.scrub(raw).strip()
        if not text:
            continue
        shortened = len(text) > MAX_NOTES_CHARS
        if shortened:
            text = text[:MAX_NOTES_CHARS].rsplit("\n", 1)[0].rstrip()
        return ProjectNotes(file=name, text=text, shortened=shortened)
    return None


def profile_text(config: HarnessConfig) -> str:
    """Return what the prompt says about the user. Empty fields add nothing."""
    lines = [
        f"{label}: {' '.join(value.split())}"
        for label, value in (
            ("Name", config.profile_name),
            ("Call them", config.profile_call),
            ("They do", config.profile_work),
        )
        if value.strip()
    ]
    about = re.sub(r"\n{3,}", "\n\n", "\n".join(line.rstrip() for line in config.chat_instructions.splitlines())).strip()
    if not lines:
        # The text alone stands as it is, like the chat instructions before there was a profile
        return about
    return "\n".join(["[ABOUT THE USER]", *lines, *([about] if about else [])])


class SessionStart(BaseModel):
    """What was decided with the first message of a session."""

    has_map: bool = False
    notes: str = ""
    style_hint: str = ""
    extra_tools: list[ExtraTool] = Field(default_factory=list)
    # None in a session from before there was a profile
    profile: str | None = None

    @classmethod
    def of(
        cls,
        layout: WorkspaceLayout,
        session_id: str,
        *,
        use_notes: bool = True,
        is_new: bool = True,
        profile: str = "",
    ) -> SessionStart:
        """Return what this session starts with, deciding it now if that did not happen yet.

        A chat from before there were extra tools or a profile is not new. It goes on without them.
        """
        saved = layout.session_paths(session_id).start_path
        try:
            return cls.model_validate_json(saved.read_bytes())
        except (OSError, ValidationError):  # a damaged one is decided again
            pass
        notes = read_project_notes(layout.workspace_root) if use_notes else None
        if is_new:
            from harnass.engine.project_facts import find_style_tools

            style_hint = find_style_tools(layout.workspace_root)
        else:
            style_hint = ""
        start = cls(
            has_map=layout.graph_json_path.exists(),
            notes=notes.section if notes else "",
            style_hint=style_hint,
            extra_tools=ticked_tools(layout.global_config_dir) if is_new else [],
            profile=profile if is_new else None,
        )
        saved.write_text(start.model_dump_json(), encoding="utf-8")
        return start

    @staticmethod
    def forget(layout: WorkspaceLayout, session_id: str) -> None:
        """Decide again with the next message. Costs nothing once older messages were archived."""
        layout.session_paths(session_id).start_path.unlink(missing_ok=True)
