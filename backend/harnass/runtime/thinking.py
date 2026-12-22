"""Find out from a model's chat template how much it can be told to think."""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from jinja2 import TemplateError
from jinja2.ext import loopcontrols
from jinja2.sandbox import ImmutableSandboxedEnvironment
from pydantic import BaseModel, Field


_EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")
_COMMON_EFFORTS = ("low", "medium", "high")
_NONSENSE = "qqzz"
# Marks the model's own text for training; it has no meaning here
_GENERATION_TAG_RE = re.compile(r"\{%-?\s*(?:end)?generation\s*-?%\}")
_MAX_TEMPLATE_CHARS = 400_000


class ThinkingControl(BaseModel):
    """The thinking levels a chat template knows and what to send for each."""

    # Level name to template variables, from least to most thinking. Empty when there is no choice
    levels: dict[str, dict[str, Any]] = Field(default_factory=dict)
    default: str = ""
    # The template can show the model its earlier thinking again
    can_keep: bool = False

    @property
    def quick(self) -> str:
        """The level to start with. Most models think a lot unless told otherwise, and on a laptop
        that means minutes for a simple question."""
        return next((level for level in ("off", "minimal", "low") if level in self.levels), self.default)


class TemplateRefusal(Exception):
    """The template rejected its input with a message of its own."""


def _refuse(message: str) -> None:
    raise TemplateRefusal(message)


def _to_json(value: Any, ensure_ascii: bool = False, **options: Any) -> str:
    return json.dumps(value, ensure_ascii=ensure_ascii, **options)


def _environment() -> ImmutableSandboxedEnvironment:
    """Set up templates the way model makers expect, without access to the computer."""
    env = ImmutableSandboxedEnvironment(
        trim_blocks=True, lstrip_blocks=True, extensions=[loopcontrols]
    )
    env.filters["tojson"] = _to_json
    env.globals["raise_exception"] = _refuse
    env.globals["strftime_now"] = lambda fmt: datetime(2026, 1, 1).strftime(fmt)
    return env


def read_thinking_control(chat_template: str) -> ThinkingControl:
    """Try the template with different settings and see which of them it understands.

    Names in the template are not enough: some refuse levels they do not know, some ignore
    them, and the default differs from model to model.
    """
    if not chat_template or len(chat_template) > _MAX_TEMPLATE_CHARS:
        return ThinkingControl()
    source = _GENERATION_TAG_RE.sub("", chat_template)
    question: list[dict[str, Any]] = [{"role": "user", "content": "Hi"}]
    call = {"id": "c1", "type": "function", "function": {"name": "read", "arguments": {"path": "a"}}}
    # Some models keep earlier thinking only for messages in which they used a tool
    history = [
        question[0],
        {"role": "assistant", "content": "", "reasoning_content": "EARLIER", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "c1", "name": "read", "content": "ok"},
        {"role": "assistant", "content": "Hello", "reasoning_content": "EARLIER"},
        {"role": "user", "content": "And now?"},
    ]
    try:
        template = _environment().from_string(source)
    except TemplateError:
        return ThinkingControl()

    def render(messages: list[dict[str, Any]], **variables: Any) -> str | None:
        try:
            return template.render(
                messages=messages,
                add_generation_prompt=True,
                bos_token="",
                eos_token="",
                **variables,
            )
        except (TemplateRefusal, TemplateError, TypeError, ValueError, AttributeError, KeyError):
            return None

    plain = render(question)
    if plain is None:
        return ThinkingControl()

    # Named efforts: those that are accepted and that the template does not treat like nonsense
    nonsense = render(question, reasoning_effort=_NONSENSE)
    outputs = {e: render(question, reasoning_effort=e) for e in (*_EFFORTS, "none", "off")}
    passed_through = nonsense is not None and _NONSENSE in nonsense
    known = {
        effort: out
        for effort, out in outputs.items()
        if out is not None and (nonsense is None or out != nonsense or out == plain)
    }
    if len(set(known.values())) < 2:
        known = {}  # the template does not look at the effort at all
    if passed_through:  # it just repeats the word, so only the usual ones are safe
        known = {effort: out for effort, out in known.items() if effort in _COMMON_EFFORTS}

    thinks = render(question, enable_thinking=True)
    silent = render(question, enable_thinking=False)
    switch = thinks is not None and silent is not None and thinks != silent

    # Two names for the same thing would only confuse, so the stronger one stands for both
    named: dict[str, str] = {}
    for effort in reversed(_EFFORTS):
        if effort in known and known[effort] not in named.values():
            named[effort] = known[effort]

    levels: dict[str, dict[str, Any]] = {}
    shown: dict[str, str | None] = {}
    if switch:
        levels["off"], shown["off"] = {"enable_thinking": False}, silent
    else:
        for word in ("off", "none"):
            if word in known and known[word] != plain:
                levels["off"], shown["off"] = {"reasoning_effort": word}, known[word]
                break
    for effort in reversed(named):
        levels[effort] = {"reasoning_effort": effort}
        if switch:
            levels[effort]["enable_thinking"] = True
        shown[effort] = named[effort]
    if switch and not named:
        levels["on"], shown["on"] = {"enable_thinking": True}, thinks
    if len(levels) < 2:
        levels = {}

    default = next((level for level in levels if shown[level] == plain), "")
    if levels and not default:
        default = "medium" if "medium" in levels else list(levels)[-1]
    kept = render(history, preserve_thinking=True)
    dropped = render(history, preserve_thinking=False)
    return ThinkingControl(
        levels=levels,
        default=default,
        can_keep=bool(kept and dropped and "EARLIER" in kept and "EARLIER" not in dropped),
    )
