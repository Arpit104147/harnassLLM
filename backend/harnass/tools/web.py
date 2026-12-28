"""Phase 3 user-gated `web` tool: keyless ddgs search + bounded trafilatura URL reader."""

from __future__ import annotations

import asyncio
import codecs
import hashlib
import ipaddress
import re
import socket
import tempfile
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse
from urllib.request import getproxies, proxy_bypass

import httpx

from harnass import __version__
from harnass.config import HarnessConfig
from harnass.models import SessionInfo, ToolCall, ToolExecutionResult
from harnass.permissions.broker import PermissionManager
from harnass.scrubber import SecretScrubber
from harnass.storage.layout import WorkspaceLayout
from harnass.tools import documents, stack_exchange


_MAX_DOWNLOAD_BYTES = 4 * 1024 * 1024
_MAX_PDF_BYTES = 20 * 1024 * 1024
_WHOLE_PAGE_S = 60  # a server can send a few letters now and then, for ever
_CHARSET_RE = re.compile(rb"""<meta[^>]{0,200}?charset\s*=\s*["']?\s*([\w.:-]{2,40})""", re.I)
_NO_TEXT_RE = re.compile(r"\s*(image|audio|video|font)/|\s*application/(?:zip|gzip|x-tar|x-7z|x-rar|octet-stream|vnd\.|msword|java-archive|wasm)", re.I)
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
    if inner := getattr(addr, "ipv4_mapped", None):
        return _is_blocked_ip(str(inner))
    return (
        not addr.is_global  # also what is shared inside of a network, such as the addresses of Tailscale
        or addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
    )


def validate_public_url(url: str) -> str | None:
    """Say what is wrong with `url`, unless it uses http(s) and names no private address."""
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return f"Unsupported URL scheme `{scheme or 'none'}`; only http:// and https:// are allowed."

    host = (parsed.hostname or "").strip().lower()
    if not host:
        return "Malformed URL: missing hostname."
    if host in _BLOCKED_HOSTS or host.endswith(".local") or _is_blocked_ip(host):
        return f"Blocked private/local URL host `{host}`."
    return None


class _PublicOnly(httpx.AsyncBaseTransport):
    """Connects only to public addresses, and to the very one that was checked.

    A name can point somewhere else a moment later. So it is looked up once, here, for every
    request and every redirect, and the connection goes to the address that was found.
    """

    def __init__(self) -> None:
        self._direct = httpx.AsyncHTTPTransport()
        self._proxies = {
            scheme: httpx.AsyncHTTPTransport(proxy=address)
            for scheme, address in getproxies().items()
            if scheme in ("http", "https")
        }

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        name = request.url.raw_host.decode("ascii")
        proxy = None if proxy_bypass(name) else self._proxies.get(request.url.scheme)
        try:
            found = await asyncio.get_running_loop().getaddrinfo(name, None, type=socket.SOCK_STREAM)
        except OSError as exc:
            if proxy is None:
                raise httpx.ConnectError(f"There is no website called {name}.") from exc
            found = []  # behind a proxy, often only the proxy can look up names
        addresses = list(dict.fromkeys(str(entry[4][0]) for entry in found))
        for address in addresses:
            if _is_blocked_ip(address):
                raise httpx.ConnectError(f"Blocked URL resolving to private/local IP `{address}`.")
        if proxy is not None:
            return await proxy.handle_async_request(request)

        failure = httpx.ConnectError(f"{name} has no address.")
        for address in addresses:
            pinned = httpx.Request(
                request.method,
                request.url.copy_with(host=address),
                headers=request.headers,  # with the name as its Host
                stream=request.stream,
                extensions={**request.extensions, "sni_hostname": name},
            )
            try:
                return await self._direct.handle_async_request(pinned)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                failure = exc
        raise failure

    async def aclose(self) -> None:
        for transport in (self._direct, *self._proxies.values()):
            await transport.aclose()


def _as_text(raw: bytes, named: str | None) -> str:
    """Decode a page as its server says, as the page says itself, or else as it fits."""
    for mark, name in ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16")):
        if raw.startswith(mark):
            return raw.decode(name, errors="replace")
    inside = _CHARSET_RE.search(raw[:4096])
    for name in (named, inside[1].decode("ascii") if inside else None):
        if name:
            with suppress(LookupError):
                return raw.decode(name, errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as error:  # a long page can be cut off in the middle of a letter
        return raw.decode("utf-8" if error.start > len(raw) - 4 else "cp1252", errors="replace")


async def _pdf_text(raw: bytes) -> str:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "page.pdf"
        path.write_bytes(raw)
        found = await documents.read(path, "pdf")
    return "\n\n".join(f"## Page {place}\n\n{text}" for place, text in found["blocks"] if text)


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


def page_date(raw_body: str, content_type: str, url: str) -> str:
    """Return the day a page was last changed, such as 2026-07-15, or nothing if the page does not say."""
    if said := re.search(r"\bdate=(\d{4}-\d\d-\d\d)", content_type):
        return said[1]
    if content_type and "html" not in content_type.lower():
        return ""
    from htmldate import find_date

    try:  # only what the page says about itself, no guesses from its text
        return find_date(raw_body, extensive_search=False, url=url, max_date=date.today().isoformat()) or ""
    except (ValueError, TypeError, AttributeError):
        return ""


def _address(result: dict[str, Any]) -> str:
    return str(result.get("href") or result.get("url") or "").strip()


# The engines behind the search. The first entry takes two of them by chance, the others are asked
# when that brought too little
_ENGINES = ("auto", "duckduckgo, brave", "yahoo, mojeek", "startpage")
_ENOUGH_RESULTS = 3


def _sync_ddgs_search(query: str, max_results: int = 6) -> list[dict[str, Any]]:
    """Search the web without a key.

    An engine that refuses, finds nothing, or gives links that lead nowhere is made up for by the next one:
    now and then all the addresses are of the kind `/go/v1/…`, a link of the engine's own page.
    """
    from ddgs import DDGS

    found: dict[str, dict[str, Any]] = {}
    problem: Exception | None = None
    for backend in _ENGINES:
        try:
            with DDGS(timeout=15 if backend == "auto" else 8) as client:
                for result in client.text(query, max_results=max_results, backend=backend) or []:
                    if (address := _address(result)).startswith(("http://", "https://")):
                        found.setdefault(address, result)
        except Exception as exc:  # the library also raises when it merely found nothing
            problem = exc
        if len(found) >= min(_ENOUGH_RESULTS, max_results):
            break
    if not found and problem is not None:
        raise problem
    return list(found.values())[:max_results]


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

    async def fetch_page(self, url: str) -> tuple[str, str]:
        """Read a page and its content type, following redirects to public addresses only."""
        if self._http_client is not None:
            return await self._read(self._http_client, url)
        async with httpx.AsyncClient(transport=_PublicOnly()) as client:
            return await self._read(client, url)

    async def _read(self, client: httpx.AsyncClient, url: str) -> tuple[str, str]:
        if asked := stack_exchange.api_address(url):
            with suppress(httpx.HTTPError, ValueError):  # then the page itself is tried
                raw, _ = await self._read_page(client, asked)
                text, day = await asyncio.to_thread(stack_exchange.read_question, raw)
                return text, f"text/markdown; date={day}"
        return await self._read_page(client, url)

    async def _read_page(self, client: httpx.AsyncClient, url: str) -> tuple[str, str]:
        try:
            async with asyncio.timeout(_WHOLE_PAGE_S):
                raw, kind, named = await self._download(client, url)
        except TimeoutError:
            raise ValueError(f"The page did not come to an end within {_WHOLE_PAGE_S} seconds.") from None
        if raw.startswith(b"%PDF"):
            if len(raw) >= _MAX_PDF_BYTES:
                raise ValueError("This PDF is larger than 20 MB.")
            return await _pdf_text(raw), "text/markdown"
        text = _as_text(raw, named)
        if _NO_TEXT_RE.match(kind) or "\0" in text[:4096]:
            raise ValueError(f"This address leads to a file without readable text ({kind.partition(';')[0].strip()}).")
        return text, kind

    async def _download(self, client: httpx.AsyncClient, url: str) -> tuple[bytes, str, str | None]:
        """Follow redirects to the page, and return its content, its kind and the letters that its server names."""
        headers = {"User-Agent": f"Mozilla/5.0 (X11; Linux x86_64) harnassLLM/{__version__}"}
        current = url
        for _ in range(6):
            async with client.stream(
                "GET", current, headers=headers, follow_redirects=False, timeout=20.0
            ) as response:
                location = response.headers.get("location")
                if response.is_redirect and location:
                    next_url = urljoin(current, location.strip())
                    err = validate_public_url(next_url)
                    if err is not None:
                        raise ValueError(f"Blocked unsafe redirect target `{next_url}`: {err}")
                    current = next_url
                    continue
                response.raise_for_status()
                if "," in response.headers.get("content-encoding", ""):
                    # A few kilobytes that are packed twice can fill the whole memory
                    raise ValueError("The page is packed in an unusual way.")
                raw = bytearray()
                async for part in response.aiter_bytes():
                    raw += part
                    if len(raw) >= (_MAX_PDF_BYTES if raw.startswith(b"%PDF") else _MAX_DOWNLOAD_BYTES):
                        break
                most = _MAX_PDF_BYTES if raw.startswith(b"%PDF") else _MAX_DOWNLOAD_BYTES
                return bytes(raw[:most]), response.headers.get("content-type", "text/html"), response.charset_encoding
        raise ValueError(f"Too many HTTP redirects fetching `{url}`.")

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
            footer_parts.append(f'Next: web(target="{url}", start={end + 1})')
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

        raw_start = tc.argument("start", "start_line")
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
            url_err = validate_public_url(target)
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
                    fetcher = self._fetch_fn or self.fetch_page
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

                # Finding the text in a long page takes seconds
                markdown = await asyncio.to_thread(extract_clean_markdown, body, ctype, target)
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

        results = [r for r in results if _address(r).startswith(("http://", "https://"))]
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
            url = _address(item)
            snippet = SecretScrubber.scrub(str(item.get("body") or "")).replace("\n", " ").strip()
            formatted.append(f"{idx}. [{title}]({url})")
            if snippet:
                formatted.append(f"   {snippet[:240]}")
        formatted.append("\nOpen the best one with web and its URL.")
        return ToolExecutionResult(
            tool_call_id=tc.id,
            tool_name=tc.name,
            ok=True,
            output="\n".join(formatted),
        )
