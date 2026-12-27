"""Learns how many tokens a model really counts.

The app estimates tokens from the length of a text, which takes no time but can be far off. Models
split text differently, and their chat templates add words of their own. So every exact count that
an engine reports corrects the next estimates.
"""

from __future__ import annotations

from dataclasses import dataclass, replace


# Two counts have to be this far apart to show how fast the difference grows
_ENOUGH_NEW_TOKENS = 200
_FAR_BELOW = 2  # less than half of the last count


@dataclass
class _Scale:
    """A line through the last two exact counts."""

    estimate: int
    exact: int
    slope: float = 1.0


_scales: dict[tuple[str, str], _Scale] = {}


def learn(session_id: str, model_id: str, estimate: int, exact: int) -> None:
    """Remember what a prompt that was estimated at `estimate` tokens really has."""
    if estimate <= 0 or exact <= 0:
        return
    before = _scales.get((session_id, model_id)) or _scales.get(("", model_id))
    slope = before.slope if before else 1.0
    if before and abs(estimate - before.estimate) >= _ENOUGH_NEW_TOKENS:
        slope = (exact - before.exact) / (estimate - before.estimate)
    scale = _Scale(estimate, exact, min(4.0, max(0.5, slope)))
    _scales[session_id, model_id] = scale
    # The first count of a model shows what its chat template adds in every session
    _scales.setdefault(("", model_id), replace(scale))


def correct(session_id: str, model_id: str, estimate: int) -> int:
    """Turn an estimate into the number the model would count, as far as that is known."""
    scale = _scales.get((session_id, model_id)) or _scales.get(("", model_id))
    if scale is None:
        return estimate
    found = scale.exact + (estimate - scale.estimate) * scale.slope
    if estimate * _FAR_BELOW < scale.estimate:
        # How fast it grew at the end says nothing about a chat that was just made much shorter
        share = scale.exact / scale.estimate
        found = min(max(found, estimate * min(1.0, share)), estimate * max(1.0, share))
    return max(0, round(found))
