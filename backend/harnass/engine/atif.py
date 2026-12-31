"""Writes what a headless run did as an ATIF file, the format of Harbor for the steps of an agent.

One step holds one reply of the model: its text, its thinking, the tools it called and what came back.
https://docs.harborframework.com/agents/atif
"""

from __future__ import annotations

import json
from pathlib import Path
import time
from typing import Any
import uuid

import harnass
from harnass.in_place import put_in_place
from harnass.models import utc_now_iso

VERSION = "ATIF-v1.8"
_SECONDS_BETWEEN_SAVES = 10.0


class AtifLog:
    """Collects the events of a run. It saves now and then, so that a run that is killed leaves its steps too."""

    def __init__(self, path: Path, *, task: str, model: str, effort: str = "") -> None:
        self.path = path
        self.model = model
        self.effort = effort
        self.session_id = uuid.uuid4().hex
        self.extra: dict[str, Any] = {}
        self.more_metrics: dict[str, Any] = {}  # the app's own numbers, in `final_metrics.extra.harnassllm`
        self._helper = {"prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0}  # what `explore` used
        self._text: list[str] = []
        self._thinking: list[str] = []
        self._steps: list[dict[str, Any]] = [{"source": "user", "message": task, "timestamp": utc_now_iso()}]
        self._saved_at = 0.0

    def see(self, kind: str, data: dict[str, Any]) -> None:
        """Take in one event of the loop."""
        if kind == "content_delta":
            self._text.append(str(data.get("delta", "")))
        elif kind == "thinking_delta":
            self._thinking.append(str(data.get("delta", "")))
        elif kind == "content_recalled":  # what it wrote was half a tool call
            self._text.clear()
        elif kind == "telemetry":  # comes once after each reply
            metrics = {name: int(data.get(name) or 0) for name in ("prompt_tokens", "completion_tokens")}
            if data.get("cached_tokens") is not None:
                metrics["cached_tokens"] = int(data["cached_tokens"])
            self._add_reply(metrics, (data.get("timing") or {}).get("effort"))
        elif kind == "tool_call":
            if self._steps[-1]["source"] != "agent":  # the app looked something up by itself
                self._steps.append(self._agent_step(message="", llm_call_count=0))
            self._steps[-1].setdefault("tool_calls", []).append(
                {
                    "tool_call_id": str(data.get("id", "")),
                    "function_name": str(data.get("name", "")),
                    "arguments": data.get("arguments") or {},
                }
            )
        elif kind == "tool_result":
            self._add_result(data)
        elif kind == "verify_nudge":
            files = ", ".join(str(f) for f in data.get("files") or [])
            self._say(f"The app asked the model to check its changes: {files}")
        elif kind == "report":
            self._say(f"The app told the model that it goes in circles: {data.get('detail', '')}")
        elif kind == "test_check":
            self._say(f"The app ran the project's tests: {data.get('for_user', '')}")
        elif kind in ("done", "aborted", "error"):
            if "".join(self._text).strip():
                self._add_reply(None)
            self.extra["ended"] = kind if kind != "error" else str(data.get("message", "error"))[:500]
        if kind in ("telemetry", "tool_result") and time.monotonic() - self._saved_at > _SECONDS_BETWEEN_SAVES:
            self.save()

    def count_helper(self, data: dict[str, Any]) -> None:
        """Add what the search helper `explore` read and wrote. Its replies are no steps of their own."""
        for name in self._helper:
            self._helper[name] += int(data.get(name) or 0)

    def add_analytics(self, record: Any) -> None:
        """Put what ATIF has no field for into `final_metrics.extra.harnassllm`: shortenings, repairs, checks, memory, agents.

        `record` is the run's SessionAnalytics. Its token numbers are not copied, because the steps hold them already.
        """
        found = record.compressions
        self.more_metrics = {
            "context_compressions": [e.model_dump() for e in found.events],
            "compressions_by_kind": found.by_kind,
            "summaries": {
                "requests": found.summary_requests.value,
                "prompt_tokens": found.summary_input_tokens.value,
                "completion_tokens": found.summary_output_tokens.value,
                "time_ms": found.summary_time_ms.value,
            },
            "correction_rounds": record.correction_rounds.value,
            "verification": record.verification.model_dump(exclude={"note"}),
            "process_ram_peak_mb": record.ram_peak_mb.value,
            "process_ram_average_mb": record.ram_average_mb.value,
            "process_ram_source": record.ram_peak_mb.source,
            "agents": [a.model_dump() for a in record.agents],
            "cost": {"amounts": record.cost.amounts, "source": record.cost.source, "free_requests": record.cost.free_requests},
        }
        if record.paid_equivalent.amounts:  # never part of what was charged
            self.more_metrics["paid_equivalent"] = {"amounts": record.paid_equivalent.amounts, "source": "estimated"}

    def _agent_step(self, **fields: Any) -> dict[str, Any]:
        return {"source": "agent", "timestamp": utc_now_iso(), "model_name": self.model, **fields}

    def _add_reply(self, metrics: dict[str, int] | None, sent: str | None = None) -> None:
        step = self._agent_step(message="".join(self._text).strip(), llm_call_count=1)
        if thinking := "".join(self._thinking).strip():
            step["reasoning_content"] = thinking
        if effort := self.effort if sent is None else sent:  # the app may have chosen another one for this reply
            step["reasoning_effort"] = effort
        if metrics:
            step["metrics"] = metrics
        self._steps.append(step)
        self._text.clear()
        self._thinking.clear()

    def _add_result(self, data: dict[str, Any]) -> None:
        call_id = str(data.get("tool_call_id", ""))
        step = next(
            (s for s in reversed(self._steps) if any(c["tool_call_id"] == call_id for c in s.get("tool_calls", []))),
            None,
        )
        if step is None:
            return
        parts = (str(data.get("output") or ""), str(data.get("error") or ""))
        result = {"source_call_id": call_id, "content": "\n".join(p for p in parts if p)}
        step.setdefault("observation", {"results": []})["results"].append(result)

    def _say(self, message: str) -> None:
        self._steps.append({"source": "system", "timestamp": utc_now_iso(), "message": message})

    def document(self) -> dict[str, Any]:
        """Return the whole run so far."""
        measured = [s["metrics"] for s in self._steps if "metrics" in s]
        total = {f"total_{name}": sum(m.get(name, 0) for m in measured) + n for name, n in self._helper.items()}
        if not any("cached_tokens" in m for m in measured):
            del total["total_cached_tokens"]  # the server does not say it
        helper = {f"explore_{name}": n for name, n in self._helper.items() if n}
        return {
            "schema_version": VERSION,
            "session_id": self.session_id,
            "agent": {"name": "harnassllm", "version": harnass.__version__, "model_name": self.model},
            "steps": [{"step_id": n, **step} for n, step in enumerate(self._steps, start=1)],
            "final_metrics": {
                **total,
                "total_steps": len(self._steps),
                "extra": {
                    "largest_prompt_tokens": max((m["prompt_tokens"] for m in measured), default=0), **helper,
                    **({"harnassllm": self.more_metrics} if self.more_metrics else {}),
                },
            },
            "extra": self.extra,
        }

    def save(self) -> None:
        """Write the file in one go, so that nobody ever reads half of it."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        draft = self.path.with_name(f"{self.path.name}.part")
        draft.write_text(json.dumps(self.document(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        put_in_place(draft, self.path)
        self._saved_at = time.monotonic()
