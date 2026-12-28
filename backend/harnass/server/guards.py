"""Who may talk to the server: only the app, with its password, and only under the server's own name."""

from __future__ import annotations

import secrets
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse


def _host_name(header: str) -> str:
    """Return the name in a Host header such as `localhost:8765` or `[::1]:8765`."""
    name = header[1:].partition("]")[0] if header.startswith("[") else header.partition(":")[0]
    return name.lower()


def add_guards(app: FastAPI, token: str | None, allowed_hosts: frozenset[str] | None) -> None:
    """Check each request before it reaches a route. What is added last looks first."""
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
