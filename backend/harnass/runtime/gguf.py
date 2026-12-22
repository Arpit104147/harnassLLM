"""Read what a GGUF model file says about itself, without loading the model."""

from __future__ import annotations

import hashlib
import mmap
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any


_STRING, _ARRAY = 8, 9
_NUMBERS = {
    code: struct.Struct("<" + letter)
    for code, letter in {
        0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d",
    }.items()
}
_COUNT = _NUMBERS[10]
_KEPT_ITEMS = 256  # longer lists, such as the vocabulary, are skipped


class GgufError(ValueError):
    """The file is not a usable GGUF model."""


@dataclass(frozen=True)
class GgufHeader:
    """The facts at the start of a model file."""

    values: dict[str, Any]
    # The same for all models that number their tokens alike
    tokenizer_id: str

    @property
    def architecture(self) -> str:
        """Name of the model family, such as `gemma4`."""
        return str(self.values.get("general.architecture", ""))

    def model_value(self, name: str) -> Any:
        """Return a value the file stores under its architecture's name."""
        return self.values.get(f"{self.architecture}.{name}")


class _Reader:
    def __init__(self, data: mmap.mmap) -> None:
        self.data = data
        self.at = 0

    def take(self, kind: struct.Struct) -> Any:
        (value,) = kind.unpack_from(self.data, self.at)
        self.at += kind.size
        return value

    def skip(self, size: int) -> int:
        """Move on and return where the skipped part began."""
        start = self.at
        self.at += size
        if self.at > len(self.data):
            raise GgufError("The model file ends too early. It may not be fully downloaded.")
        return start

    def text(self) -> str:
        size = self.take(_COUNT)
        start = self.skip(size)
        return self.data[start : start + size].decode("utf-8", "replace")

    def value(self, kind: int) -> Any:
        if kind == _STRING:
            return self.text()
        if kind != _ARRAY:
            return self.take(_NUMBERS[kind])
        item_kind = self.take(_NUMBERS[4])
        count = self.take(_COUNT)
        if count <= _KEPT_ITEMS:
            return [self.value(item_kind) for _ in range(count)]
        if item_kind == _STRING:
            for _ in range(count):
                self.skip(self.take(_COUNT))
        else:
            self.skip(_NUMBERS[item_kind].size * count)
        return None


def read_header(path: Path) -> GgufHeader:
    """Read the facts at the start of a GGUF file. The file is never changed."""
    values: dict[str, Any] = {}
    tokenizer_id = ""
    try:
        with path.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
            if data[:4] != b"GGUF":
                raise GgufError("This is not a GGUF model file.")
            reader = _Reader(data)
            reader.skip(4)
            if reader.take(_NUMBERS[4]) not in (2, 3):
                raise GgufError("This model file has an unknown GGUF version.")
            reader.take(_COUNT)  # number of tensors
            for _ in range(reader.take(_COUNT)):
                key = reader.text()
                kind = reader.take(_NUMBERS[4])
                start = reader.at
                values[key] = reader.value(kind)
                if key == "tokenizer.ggml.tokens":
                    tokenizer_id = hashlib.sha256(data[start : reader.at]).hexdigest()[:16]
    except (struct.error, KeyError, OverflowError) as exc:
        raise GgufError("The model file is damaged.") from exc
    except ValueError as exc:
        if isinstance(exc, GgufError):
            raise
        raise GgufError("The model file is empty.") from exc  # an empty file cannot be mapped
    return GgufHeader(values=values, tokenizer_id=tokenizer_id)
