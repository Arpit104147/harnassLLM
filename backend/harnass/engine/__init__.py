"""Core prompt, dialect parsing, agent loop, and worklog engine."""

from harnass.engine.archive import ChunkArchiver, build_archive_manifest
from harnass.engine.dialects import ModelDialectRegistry
from harnass.engine.loop import AgentLoop
from harnass.engine.parser import StreamSegmenter, parse_model_output, repair_json_args
from harnass.engine.prompt import (
    CHAT_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
    PromptAssembler,
)
from harnass.engine.skill_choice import choose_skills
from harnass.engine.skill_router import Situation, rank_skills
from harnass.engine.skills import RoutedSkill, SkillDocument, SkillError, SkillRegistry
from harnass.engine.tool_schemas import build_tool_schemas
from harnass.engine.worklog import EnginePreflightCheck, WorklogManager
from harnass.scrubber import SecretScrubber

__all__ = [
    "AgentLoop",
    "CHAT_SYSTEM_PROMPT",
    "ChunkArchiver",
    "EnginePreflightCheck",
    "ModelDialectRegistry",
    "PromptAssembler",
    "RoutedSkill",
    "SYSTEM_PROMPT",
    "SecretScrubber",
    "Situation",
    "SkillDocument",
    "SkillError",
    "SkillRegistry",
    "StreamSegmenter",
    "WorklogManager",
    "build_archive_manifest",
    "build_tool_schemas",
    "choose_skills",
    "parse_model_output",
    "rank_skills",
    "repair_json_args",
]
