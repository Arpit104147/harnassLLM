"""Skills: short instructions that are added to a message only when they fit it."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from collections.abc import Iterator, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, NamedTuple

import yaml
from pydantic import BaseModel, Field

from harnass.engine.prompt import estimate_tokens
from harnass.permissions.policy import is_sensitive_path, is_within_workspace
from harnass.scrubber import SecretScrubber
from harnass.storage import WorkspaceLayout


Mode = Literal["code", "chat", "any"]
Source = Literal["builtin", "global", "workspace"]
Scope = Literal["workspace", "global"]

_BUILTIN_DIR = Path(__file__).resolve().parent.parent / "builtin_skills"
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
# Not possible in a name, because it is also a part of a web address and a folder
_NOT_IN_A_NAME_RE = re.compile(r"[^\w-]+")
_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_LOOSE_VALUE_RE = re.compile(r"^([A-Za-z][\w-]*):[ \t]+([^\s\"'>|\[{].*?)[ \t]*$", re.MULTILINE)
# A longer skill is cut here, and the model reads the rest itself if it needs it
_MAX_INLINE_TOKENS = 350
# So many words of a task stand above the skill that is for it
_WORDS_OF_A_TASK = 8
_MAX_IMPORT_FILES = 60
_MAX_IMPORT_BYTES = 2 * 1024 * 1024
# Many skills are downloaded with git. These folders do not belong to the skill itself
_NOT_IMPORTED = frozenset({".git", ".venv", "__pycache__", "node_modules"})
# Earlier versions copied their skills into every project. Copies nobody changed are ignored
_OLD_COPIES = frozenset(
    """
    081707c22e7ea1d1 0d57c36f72b4001e 20824c5dd905ac47 46b137b1b6dc485d 4f8b8719d423099c
    5d444953d89bd48c 5fe3d34e42b52cd6 7c700ea65041143f 850e43f82e915993 89cc5bcd2f5639cc
    986be402ead32c5a 9e95fceb7c896579 abd5790c67a6bf0c bb94d8f674f421d0 c1aa65d052591f54
    c2f1e811e099a25d c3b782b63298661c ce0ededb07f76559 cedc599e0d1ad566 d81be94bf8d04eaf
    e268a64af165f906
    """.split()
)


class SkillError(ValueError):
    """A skill cannot be used, with a reason for the user."""


class SkillDocument(BaseModel):
    """One skill."""

    name: str
    # What the interface calls it. The model and the slash command use the name
    title: str = ""
    description: str = ""
    procedure: str
    raw_markdown: str
    path: str
    source: Source = "workspace"
    group: str = "Your own"
    mode: Mode = "code"
    # It makes the model change files, so it does not fit a question
    changes: bool = False
    # Words the user chose for it. Built-in skills are found with example messages instead
    triggers: list[str] = Field(default_factory=list)
    examples: list[str] = Field(default_factory=list)
    tokens: int = 0
    enabled: bool = True
    # Belongs to another tool, such as `.claude/skills`, and is only read
    read_only: bool = False


# Without this, a model takes the steps for wishes of the user, and builds things nobody asked for.
# In Chat, a skill says in which form to answer, and that is more than advice
_ADVICE = " (only advice, skip what does not fit)"


class RoutedSkill(BaseModel):
    """The skill chosen for a message."""

    skill: SkillDocument
    reason: str
    # The words of the task it is for, if the message holds several
    task: str = ""

    @property
    def steps(self) -> str:
        """Return what the skill says, which is the same for every message."""
        return f"{_inline_text(self.skill)}{_where_its_files_are(self.skill)}"

    @property
    def injected_block(self) -> str:
        """Return the text that goes to the model together with the message."""
        what_for = f' for "{" ".join(self.task.split()[:_WORDS_OF_A_TASK])}"' if self.task else ""
        advice = _ADVICE if self.skill.mode == "code" else ""
        return f"[SKILL: {self.skill.name}]{what_for}{advice}\n{self.steps}"


def _inline_text(skill: SkillDocument) -> str:
    text = skill.procedure.strip()
    if estimate_tokens(text) <= _MAX_INLINE_TOKENS:
        return text
    kept: list[str] = []
    for line in text.splitlines():
        if estimate_tokens("\n".join([*kept, line])) > _MAX_INLINE_TOKENS:
            break
        kept.append(line)
    return "\n".join(kept) + f"\n[The rest is in {skill.path}. Read it if you need it.]"


def _where_its_files_are(skill: SkillDocument) -> str:
    """Name the folder of a skill that has more files, because it only says `scripts/fill.py`."""
    path = Path(skill.path)
    if skill.source == "builtin" or skill.mode == "chat" or path.name != "SKILL.md" or not path.parent.is_dir():
        return ""
    more = any(entry.name != "SKILL.md" and not entry.name.startswith(".") for entry in path.parent.iterdir())
    return f"\n[Its files are in {path.parent}]" if more else ""


def _read_frontmatter(block: str) -> dict[str, Any]:
    """Read the facts at the top of a skill, all as text.

    Text, because a word like `yes` or `404` must stay a word, and an impossible date is no reason
    to stop. Many files have a description with a colon in it but no quotes, which is not valid
    YAML. So the second try puts such values in quotes.
    """
    for text in (block, _LOOSE_VALUE_RE.sub(lambda m: f"{m[1]}: {json.dumps(m[2], ensure_ascii=False)}", block)):
        try:
            data = yaml.load(text, Loader=yaml.BaseLoader)  # noqa: S506 - it only makes text, lists and dicts
        except (yaml.YAMLError, RecursionError):
            continue
        if isinstance(data, dict):
            return data
    return {}


def _other_facts(block: str) -> str:
    """Return the lines about things the app does not know, such as a license, exactly as they are."""
    parts = re.split(r"^(?=[^\s#-])", block, flags=re.MULTILINE)
    known = ("name", "description", "triggers", "metadata")
    return "".join(f"{part.rstrip()}\n" for part in parts if part.strip() and part.split(":")[0].strip() not in known)


def _words(value: Any) -> list[str]:
    if isinstance(value, str):
        value = value.strip("[]").split(",")
    return [text for v in value or [] if (text := str(v).strip().strip("\"'"))]


def parse_skill(
    raw: str, *, fallback_name: str, path: Path, source: Source, standard: SkillDocument | None = None
) -> SkillDocument:
    """Read a skill in the open SKILL.md format, or a plain Markdown file.

    What the file does not say comes from `standard`, the built-in skill of the same name.
    """
    found = _FRONTMATTER_RE.match(raw.lstrip("\ufeff"))
    facts = _read_frontmatter(found[1]) if found else {}
    body = raw.lstrip("\ufeff")[found.end() :] if found else raw
    extra = facts.get("metadata")
    extra = extra if isinstance(extra, dict) else {}
    name = _NOT_IN_A_NAME_RE.sub("-", str(facts.get("name") or fallback_name).lower()).strip("-") or "skill"
    like = standard if standard is not None and standard.name == name else SkillDocument(
        name=name, procedure="", raw_markdown="", path=""
    )
    mode = extra.get("mode")
    skill = SkillDocument(
        name=name,
        title=" ".join(str(extra.get("title") or like.title).split()),
        description=" ".join(str(facts.get("description") or like.description).split()),
        procedure=body.strip(),
        raw_markdown=raw,
        path=str(path),
        source=source,
        group=str(extra.get("group") or like.group),
        mode=mode if mode in ("code", "chat", "any") else like.mode,
        changes=str(extra["changes"]).lower() in ("yes", "true") if "changes" in extra else like.changes,
        triggers=_words(facts.get("triggers") or extra.get("triggers")),
        examples=like.examples,
    )
    skill.tokens = estimate_tokens(RoutedSkill(skill=skill, reason="").injected_block)
    return skill


@lru_cache(maxsize=1)
def builtin_skills() -> dict[str, SkillDocument]:
    """Return the skills that come with the app."""
    found = {}
    for path in sorted(_BUILTIN_DIR.glob("*/SKILL.md")):
        skill = parse_skill(
            path.read_text(encoding="utf-8"), fallback_name=path.parent.name, path=path, source="builtin"
        )
        if skill.name in example_messages():
            skill.examples = example_messages()[skill.name].messages[:6]
        found[skill.name] = skill
    return found


class Examples(NamedTuple):
    """Messages that fit a skill, and single words and short phrases that are typical for it."""

    messages: list[str]
    words: list[str]


@lru_cache(maxsize=1)
def example_messages() -> dict[str, Examples]:
    """Return what people write when a skill fits, by the name of the skill."""
    found: dict[str, Examples] = {}
    name = ""
    for line in (_BUILTIN_DIR / "examples.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            name = line[1:-1]
            found[name] = Examples([], [])
        elif line.startswith("words: "):
            found[name].words.extend(w.strip() for w in line[7:].split(","))
        elif line and not line.startswith("#"):
            found[name].messages.append(line)
    return found


def _files_in(folder: Path, *, single_files: bool) -> Iterator[Path]:
    """List skill files: folders with a SKILL.md, and in the app's own folders single Markdown files."""
    yield from sorted(folder.glob("*/SKILL.md"))
    if single_files:
        yield from (path for path in sorted(folder.glob("*.md")) if path.stem.lower() != "readme")


def _files_to_import(folder: Path) -> list[Path]:
    """List the files of a skill. Links are left out, because they may lead anywhere."""
    found: list[Path] = []
    for parent, folders, names in os.walk(folder):
        folders[:] = sorted(set(folders) - _NOT_IMPORTED)
        found += [path for name in sorted(names) if not (path := Path(parent) / name).is_symlink() and path.is_file()]
        if len(found) > _MAX_IMPORT_FILES:
            break
    return found


class SkillRegistry:
    """Finds, saves and removes skills. The user's own ones replace built-in ones of the same name."""

    @staticmethod
    def _places(layout: WorkspaceLayout) -> list[tuple[Path, Source, bool]]:
        root = layout.workspace_root
        return [
            (layout.global_config_dir / "skills", "global", False),
            (root / ".claude" / "skills", "workspace", True),
            (root / ".agents" / "skills", "workspace", True),
            (layout.skills_dir, "workspace", False),
        ]

    @classmethod
    def load_all(
        cls, layout: WorkspaceLayout, disabled: list[str] | tuple[str, ...] = ()
    ) -> dict[str, SkillDocument]:
        """Return all skills by name."""
        loaded = {name: skill.model_copy() for name, skill in builtin_skills().items()}
        for folder, source, read_only in cls._places(layout):
            for path in _files_in(folder, single_files=not read_only) if folder.is_dir() else ():
                if source == "workspace":
                    if is_sensitive_path(path) or is_sensitive_path(path.resolve()):
                        continue
                    # Committed repo folders (.claude/.agents) may not link outside the project
                    if read_only and not is_within_workspace(path, layout.workspace_root):
                        continue
                try:
                    raw = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                if source == "workspace":
                    raw = SecretScrubber.scrub(raw)
                if hashlib.sha256(raw.encode()).hexdigest()[:16] in _OLD_COPIES:
                    continue
                name = path.parent.name if path.name == "SKILL.md" else path.stem
                skill = parse_skill(raw, fallback_name=name, path=path, source=source)
                if standard := builtin_skills().get(skill.name):  # it still fits the same messages
                    skill = parse_skill(raw, fallback_name=name, path=path, source=source, standard=standard)
                skill.read_only = read_only
                loaded[skill.name] = skill
        for name in disabled:
            if name in loaded:
                loaded[name].enabled = False
        return loaded

    @staticmethod
    def _own_folder(layout: WorkspaceLayout, scope: Scope) -> Path:
        return layout.skills_dir if scope == "workspace" else layout.global_config_dir / "skills"

    @classmethod
    def save_skill(
        cls,
        layout: WorkspaceLayout,
        name: str,
        procedure: str,
        *,
        description: str = "",
        triggers: Sequence[str] = (),
        mode: Mode = "code",
        scope: Scope = "workspace",
    ) -> SkillDocument:
        """Save a skill for this project or for all projects.

        Facts in the file that the app does not know, such as a license, stay as they are.
        """
        if not procedure.strip():
            raise SkillError("The skill has no instructions yet.")
        name = name.strip().lower()
        before = cls.load_all(layout).get(name)
        found = _FRONTMATTER_RE.match(before.raw_markdown.lstrip("\ufeff")) if before else None
        extra = _read_frontmatter(found[1]).get("metadata") if found else None
        facts = {
            "name": name,
            "description": " ".join(description.split()),
            # The words have one place, so that they cannot contradict each other
            "metadata": (extra if isinstance(extra, dict) else {})
            | {"mode": mode, "triggers": ", ".join(t.strip() for t in triggers if t.strip())},
        }
        head = yaml.safe_dump(facts, sort_keys=False, allow_unicode=True, width=100)
        head += _other_facts(found[1].replace("\r\n", "\n")) if found else ""
        # The file can have another name than the skill. A second file would leave the old one in use
        kept = before is not None and before.source == scope and not before.read_only
        text = f"---\n{head}---\n\n{procedure.strip()}\n"
        return cls._write(layout, name, text, scope, Path(before.path) if before and kept else None)

    @classmethod
    def _write(
        cls, layout: WorkspaceLayout, name: str, text: str, scope: Scope, path: Path | None = None
    ) -> SkillDocument:
        if not _NAME_RE.fullmatch(name):
            raise SkillError("A name can have small letters, numbers and dashes, up to 64 characters.")
        path = path or cls._own_folder(layout, scope) / name / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return parse_skill(
            text, fallback_name=name, path=path, source=scope, standard=builtin_skills().get(name)
        )

    @classmethod
    def delete_skill(cls, layout: WorkspaceLayout, name: str) -> None:
        """Delete one of the user's own skills. A built-in one of the same name comes back."""
        skill = cls.load_all(layout).get(name)
        if skill is None or skill.source == "builtin" or skill.read_only:
            raise SkillError("Only your own skills can be deleted. Others can be switched off.")
        path = Path(skill.path)
        if path.parent in (cls._own_folder(layout, "workspace"), cls._own_folder(layout, "global")):
            path.unlink()  # a single file. The folder around it holds all the other skills
        elif path.parent.is_symlink():
            path.parent.unlink()  # only the link, not what it points to
        else:
            shutil.rmtree(path.parent)

    @classmethod
    def import_skill(cls, layout: WorkspaceLayout, origin: Path) -> SkillDocument:
        """Copy a skill from a folder or file into the user's own skills."""
        origin = origin.expanduser()
        if origin.name == "SKILL.md":  # its folder is the skill, and can have more files
            origin = origin.parent
        main = origin / "SKILL.md" if origin.is_dir() else origin
        if not main.is_file() or main.suffix.lower() != ".md":
            raise SkillError("Choose a folder with a SKILL.md, or a Markdown file.")
        files = _files_to_import(origin) if origin.is_dir() else [main]
        if len(files) > _MAX_IMPORT_FILES or sum(f.stat().st_size for f in files) > _MAX_IMPORT_BYTES:
            raise SkillError("This skill has too many or too large files. Up to 60 files and 2 MB work.")
        try:
            skill = parse_skill(
                main.read_text(encoding="utf-8"),
                fallback_name=origin.name if origin.is_dir() else origin.stem,
                path=main,
                source="global",
            )
        except (OSError, UnicodeDecodeError) as exc:
            raise SkillError("The skill cannot be read.") from exc
        if not skill.procedure:
            raise SkillError("This file has no instructions.")
        old = cls.load_all(layout).get(skill.name)
        if old is not None and old.source != "builtin":
            raise SkillError(f"You already have a skill called {skill.name}.")
        saved = cls._write(layout, skill.name, skill.raw_markdown, "global")
        for file in files:
            if file != main:
                copy = Path(saved.path).parent / file.relative_to(origin)
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(file, copy)  # with its permissions, so that a script can still be run
        return saved
