"""Who may talk to the server: only the app, with its password, and only under the server's own name."""

from __future__ import annotations

import errno
import secrets
import sqlite3
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from harnass.letters import cleaned_json


class _WholeLetters:
    """Repairs halved letters in what the page sends, such as a text that was cut in the middle of an emoji."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = dict(scope.get("headers") or ()).get(b"content-type", b"") if scope["type"] == "http" else b""
        if not kind.startswith(b"application/json"):
            return await self._app(scope, receive, send)
        seen, body = [await receive()], b""
        while seen[-1]["type"] == "http.request" and seen[-1].get("more_body"):
            seen.append(await receive())
        if seen[-1]["type"] == "http.request":  # else the page went away, and what comes behind decides about that
            body = cleaned_json(b"".join(message.get("body", b"") for message in seen))
            seen = [{"type": "http.request", "body": body, "more_body": False}]
            sizes = {b"content-length": str(len(body)).encode()}
            scope = {**scope, "headers": [(name, sizes.get(name, value)) for name, value in scope["headers"]]}

        async def again() -> Message:
            return seen.pop(0) if seen else await receive()

        await self._app(scope, again, send)


_FULL = 507, "The disk is full. Make some room and try it again."


def _in_words(problem: Exception) -> tuple[int, str] | None:
    """What the computer does not allow or cannot hold. Every other mistake is one of the app."""
    match problem:
        case OverflowError():
            return 422, "This number is too large."
        case PermissionError():
            return 403, f"The app may not write here: {problem.filename}. Change the rights of the folder, or take another one."
        case OSError(errno=errno.ENAMETOOLONG):
            return 422, "This name is too long for a file or a folder."
        case OSError(errno=errno.ENOSPC):
            return _FULL
        case sqlite3.OperationalError() if "is full" in str(problem):
            return _FULL
        case ValueError() if "null" in str(problem):
            return 422, "This text holds a character that no name can have."
    return None


async def _explain(_request: Request, problem: Exception) -> JSONResponse:
    if (known := _in_words(problem)) is None:
        raise problem
    return JSONResponse({"detail": known[1]}, status_code=known[0])


def _host_name(header: str) -> str:
    """Return the name in a Host header such as `localhost:8765` or `[::1]:8765`."""
    name = header[1:].partition("]")[0] if header.startswith("[") else header.partition(":")[0]
    return name.lower()


def add_guards(app: FastAPI, token: str | None, allowed_hosts: frozenset[str] | None) -> None:
    """Check each request before it reaches a route. What is added last looks first."""
    for kind in (ValueError, OverflowError, OSError, sqlite3.OperationalError):
        app.add_exception_handler(kind, _explain)
    app.add_middleware(_WholeLetters)
    if token:

        @app.middleware("http")
        async def _bearer_auth_guard(request: Request, call_next: Any) -> Any:
            if request.method == "OPTIONS" or request.url.path == "/health":
                return await call_next(request)
            auth_header = request.headers.get("authorization", "")
            prefix = "Bearer "
            if not auth_header.startswith(prefix):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Missing or invalid Bearer token."},
                )
            supplied = auth_header[len(prefix) :].strip()
            if not secrets.compare_digest(supplied, token):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Unauthorized Bearer token."},
                )
            return await call_next(request)

    # Around the check of the password, or a page could not read that its password is missing
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:15173",
            "http://127.0.0.1:15173",
            "tauri://localhost",
            "http://tauri.localhost",
            "https://tauri.localhost",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["Authorization", "Content-Type"],
    )

    if allowed_hosts is not None:

        @app.middleware("http")
        async def _host_guard(request: Request, call_next: Any) -> Any:
            if _host_name(request.headers.get("host", "")) not in allowed_hosts:
                return JSONResponse(status_code=403, content={"detail": "Unknown host name."})
            return await call_next(request)
