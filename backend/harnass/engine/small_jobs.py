"""Small jobs for a model: one question in a fresh context, and an answer in a fixed form.

A small model that writes a long text loses its way. Asked for one thing at a time, with the possible
answers given, it is right far more often. Research and animations work like this.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing, suppress
from time import monotonic
from typing import Any

from harnass.engine.constitution import CONSTITUTION
from harnass.engine.dialects import ModelDialectRegistry
from harnass.engine.parser import parse_model_output
from harnass.models import SessionInfo
from harnass.providers.base import BaseProviderAdapter, ProviderError, ProviderRequest


class Stopped(Exception):
    """The user pressed Stop."""


# How long to wait before a server that did not answer is asked again
_WAITS_S = (2.0, 8.0)


def shape(name: str, properties: dict[str, Any]) -> dict[str, Any]:
    """Return the fixed form of an answer, in which every part has to be there."""
    schema = {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }
    return {"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": schema}}


class SmallJobs:
    """Asks the model of a session one small thing after the other."""

    def __init__(
        self,
        adapter: BaseProviderAdapter,
        session: SessionInfo,
        cancel: asyncio.Event,
        on_wait: Callable[[], None] = lambda: None,
        waits: tuple[float, ...] = _WAITS_S,
    ) -> None:
        self.adapter, self.session, self.cancel, self.on_wait, self.waits = adapter, session, cancel, on_wait, waits
        self._fixed_forms = True
        self._letters, self._seconds = 0, 0.0  # of all answers so far

    @property
    def speed(self) -> float | None:
        """How many tokens a second came back so far, reading included. None as long as that is a guess."""
        return self._letters / 4 / self._seconds if self._letters >= 400 and self._seconds > 0 else None

    def check_stop(self) -> None:
        """Raise `Stopped` when the user pressed Stop."""
        if self.cancel.is_set():
            raise Stopped

    async def ask(self, prompt: str, form: dict[str, Any], max_tokens: int, *, temperature: float = 0.1, seed: int | None = None) -> str:
        """Ask one thing, without thinking. The answer is text in the given form, if the server knows forms."""
        answer = ""
        async for answer in self.stream(prompt, form, max_tokens, temperature=temperature, seed=seed):
            pass
        return answer

    async def stream(
        self, prompt: str, form: dict[str, Any], max_tokens: int, *, temperature: float = 0.1, seed: int | None = None
    ) -> AsyncIterator[str]:
        """Yield the answer as far as it is written, and the whole answer at last."""
        from harnass.engine.loop import until_cancelled  # it needs this module's neighbours first

        model = self.session.active_model_id
        dialect = ModelDialectRegistry.detect(model)
        quick = ModelDialectRegistry.build_reasoning_extra_body(
            model, self.session.reasoning_mode, reasoning_level="off"
        )
        if seed is not None:
            quick = {**quick, "seed": seed}
        waits, fixed = list(self.waits), self._fixed_forms
        while True:
            self.check_stop()
            request = ProviderRequest(
                model_id=model,
                # The same beginning for every job, so an engine reads it only once
                messages=[{"role": "system", "content": CONSTITUTION}, {"role": "user", "content": prompt}],
                max_tokens=max_tokens,
                temperature=temperature,
                dialect=dialect,
                extra_body={**quick, **({"response_format": form} if fixed else {})},
                session_id=self.session.id,
            )
            written, began = "", monotonic()
            try:
                async with aclosing(until_cancelled(self.adapter.stream_chat(request, self.cancel), self.cancel)) as chunks:
                    async for chunk in chunks:
                        written += chunk.content_delta
                        yield written
            except ProviderError:
                if fixed:  # not every server knows fixed forms
                    fixed = False
                    continue
                if not waits:
                    raise
                self.on_wait()
                with suppress(TimeoutError):
                    await asyncio.wait_for(self.cancel.wait(), waits.pop(0))
                continue
            self.check_stop()
            self._fixed_forms = fixed
            self._letters += len(written)
            self._seconds += monotonic() - began
            yield parse_model_output(written, dialect=dialect).content or written
            return
