"""Every call is looked at before it runs: harmless slips are fixed, nothing that changes something is guessed,
a call sent twice runs once, commands that only look run beside the reads, and changes keep their order."""

import asyncio
import json
from pathlib import Path

import pytest

from harnass.engine.tool_check import UNREADABLE, check_call, fit, fixed_name, told_tools
from harnass.engine.tool_schemas import build_tool_schemas, constrained
from harnass.models import ToolCall, ToolExecutionResult
from harnass.providers._streaming import build_openai_payload
from harnass.providers.base import ProviderStreamChunk
from tests.test_loop_safety import ScriptedProviderAdapter, _setup_loop

_TOLD = told_tools(build_tool_schemas(has_map=True, servers_enabled=True, web_enabled=True))


def _check(name: str, **arguments: object):
    return check_call(ToolCall(id="c", name=name, arguments=arguments), _TOLD, extra=("calc_add",))


@pytest.mark.parametrize(
    ("value", "kind", "meant"),
    [
        ("5", "integer", 5),
        (" 12 ", "integer", 12),
        ("9.0", "integer", 9),
        (7.0, "integer", 7),
        ("2.5", "number", 2.5),
        ("true", "boolean", True),
        ("No", "boolean", False),
        (1, "boolean", True),
        (15, "string", "15"),
        ('[{"old": "a", "new": "b"}]', "array", [{"old": "a", "new": "b"}]),
        ({"a": 1}, "string", {"a": 1}),  # a JSON file sent as an object, which the edit writes as JSON
    ],
)
def test_harmless_kinds_are_fixed(value: object, kind: str, meant: object) -> None:
    assert fit(value, kind) == meant


def test_numbers_and_switches_that_are_written_as_text() -> None:
    checked = _check("read", path="a.py", start="5", end="9")
    assert not checked.error and not checked.notes
    assert checked.call.arguments == {"path": "a.py", "start": 5, "end": 9}
    assert _check("inspect_page", url="http://localhost:3000", screenshot="true").call.arguments["screenshot"] is True


def test_other_names_of_arguments_stay() -> None:
    sent = {"file_path": "a.py", "old_string": "x = 1", "new_string": "x = 2", "replace_all": "false"}
    checked = _check("edit", **sent)
    assert not checked.error and not checked.notes
    assert checked.call.arguments == {**sent, "replace_all": False}
    # Without old, the new text is the whole file
    assert not _check("write_file", path="a.py", content="print(1)\n").error


def test_a_missing_argument_is_refused_with_a_clear_reason() -> None:
    assert _check("search", path="src").error == "Missing required `pattern` argument."
    assert _check("read", path="  ").error == "Missing required `path` argument."
    assert _check("search", query="TODO").call.arguments == {"query": "TODO"}  # its other name


@pytest.mark.parametrize(
    ("name", "arguments", "missing"),
    [
        ("run", {"cmd": "rm -rf build"}, "command"),
        ("edit", {"filename": "a.py", "content": "x"}, "path"),
        ("edit", {"file": "a.py", "old": "a", "new": "b"}, "path"),
        ("server_stop", {"id": "s1"}, "server_id"),
    ],
)
def test_what_changes_something_is_never_guessed(name: str, arguments: dict, missing: str) -> None:
    checked = _check(name, **arguments)
    assert checked.error.startswith(f"Missing required `{missing}` argument.")
    assert "never guesses" in checked.error
    assert checked.call.arguments == arguments  # left as it was sent


def test_a_tool_that_only_reads_takes_an_argument_that_is_plainly_meant() -> None:
    checked = _check("read", filename="a.py")
    assert checked.call.arguments == {"path": "a.py"}
    assert checked.notes == ["`filename` was taken as `path`."]


def test_unknown_arguments_are_left_out_with_a_note() -> None:
    checked = _check("read", path="a.py", verbose=True)
    assert checked.call.arguments == {"path": "a.py"}
    assert checked.notes == ["`read` takes no `verbose`. It was left out."]
    assert _check("run", command="ls", timeout_s="30", cwd="src").call.arguments == {
        "command": "ls", "timeout_s": 30, "cwd": "src"
    }  # fmt: skip


def test_a_value_of_the_wrong_kind() -> None:
    read = _check("read", path="a.py", start="ten")
    assert read.call.arguments == {"path": "a.py"}
    assert read.notes == ["`start` was not a whole number, so it was left out."]
    assert _check("edit", path="a.py", old="a", new="b", all="maybe").error.startswith("`all` must be true or false")
    assert _check("run", command="sleep 1", timeout="long").error.startswith("`timeout` must be a whole number")


@pytest.mark.parametrize(
    ("sent", "meant"),
    [("read_file", "read"), ("Read", "read"), ("functions.read", "read"), ("grep", "search"), ("serach", "search")],
)
def test_a_slip_in_the_name_of_a_tool_that_only_reads(sent: str, meant: str) -> None:
    checked = _check(sent, path="a.py", pattern="x") if meant == "search" else _check(sent, path="a.py")
    assert checked.call.name == meant
    assert checked.notes[0] == f"There is no tool `{sent}`, so this ran as `{meant}`."


@pytest.mark.parametrize("sent", ["Edit", "edti", "run_command", "delete_file", "explor"])
def test_no_name_is_guessed_for_what_changes_something_or_asks_a_model(sent: str) -> None:
    assert fixed_name(sent, _TOLD) is None
    assert _check(sent, path="a.py").call.name == sent  # the loop says there is no such tool


def test_arguments_that_could_not_be_read() -> None:
    assert _check("read", _raw="{path: ").error == UNREADABLE
    assert _check("read", _positional=["a.py", 3]).call.arguments == {"path": "a.py", "start": 3}
    assert "Nothing was run" in _check("edit", _positional=["a.py", "new text"]).error


def test_tools_of_other_programs_are_left_to_their_own_check() -> None:
    assert _check("calc_add", a="1.5", extra=True).call.arguments == {"a": "1.5", "extra": True}


# ---------------------------------------------------------------- in the loop


def _step(*calls: tuple[str, dict]) -> list[ProviderStreamChunk]:
    deltas = [
        {"index": n, "id": f"x{n}", "function": {"name": name, "arguments": json.dumps(arguments)}}
        for n, (name, arguments) in enumerate(calls)
    ]
    return [ProviderStreamChunk(content_delta="Working", tool_call_deltas=deltas, prompt_tokens=100, completion_tokens=10)]


_DONE = [ProviderStreamChunk(content_delta="Done.", prompt_tokens=120, completion_tokens=2)]


class _Tools:
    """Tools that note what ran, in which order, and how many ran at the same time."""

    def __init__(self, loop) -> None:
        self.ran: list[str] = []
        self.now = self.most = 0
        for name in ("read", "edit", "run", "search"):
            loop.register_tool(name, self._handler(name))

    def _handler(self, name: str):
        async def handle(tc: ToolCall) -> ToolExecutionResult:
            self.now += 1
            self.most = max(self.most, self.now)
            self.ran.append(f"{name}:{tc.argument('path', 'command', 'pattern')}")
            await asyncio.sleep(0.02)
            self.now -= 1
            return ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=True, output=f"{name} done")

        return handle


async def _run(tmp_path: Path, *steps: list[ProviderStreamChunk], adapter_class=ScriptedProviderAdapter, **settings):
    adapter = adapter_class([*steps, _DONE, _DONE, _DONE])  # an edit nobody tried out yet is asked about
    cfg, _, store, session, loop = await _setup_loop(tmp_path, adapter)
    for name, value in settings.items():
        setattr(cfg, name, value)
    tools = _Tools(loop)
    try:
        events = [e async for e in loop.run_turn(session=session, user_text="Fix a.py")]
    finally:
        await store.close()
    said = [m["content"] for m in adapter.requests[len(steps)].messages if m["role"] == "tool"] if steps else []
    return tools, said, events, adapter


async def test_a_call_sent_twice_in_one_step_runs_once(tmp_path: Path) -> None:
    tools, said, _, _ = await _run(
        tmp_path,
        _step(("read", {"path": "a.py"}), ("edit", {"path": "a.py", "old": "a", "new": "b"}),
              ("edit", {"path": "a.py", "old": "a", "new": "b"}), ("read", {"path": "a.py"})),
    )  # fmt: skip
    assert tools.ran == ["read:a.py", "edit:a.py"]
    assert said[0] == "read done" and said[1] == "edit done"
    assert all("You sent this call twice" in text for text in said[2:])


async def test_changes_keep_their_order_and_commands_that_only_look_run_beside_the_reads(tmp_path: Path) -> None:
    tools, said, _, _ = await _run(
        tmp_path,
        _step(("read", {"path": "a.py"}), ("run", {"command": "ls"}), ("edit", {"path": "b.py", "new": "x"}),
              ("edit", {"path": "a.py", "old": "a", "new": "b"}), ("run", {"command": "ls"}),
              ("search", {"pattern": "b"})),
    )  # fmt: skip
    assert tools.most == 3  # `ls` before any change ran at the same time as the reads
    changes = [r for r in tools.ran if not r.startswith(("read", "search"))]
    # The same `ls` after the changes is no twin: it sees what they did
    assert changes == ["run:ls", "edit:b.py", "edit:a.py", "run:ls"]
    assert len(said) == 6 and not any("twice" in text for text in said)


async def test_a_command_that_is_not_given_never_runs(tmp_path: Path) -> None:
    tools, said, events, _ = await _run(tmp_path, _step(("run", {"cmd": "rm -rf build"}), ("edit", {"path": "a.py", "new": "x"})))
    assert tools.ran == []  # and the edit after it is skipped, because it would build on nothing
    assert said[0].startswith("ERROR: Missing required `command` argument. `run` takes no `cmd`.")
    assert "never guesses" in said[0]
    assert "Skipped remaining mutating call" in said[1]
    assert [e.data["tool"] for e in events if e.type == "mistake_reflection"] == ["run", "edit"]


async def test_fixed_names_and_notes_reach_the_model(tmp_path: Path) -> None:
    tools, said, events, _ = await _run(tmp_path, _step(("read_file", {"path": "a.py", "lines": "all"})))
    assert tools.ran == ["read:a.py"]
    assert said == ["[There is no tool `read_file`, so this ran as `read`. `read` takes no `lines`. It was left out.]\nread done"]
    shown = next(e.data for e in events if e.type == "tool_call")
    assert shown["name"] == "read" and shown["arguments"] == {"path": "a.py"}


class _Grammar(ScriptedProviderAdapter):
    keeps_calls_to_schema = True
    constrained_fields = {"parallel_tool_calls": True}


async def test_constrained_calls_are_off_by_default_and_the_request_stays_the_same(tmp_path: Path) -> None:
    _, _, _, adapter = await _run(tmp_path, adapter_class=_Grammar)
    request = adapter.requests[0]
    payload = build_openai_payload(request)
    assert "parallel_tool_calls" not in payload
    assert "additionalProperties" not in json.dumps(payload["tools"])
    assert constrained(request.tools) != request.tools


async def test_constrained_calls_where_the_engine_makes_a_grammar(tmp_path: Path) -> None:
    _, _, _, adapter = await _run(tmp_path, adapter_class=_Grammar, constrained_tool_calls="auto")
    payload = build_openai_payload(adapter.requests[0])
    assert payload["parallel_tool_calls"] is True
    assert all(t["function"]["parameters"]["additionalProperties"] is False for t in payload["tools"])
    # An engine that is not known to do it is asked as before
    _, _, _, plain = await _run(tmp_path / "other", constrained_tool_calls="auto")
    assert "additionalProperties" not in json.dumps(build_openai_payload(plain.requests[0]))
