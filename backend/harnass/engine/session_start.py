"""What the prompt of a session starts with: the project's own notes, whether it has a map, and extra tools.

This is decided with the first message and then stays the same. The engine keeps what it has
already read, but only up to the first difference. A change at the start of the prompt would make
it read the whole conversation again.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field, ValidationError

from harnass.engine.extra_tools import ExtraTool, ticked_tools
from harnass.permissions.policy import is_sensitive_path, is_within_workspace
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


class SessionStart(BaseModel):
    """What was decided with the first message of a session."""

    has_map: bool = False
    notes: str = ""
    extra_tools: list[ExtraTool] = Field(default_factory=list)

    @classmethod
    def of(
        cls, layout: WorkspaceLayout, session_id: str, *, use_notes: bool = True, is_new: bool = True
    ) -> SessionStart:
        """Return what this session starts with, deciding it now if that did not happen yet.

        A chat from before there were extra tools is not new. It goes on without them.
        """
        saved = layout.session_paths(session_id).start_path
        try:
            return cls.model_validate_json(saved.read_text(encoding="utf-8"))
        except (OSError, ValidationError):
            pass
        notes = read_project_notes(layout.workspace_root) if use_notes else None
        start = cls(
            has_map=layout.graph_json_path.exists(),
            notes=notes.section if notes else "",
            extra_tools=ticked_tools(layout.global_config_dir) if is_new else [],
        )
        saved.write_text(start.model_dump_json(), encoding="utf-8")
        return start

    @staticmethod
    def forget(layout: WorkspaceLayout, session_id: str) -> None:
        """Decide again with the next message. Costs nothing once older messages were archived."""
        layout.session_paths(session_id).start_path.unlink(missing_ok=True)
