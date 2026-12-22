"""Find the fastest way to run a model on this computer by trying a few and measuring them."""

from __future__ import annotations

import os
from typing import Any

import httpx
from pydantic import BaseModel, Field

from harnass.runtime.engines import EngineError
from harnass.runtime.library import LibraryModel
from harnass.runtime.process import EngineProcess


# An answer in everyday use: this many new tokens are read, and this many written
_TYPICAL_READ = 600
_TYPICAL_WRITE = 200
_WRITE_TOKENS = 40
# Plain text without repeats, so nothing can be guessed and the numbers are comparable
_PASSAGE = (
    "The harbour lay still before dawn. Fishing boats knocked softly against the quay while a "
    "baker carried warm loaves past shuttered windows. Somewhere above the roofs a radio played "
    "an old song, and gulls argued over scraps near the market hall. A clerk unlocked the post "
    "office, sorted three letters, and wondered why nobody had fixed the clock. By seven the "
    "first tram rattled downhill, full of students, nurses and one sleeping carpenter. "
)
_READ_TIMEOUT_S = 240.0


class SpeedTrial(BaseModel):
    """One way to run the model, and how fast it was."""

    label: str
    settings: dict[str, Any]
    read_speed: float = 0
    write_speed: float = 0
    # How long an everyday answer takes this way
    seconds: float | None = None
    problem: str = ""


class TuningStatus(BaseModel):
    """Progress of the search for the fastest settings."""

    running: bool = False
    model_id: str = ""
    current: int = 0
    trials: list[SpeedTrial] = Field(default_factory=list)
    best: int | None = None
    error: str = ""


def ways_to_run(model: LibraryModel, *, gpu: bool, processors: int | None = None) -> list[SpeedTrial]:
    """List the settings worth trying. Each one means loading the model again, so only a few."""
    count = processors or os.cpu_count() or 4
    # All threads at once wait for each other, and slow cores hold up fast ones
    some, more = max(1, count // 2), max(2, count * 2 // 3)
    if not gpu:
        return [
            SpeedTrial(label=f"{n} processor threads", settings={"cpu_threads": n})
            for n in dict.fromkeys((max(1, count // 3), some, more))
        ]
    ways = [
        SpeedTrial(label="Graphics chip does everything", settings={"gpu_layers": "all"}),
        SpeedTrial(
            label=f"Graphics chip reads, processor writes with {some} threads",
            settings={"gpu_layers": 0, "cpu_threads": some},
        ),
        SpeedTrial(
            label=f"Graphics chip reads, processor writes with {more} threads",
            settings={"gpu_layers": 0, "cpu_threads": more},
        ),
    ]
    if model.experts:
        ways.append(
            SpeedTrial(
                label=f"Experts on the processor with {some} threads, the rest on the graphics chip",
                settings={"gpu_layers": "all", "cpu_expert_layers": model.layers, "cpu_threads": some},
            )
        )
    return ways


async def measure(client: httpx.AsyncClient, process: EngineProcess) -> tuple[float, float]:
    """Return how many tokens per second a loaded model reads and writes."""
    body = {
        "prompt": _PASSAGE * 5,
        "n_predict": _WRITE_TOKENS,
        "ignore_eos": True,
        "cache_prompt": False,
        "temperature": 0,
        "speculative.n_max": 0,
    }
    try:
        response = await client.post(
            f"{process.url}/completion", json=body, headers=process.headers, timeout=_READ_TIMEOUT_S
        )
        timings = response.json()["timings"]
        return float(timings["prompt_per_second"]), float(timings["predicted_per_second"])
    except httpx.TimeoutException as exc:
        raise EngineError("This way is far too slow.") from exc
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        if await process.ended(2):
            raise EngineError(await process.failure()) from exc
        raise EngineError("The engine did not report its speed.") from exc


def everyday_seconds(read_speed: float, write_speed: float) -> float:
    """Return how long an everyday answer takes at these speeds."""
    return _TYPICAL_READ / max(read_speed, 0.01) + _TYPICAL_WRITE / max(write_speed, 0.01)
