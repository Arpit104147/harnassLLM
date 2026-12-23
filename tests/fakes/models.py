"""Tiny model files with real headers."""

import struct
from pathlib import Path
from typing import Any


def _text(value: str) -> bytes:
    raw = value.encode()
    return struct.pack("<Q", len(raw)) + raw


def _value(value: Any) -> bytes:
    if isinstance(value, bool):
        return struct.pack("<I?", 7, value)
    if isinstance(value, int):
        return struct.pack("<II", 4, value)
    if isinstance(value, float):
        return struct.pack("<If", 6, value)
    if isinstance(value, list):
        body = b"".join(_text(v) for v in value)
        return struct.pack("<IIQ", 9, 8, len(value)) + body
    return struct.pack("<I", 8) + _text(value)


def model_bytes(values: dict[str, Any], *, padding: int = 0) -> bytes:
    """Return a small but valid GGUF file with the given facts."""
    body = b"".join(_text(k) + _value(v) for k, v in values.items())
    return b"GGUF" + struct.pack("<IQQ", 3, 0, len(values)) + body + b"\0" * padding


def write_model(path: Path, values: dict[str, Any], *, padding: int = 0) -> Path:
    """Write a small but valid GGUF file with the given facts."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(model_bytes(values, padding=padding))
    return path


def chat_model(**extra: Any) -> dict[str, Any]:
    """Return the facts of a typical chat model."""
    return {
        "general.architecture": "llama",
        "general.size_label": "9B",
        "llama.context_length": 32768,
        "llama.block_count": 24,
        "tokenizer.ggml.tokens": [f"t{i}" for i in range(300)],
        "tokenizer.chat_template": "{% if tools %}{{ tools }}{% endif %}{{ messages[-1].content }}",
        **extra,
    }
