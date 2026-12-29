"""Cut the sound of a microphone into what was said, at the pauses."""

from __future__ import annotations

import array
import math
import sys
from collections import deque

from harnass.voice.sound import RATE


_FRAME_MS = 20
_FRAME_BYTES = RATE * _FRAME_MS // 1000 * 2
_BEFORE = 300 // _FRAME_MS  # frames kept from before the first loud one, so no word loses its beginning
_LOUD_OF = (4, 6)  # so many of the last frames have to be loud before it counts as speech
_SHORTEST = 240 // _FRAME_MS  # loud frames: less than this was a knock or a cough
_LONGEST_S = 60
_QUIETEST = 0.006  # below this it is never speech


def loudness(pcm: bytes) -> float:
    """How loud a piece of 16 bit sound is, from 0 to 1."""
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    return math.sqrt(sum(s * s for s in samples) / len(samples)) / 32768 if samples else 0.0


class Utterances:
    """Takes sound in pieces of any size, and gives back each thing that was said."""

    def __init__(self, pause_ms: int = 1200) -> None:
        self._pause = max(1, pause_ms // _FRAME_MS)
        self._noise = 0.0  # how loud the room is without speech
        self._rest = b""
        self.forget()

    def forget(self) -> None:
        """Drop what was heard, such as the app's own voice."""
        self._before: deque[bytes] = deque(maxlen=_BEFORE)
        self._last: deque[bool] = deque(maxlen=_LOUD_OF[1])
        self._said: list[bytes] = []
        self._loud = self._quiet = 0
        self.level = 0.0

    @property
    def talking(self) -> bool:
        """Whether somebody is speaking right now."""
        return bool(self._said)

    @property
    def so_far(self) -> bytes:
        """What was said since the last pause."""
        return b"".join(self._said)

    def take(self, pcm: bytes) -> list[bytes]:
        """Add sound with 16,000 samples a second. Returns what is complete now."""
        self._rest += pcm
        done: list[bytes] = []
        while len(self._rest) >= _FRAME_BYTES:
            frame, self._rest = self._rest[:_FRAME_BYTES], self._rest[_FRAME_BYTES:]
            if (complete := self._frame(frame)) is not None:
                done.append(complete)
        return done

    def _frame(self, frame: bytes) -> bytes | None:
        self.level = loudness(frame)
        limit = max(_QUIETEST, self._noise * 3)
        loud = self.level > limit
        self._last.append(loud)
        if not self._said:
            if not self._noise:
                self._noise = min(self.level, _QUIETEST)
            elif not loud:
                self._noise += (self.level - self._noise) * 0.05
            else:  # a fan that was switched on is noise after a while
                self._noise += (self.level - self._noise) * 0.004
            self._before.append(frame)
            if sum(self._last) >= _LOUD_OF[0]:
                self._said, self._loud, self._quiet = list(self._before), sum(self._last), 0
                self._before.clear()
            return None
        self._said.append(frame)
        self._loud += loud
        self._quiet = 0 if loud else self._quiet + 1
        if self._quiet < self._pause and len(self._said) * _FRAME_MS < _LONGEST_S * 1000:
            return None
        said, enough = self.so_far, self._loud >= _SHORTEST
        level = self.level
        self.forget()
        self.level = level
        return said if enough else None
