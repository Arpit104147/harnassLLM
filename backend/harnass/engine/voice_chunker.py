"""Streaming Markdown-to-speech clause chunker with Code-mode silent code handling."""

from __future__ import annotations

import re
from dataclasses import dataclass, field


_SENTENCE_END_RE = re.compile(r"[.?!।:;](?:\s|$)|\n+")
_CLAUSE_BREAK_RE = re.compile(r",\s+")
_URL_RE = re.compile(r"https?://\S+")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_LATEX_BLOCK_RE = re.compile(r"\$\$[\s\S]*?\$\$")
_LATEX_INLINE_RE = re.compile(r"\\(?:frac|sqrt|sum|int|text|mathrm|mathbf)\{([^}]*)\}")
_MD_STYLE_RE = re.compile(r"[*_~#>|]+")
_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+", re.MULTILINE)


def strip_markdown_for_speech(text: str) -> str:
    """Turn Markdown prose into clean, natural text ready for neural TTS."""
    out = _LATEX_BLOCK_RE.sub(" (formula on screen) ", text)
    out = _MD_LINK_RE.sub(r"\1", out)
    out = _URL_RE.sub("link", out)
    out = _LATEX_INLINE_RE.sub(r"\1", out)
    out = _INLINE_CODE_RE.sub(r"\1", out)
    out = _BULLET_RE.sub("", out)
    out = _MD_STYLE_RE.sub(" ", out)
    out = out.replace("`", "").replace("\\", " ")
    out = re.sub(r"\s+", " ", out).strip()
    return out


@dataclass
class VoiceClauseChunker:
    """Buffers streaming LLM `content_delta` tokens into low-latency speakable clauses.

    - Suppresses raw fenced code blocks (speaks a concise cue instead while code streams visually).
    - Flushes the first clause aggressively (~8 words at a comma, or first sentence break)
      so time-to-first-audio tracks TTFT + ~120 ms.
    """

    code_cue_spoken: str = "I've written the code on screen."
    _raw_buf: str = ""
    _in_fence: bool = False
    _fence_announced: bool = False
    _emitted_any: bool = False
    _clauses: list[str] = field(default_factory=list)

    def feed(self, delta: str) -> list[str]:
        if not delta:
            return []
        self._raw_buf += delta
        ready: list[str] = []

        while True:
            fence_pos = self._raw_buf.find("```")
            if self._in_fence:
                if fence_pos == -1:
                    # Stay silent while streaming code; keep trailing 2 chars in case fence splits
                    if len(self._raw_buf) > 2:
                        self._raw_buf = self._raw_buf[-2:]
                    break
                # Closing fence found; resume prose after newline/backticks
                self._raw_buf = self._raw_buf[fence_pos + 3 :]
                self._in_fence = False
                self._fence_announced = False
                continue

            if fence_pos != -1:
                before = self._raw_buf[:fence_pos]
                ready.extend(self._drain_prose(before, force=True))
                self._raw_buf = self._raw_buf[fence_pos + 3 :]
                self._in_fence = True
                if not self._fence_announced:
                    ready.append(self.code_cue_spoken)
                    self._emitted_any = True
                    self._fence_announced = True
                continue

            # Hold back up to 2 trailing backticks so a split ``` fence isn't spoken
            safe_len = len(self._raw_buf)
            if self._raw_buf.endswith("``"):
                safe_len -= 2
            elif self._raw_buf.endswith("`"):
                safe_len -= 1
            if safe_len <= 0:
                break
            emitted = self._drain_prose(self._raw_buf[:safe_len], force=False)
            if emitted:
                ready.extend(emitted)
                self._raw_buf = self._raw_buf[safe_len:]
            break

        self._clauses.extend(ready)
        return ready

    def flush(self) -> list[str]:
        """Emit any remaining buffered prose at end-of-turn."""
        if self._in_fence:
            self._raw_buf = ""
            return []
        out = self._drain_prose(self._raw_buf, force=True)
        self._raw_buf = ""
        self._clauses.extend(out)
        return out

    def reset(self) -> None:
        self._raw_buf = ""
        self._in_fence = False
        self._fence_announced = False
        self._emitted_any = False
        self._clauses.clear()

    def _drain_prose(self, text: str, *, force: bool) -> list[str]:
        if not text:
            return []
        out: list[str] = []
        remainder = text
        while remainder:
            match = _SENTENCE_END_RE.search(remainder)
            if match:
                piece = remainder[: match.end()]
                remainder = remainder[match.end() :]
                cleaned = strip_markdown_for_speech(piece)
                if cleaned and any(ch.isalnum() for ch in cleaned):
                    out.append(cleaned)
                    self._emitted_any = True
                continue

            # Early first-clause flush on comma >= 8 words for instant voice start
            word_count = len(remainder.split())
            comma_threshold = 8 if not self._emitted_any else 22
            if word_count >= comma_threshold:
                cm = _CLAUSE_BREAK_RE.search(remainder)
                if cm and len(remainder[: cm.start()].split()) >= (6 if not self._emitted_any else 12):
                    piece = remainder[: cm.end()]
                    remainder = remainder[cm.end() :]
                    cleaned = strip_markdown_for_speech(piece)
                    if cleaned and any(ch.isalnum() for ch in cleaned):
                        out.append(cleaned)
                        self._emitted_any = True
                    continue

            if force:
                cleaned = strip_markdown_for_speech(remainder)
                if cleaned and any(ch.isalnum() for ch in cleaned):
                    out.append(cleaned)
                    self._emitted_any = True
                remainder = ""
                break
            else:
                # Re-attach un-flushed tail to _raw_buf if called on a slice
                break
        if not force and remainder and remainder != text:
            self._raw_buf = remainder + self._raw_buf[len(text) :]
        return out
