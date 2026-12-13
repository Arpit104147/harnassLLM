"""Phase 3 user-gated `web` tool: keyless ddgs search + bounded trafilatura URL reader."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from harnass.config import HarnessConfig
from harnass.engine.worklog import SecretScrubber
from harnass.models import SessionInfo, ToolCall, ToolExecutionResult
from harnass.permissions.broker import PermissionManager
from harnass.storage.layout import WorkspaceLayout


_MAX_DOWNLOAD_BYTES = 4 * 1024 * 1024
_MAX_WINDOW_CHARS = 4_200
_SCHEME_PREFIX_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.\-]*):/{0,2}")
_BLOCKED_HOSTS = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata.google.internal",
        "169.254.169.254",
    }
)

SearchFn = Callable[[str, int], list[dict[str, Any]]]
FetchFn = Callable[[str], Awaitable[tuple[str, str]]]


def _is_blocked_ip(ip_str: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
    )


def validate_public_url(url: str, *, check_dns: bool = True) -> str | None:
    """Validate that `url` uses http(s) and does not point at localhost/private/metadata IPs."""
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return f"Unsupported URL scheme `{scheme or 'none'}`; only http:// and https:// are allowed."

    host = (parsed.hostname or "").strip().lower()
    if not host:
        return "Malformed URL: missing hostname."
    if host in _BLOCKED_HOSTS or host.endswith(".local") or _is_blocked_ip(host):
        return f"Blocked private/local URL host `{host}`."

    if check_dns:
        with suppress(OSError):
            infos = socket.getaddrinfo(host, None)
            for info in infos:
                resolved_ip = info[4][0]
                if _is_blocked_ip(resolved_ip):
                    return f"Blocked URL resolving to private/local IP `{resolved_ip}`."
    return None


def extract_clean_markdown(raw_body: str, content_type: str, url: str) -> str:
    """Extract readable Markdown from HTML via trafilatura with bs4/markdownify fallback."""
    ct_lower = content_type.lower()
    if "text/plain" in ct_lower or "text/markdown" in ct_lower:
        cleaned = raw_body
    else:
        import trafilatura
        from bs4 import BeautifulSoup
        from markdownify import markdownify as html_to_md

        extracted = trafilatura.extract(
            raw_body,
            url=url,
            output_format="markdown",
            include_formatting=True,
            include_links=True,
            include_tables=True,
            include_comments=False,
        )
        if extracted and extracted.strip():
            cleaned = extracted
        else:
            soup = BeautifulSoup(raw_body, "html.parser")
            for tag in soup(["script", "style", "noscript", "svg", "nav", "footer"]):
                tag.decompose()
            title_tag = soup.title.string.strip() if soup.title and soup.title.string else ""
            body_el = soup.body or soup
            md = html_to_md(str(body_el), heading_style="ATX")
            cleaned = f"# {title_tag}\n\n{md}" if title_tag else md

    collapsed = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return SecretScrubber.scrub(collapsed)


def _sync_ddgs_search(query: str, max_results: int = 6) -> list[dict[str, Any]]:
    """Run keyless multi-engine search via `ddgs` with clean backend fallback."""
    from ddgs import DDGS

    last_exc: Exception | None = None
    for backend in ("auto", "duckduckgo", "bing"):
        try:
            with DDGS(timeout=15) as client:
                results = client.text(query, max_results=max_results, backend=backend)
                if results:
                    return list(results)
        except Exception as exc:
            last_exc = exc
            continue
    if last_exc is not None:
        raise last_exc
    return []


class WebTools:
    """Unified user-activated `web(target, start_line)` search and page fetcher."""

    def __init__(
        self,
        *,
        config: HarnessConfig,
        layout: WorkspaceLayout,
        permissions: PermissionManager,
        search_fn: SearchFn | None = None,
        fetch_fn: FetchFn | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.config = config
        self.layout = layout
        self.permissions = permissions
        self._search_fn = search_fn or _sync_ddgs_search
        self._fetch_fn = fetch_fn
        self._http_client = http_client

    async def _default_fetch(self, url: str) -> tuple[str, str]:
        """Download URL content bounded to 4 MB while validating each redirect hop."""
        headers = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) harnassLLM/0.1 (+https://localhost)"
        }
        check_dns = self._fetch_fn is None and self._http_client is None

        async def _get_safe(active_client: httpx.AsyncClient) -> httpx.Response:
            current = url
            for _ in range(6):
                resp = await active_client.get(
                    current, headers=headers, follow_redirects=False, timeout=20.0
                )
                location = resp.headers.get("location")
                if resp.is_redirect and location:
                    next_url = urljoin(current, location.strip())
                    err = validate_public_url(next_url, check_dns=check_dns)
                    if err is not None:
                        raise ValueError(f"Blocked unsafe redirect target `{next_url}`: {err}")
                    current = next_url
                    continue
                resp.raise_for_status()
                return resp
            raise ValueError(f"Too many HTTP redirects fetching `{url}`.")

        client = self._http_client
        if client is not None:
            resp = await _get_safe(client)
        else:
            async with httpx.AsyncClient(follow_redirects=False, timeout=20.0) as local_client:
                resp = await _get_safe(local_client)

        raw = resp.content[:_MAX_DOWNLOAD_BYTES]
        return raw.decode(resp.encoding or "utf-8", errors="replace"), resp.headers.get(
            "content-type", "text/html"
        )

    def _scratch_url_path(self, url: str) -> Path:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]
        return self.layout.scratch_dir / f"web_{digest}.md"

    def _format_window(
        self, url: str, markdown: str, start_line: int
    ) -> tuple[str, str | None]:
        """Return bounded `web_line_cap` (80-120 line) window and optional scratch path."""
        lines = markdown.splitlines()
        total = len(lines)
        cap = max(40, min(120, self.config.web_line_cap))
        start = max(1, min(start_line, max(1, total)))
        end = min(total, start + cap - 1)

        needs_offload = total > cap or len(markdown) > _MAX_WINDOW_CHARS
        scratch_path_str: str | None = None
        if needs_offload:
            cache_path = self._scratch_url_path(url)
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(f"# URL: {url}\n\n{markdown}\n", encoding="utf-8")
            scratch_path_str = str(cache_path)

        slice_text = "\n".join(lines[start - 1 : end]) if total > 0 else "(empty page content)"
        if len(slice_text) > _MAX_WINDOW_CHARS:
            slice_text = slice_text[: _MAX_WINDOW_CHARS - 60].rsplit("\n", 1)[0]
            slice_text += "\n... (line window char-capped)"

        header = f"# Web Page: {url} (lines {start}-{end} of {total})"
        footer_parts: list[str] = []
        if end < total:
            footer_parts.append(f'Next: web(target="{url}", start_line={end + 1})')
        if scratch_path_str:
            try:
                disp_scratch = cache_path.resolve().relative_to(self.layout.workspace_root).as_posix()
            except ValueError:
                disp_scratch = scratch_path_str
            footer_parts.append(f"Full Markdown: {disp_scratch}")
        footer = f"\n[{' | '.join(footer_parts)}]" if footer_parts else ""
        return f"{header}\n{slice_text}{footer}", scratch_path_str

    async def web(self, session: SessionInfo, tc: ToolCall) -> ToolExecutionResult:
        """Handle both web searches and bounded URL Markdown fetches when enabled."""
        ws_root = Path(session.workspace_root).resolve()
        target = str(tc.arguments.get("target", "")).strip()
        if not target:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error="Missing required `target` query or URL.",
            )

        perm = await self.permissions.authorize_network(
            session.id, ws_root, target, web_enabled=session.web_enabled
        )
        if not perm.allowed:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=perm.reason,
            )

        raw_start = tc.arguments.get("start_line", 1)
        try:
            start_line = max(1, int(raw_start or 1))
        except (TypeError, ValueError):
            start_line = 1

        # Reject dangerous non-http URL schemes cleanly (e.g., file:///etc/passwd)
        scheme_match = _SCHEME_PREFIX_RE.match(target)
        is_explicit_url = False
        if scheme_match:
            scheme = scheme_match.group(1).lower()
            if scheme in ("http", "https"):
                is_explicit_url = True
            elif "://" in target or scheme in ("file", "ftp", "javascript", "data"):
                return ToolExecutionResult(
                    tool_call_id=tc.id,
                    tool_name=tc.name,
                    ok=False,
                    output="",
                    error=f"Unsupported URL scheme `{scheme}`; pass plain search keywords or http(s):// URL.",
                )

        if is_explicit_url:
            check_dns = self._fetch_fn is None and self._http_client is None
            url_err = validate_public_url(target, check_dns=check_dns)
            if url_err is not None:
                return ToolExecutionResult(
                    tool_call_id=tc.id,
                    tool_name=tc.name,
                    ok=False,
                    output="",
                    error=url_err,
                )

            cache_path = self._scratch_url_path(target)
            markdown: str | None = None
            if start_line > 1 and cache_path.exists():
                cached_raw = cache_path.read_text(encoding="utf-8")
                prefix = f"# URL: {target}\n\n"
                markdown = (
                    cached_raw[len(prefix) :].strip()
                    if cached_raw.startswith(prefix)
                    else cached_raw.strip()
                )

            if markdown is None:
                try:
                    fetcher = self._fetch_fn or self._default_fetch
                    body, ctype = await fetcher(target)
                except httpx.HTTPError as exc:
                    return ToolExecutionResult(
                        tool_call_id=tc.id,
                        tool_name=tc.name,
                        ok=False,
                        output="",
                        error=f"Failed to fetch `{target}`: {exc}",
                    )
                except Exception as exc:
                    return ToolExecutionResult(
                        tool_call_id=tc.id,
                        tool_name=tc.name,
                        ok=False,
                        output="",
                        error=f"Fetch error for `{target}`: {exc}",
                    )

                markdown = extract_clean_markdown(body, ctype, target)
                if not markdown:
                    return ToolExecutionResult(
                        tool_call_id=tc.id,
                        tool_name=tc.name,
                        ok=False,
                        output="",
                        error=f"No extractable readable text returned from `{target}`.",
                    )

            windowed, scratch_path = self._format_window(target, markdown, start_line)
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=True,
                output=windowed,
                scratch_path=scratch_path,
            )

        # Plain text search query via ddgs
        try:
            results = await asyncio.to_thread(self._search_fn, target, 6)
        except Exception as exc:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=f"Web search failed: {exc}",
            )

        if not results:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=True,
                output=f"No search results found for `{target}`.",
            )

        formatted: list[str] = [f"# Web Search: `{target}`"]
        for idx, item in enumerate(results[:6], start=1):
            title = SecretScrubber.scrub(str(item.get("title") or "Untitled")).strip()
            url = str(item.get("href") or item.get("url") or "").strip()
            snippet = SecretScrubber.scrub(str(item.get("body") or "")).replace("\n", " ").strip()
            formatted.append(f"{idx}. [{title}]({url})")
            if snippet:
                formatted.append(f"   {snippet[:240]}")
        formatted.append("\nPass a relevant URL to `web(target='https://...', start_line=1)` for full details.")
        return ToolExecutionResult(
            tool_call_id=tc.id,
            tool_name=tc.name,
            ok=True,
            output="\n".join(formatted),
        )
