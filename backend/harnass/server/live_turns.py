"""What the server works on at the moment: answers to messages, researches and jobs, and their way to the client.

Each of them runs on its own, and the client only listens. When the client goes away, the work is stopped
and saves what it has.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Literal

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from harnass.models import StreamEvent
from harnass.permissions.broker import ApprovalScope, PermissionDecision, PermissionPromptRequest

# How long a question to the user stays open. In a long job it waits until the user is back
_ANSWER_TIMEOUT_S = 300.0
# How long a stopped turn may take to save its partial answer and clean up
_STOP_GRACE_S = 8.0

#: What a session does right now. A job that is "stopping" still has to save how far it came
Busy = Literal["job", "stopping", "message"]


@dataclass
class LiveTurn:
    """A message that is being answered or a job that runs, and the events waiting to reach the client."""

    session_id: str
    job: str = ""  # of a job or a research: what to tell who wants to do something else
    why: str = ""  # the same for other work that holds the chat, such as its agents
    events: asyncio.Queue[StreamEvent | None] = field(default_factory=asyncio.Queue)
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] = field(init=False)


#: Prepares a turn and returns its events, ready to run
Begin = Callable[[LiveTurn], Awaitable[AsyncIterator[StreamEvent]]]


async def _until(event: asyncio.Event) -> None:
    await event.wait()


class LiveTurns:
    """At most one turn of each session, and the questions of the turns that wait for the user."""

    def __init__(self, keepalive_s: float) -> None:
        self.running: dict[str, LiveTurn] = {}
        # The session, what to show, and where the answer goes
        self.questions: dict[str, tuple[str, dict[str, Any], asyncio.Future[PermissionDecision]]] = {}
        # Sessions that work without a window, such as agents: what to tell them in place of a question
        self.unattended: dict[str, Callable[[], str]] = {}
        # Why nothing may begin in a chat right now, such as agents of another one at work in its folder
        self.why_not: Callable[[str], Awaitable[str]] | None = None
        self._stopping: set[asyncio.Task[None]] = set()
        self._keepalive_s = keepalive_s

    def is_running(self, session_id: str) -> bool:
        return session_id in self.running

    @asynccontextmanager
    async def hold(self, session_id: str, why: str = "") -> AsyncIterator[asyncio.Event]:
        """Work on a chat that is no answer. Nothing else begins there meanwhile, and Stop sets the event."""
        if (busy := self.running.get(session_id)) is not None:
            raise HTTPException(status_code=409, detail=busy.why or "This chat is still answering. Stop it or wait for it to finish.")
        turn, ended = LiveTurn(session_id=session_id, why=why), asyncio.Event()
        turn.task = asyncio.create_task(_until(ended))
        self.running[session_id] = turn
        try:
            yield turn.cancel
        finally:
            ended.set()
            if self.running.get(session_id) is turn:
                self.running.pop(session_id)

    def busy_with(self, session_id: str) -> Busy | None:
        turn = self.running.get(session_id)
        if turn is None or not turn.job:
            return "message" if turn else None
        return "stopping" if turn.cancel.is_set() else "job"

    async def ask_user(self, req: PermissionPromptRequest) -> PermissionDecision:
        """Put a question into the stream of a turn, and wait for the answer."""
        if refuse := self.unattended.get(req.session_id):
            return PermissionDecision(allowed=False, scope=ApprovalScope.DENY, reason=refuse())
        turn = self.running.get(req.session_id)
        if turn is None or turn.cancel.is_set():
            return PermissionDecision(
                allowed=False,
                scope=ApprovalScope.DENY,
                reason="No interactive approval stream attached to session.",
            )
        req_id = uuid.uuid4().hex[:12]
        fut: asyncio.Future[PermissionDecision] = asyncio.get_running_loop().create_future()
        payload = {"request_id": req_id, **req.model_dump()}
        self.questions[req_id] = (req.session_id, payload, fut)
        await turn.events.put(StreamEvent(type="permission_request", data=payload))
        try:
            return await asyncio.wait_for(fut, timeout=None if turn.job else _ANSWER_TIMEOUT_S)
        except asyncio.TimeoutError:
            return PermissionDecision(
                allowed=False,
                scope=ApprovalScope.DENY,
                reason="Permission request timed out waiting for user decision.",
            )
        finally:
            self.questions.pop(req_id, None)

    def _cancel_questions(self, session_id: str, reason: str) -> None:
        for req_id, (sid, _, fut) in list(self.questions.items()):
            if sid == session_id:
                self.questions.pop(req_id, None)
                if not fut.done():
                    fut.set_result(
                        PermissionDecision(
                            allowed=False,
                            scope=ApprovalScope.DENY,
                            reason=reason,
                        )
                    )

    async def finish_stopped(self, turn: LiveTurn) -> None:
        """Wait for a stopped turn to save its partial answer; end it by force if it is stuck."""
        _, unfinished = await asyncio.wait({turn.task}, timeout=_STOP_GRACE_S)
        if unfinished:
            turn.task.cancel()
            await asyncio.wait({turn.task}, timeout=_STOP_GRACE_S)

    def stop(self, turn: LiveTurn, reason: str) -> None:
        """Ask a turn to stop. Does not wait, so it is safe while a request is being torn down."""
        if turn.cancel.is_set():
            return
        turn.cancel.set()
        if self.running.get(turn.session_id) is turn:
            self._cancel_questions(turn.session_id, reason)
        task = asyncio.create_task(self.finish_stopped(turn))
        self._stopping.add(task)
        task.add_done_callback(self._stopping.discard)

    async def stop_all(self, reason: str) -> None:
        for turn in list(self.running.values()):
            self.stop(turn, reason)
        await asyncio.gather(*self._stopping, return_exceptions=True)

    async def start(self, session_id: str, begin: Begin, *, job: str = "", why: str = "") -> LiveTurn:
        """Start answering, first letting a turn that was just stopped finish saving. For `job` and `why`, see `LiveTurn`."""
        if self.why_not and (refusal := await self.why_not(session_id)):
            raise HTTPException(status_code=409, detail=refusal)
        while (previous := self.running.get(session_id)) is not None:
            if not previous.cancel.is_set():
                raise HTTPException(
                    status_code=409,
                    detail=previous.job
                    or previous.why
                    or "This chat is still answering. Stop it or wait for it to finish.",
                )
            await self.finish_stopped(previous)
            if self.running.get(session_id) is previous:
                self.running.pop(session_id)
        # No await from the check above to here, so two requests cannot both get through
        turn = LiveTurn(session_id=session_id, job=job, why=why)
        turn.task = asyncio.create_task(self._drive(turn, begin))
        self.running[session_id] = turn
        return turn

    async def _drive(self, turn: LiveTurn, begin: Begin) -> None:
        """Run a turn to its end, independent of whether the client is still connected."""
        try:
            async for ev in await begin(turn):
                turn.events.put_nowait(ev)
        except asyncio.CancelledError:
            turn.events.put_nowait(
                StreamEvent(type="aborted", data={"reason": "cancelled_by_user"})
            )
            raise
        except Exception as exc:  # pragma: no cover - defensive SSE error boundary
            logging.getLogger(__name__).exception("An answer ended with an error")
            turn.events.put_nowait(
                StreamEvent(
                    type="error",
                    data={"message": f"{type(exc).__name__}: {exc}"},
                )
            )
        finally:
            if self.running.get(turn.session_id) is turn:
                self.running.pop(turn.session_id)
            turn.events.put_nowait(None)

    def stream(self, turn: LiveTurn) -> StreamingResponse:
        """Send the events of a turn to the client. The turn stops when the client goes away."""

        async def event_generator() -> AsyncIterator[str | bytes]:
            finished = False
            try:
                while True:
                    try:
                        ev = await asyncio.wait_for(
                            turn.events.get(), timeout=self._keepalive_s
                        )
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    if ev is None:
                        finished = True
                        break
                    payload = json.dumps(ev.data, ensure_ascii=False)
                    yield f"event: {ev.type}\ndata: {payload}\n\n".encode("utf-8", "replace")
            finally:
                if not finished:
                    self.stop(turn, "Stream disconnected.")

        return StreamingResponse(event_generator(), media_type="text/event-stream")
