"""Every call is looked at before it runs: harmless slips are fixed, nothing that changes something is guessed,
a call sent twice runs once, commands that only look run beside the reads, and changes keep their order."""

import asyncio
import json
from pathlib import Path

import pytest

from harnass.config import TerminalMode
from harnass.engine.tool_check import UNREADABLE, check_call, fit, fixed_name, only_looks, told_tools
from harnass.engine.tool_schemas import build_tool_schemas, constrained
from harnass.engine.turn import tools as turn_tools
from harnass.models import SessionInfo, ToolCall, ToolExecutionResult
from harnass.providers._streaming import build_openai_payload
from harnass.providers.base import ProviderStreamChunk
from tests.fakes.project import Project
from tests.test_loop_safety import ScriptedProviderAdapter, _setup_loop

_TOLD = told_tools(build_tool_schemas(has_map=True, servers_enabled=True, web_enabled=True, browser_enabled=True))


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
    # Taken for a yes, it would change every place in the file
    assert _check("edit", path="a.py", old="a", new="b", all="maybe").error.startswith("`all` must be true or false")


@pytest.mark.parametrize(
    ("name", "arguments", "runs_with"),
    [
        # Nothing was given, only written down
        ("run", {"command": "ls", "timeout": ""}, {"command": "ls", "timeout": None}),
        ("edit", {"path": "a", "old": "a", "new": "b", "all": ""}, {"path": "a", "old": "a", "new": "b", "all": None}),
        ("edit", {"path": "a", "new": "b", "edits": "null"}, {"path": "a", "new": "b", "edits": None}),
        ("browser", {"action": "click", "target": "[3]", "x": "", "y": ""}, {"action": "click", "target": "[3]", "x": None, "y": None}),
        ("browser", {"action": "screenshot", "full": ""}, {"action": "screenshot", "full": None}),
        # The tools round numbers, or say themselves what is wrong
        ("run", {"command": "ls", "timeout": 30.5}, None),
        ("run", {"command": "ls", "timeout": "long"}, None),
        ("browser", {"action": "wait", "ms": 1500.5}, None),
        ("browser", {"action": "wait", "ms": "1.5e3"}, None),
        ("browser", {"action": "resize", "width": 1280.4}, None),
        ("edit", {"path": "a", "edits": {"old": "a", "new": "b"}}, None),
        ("edit", {"path": "a", "new": "null"}, None),  # a file can hold this word
        ("run", {"command": "ls", "cwd": ""}, None),
        # Wrapped twice, which is clear too
        ("read", {"arguments": {"path": "a"}}, {"path": "a"}),
        ("run", {"input": '{"command": "ls"}'}, {"command": "ls"}),
        ("edit", {"_raw": '"{\\"path\\": \\"a\\", \\"new\\": \\"b\\"}"'}, {"path": "a", "new": "b"}),
    ],
)
def test_what_the_tools_understand_themselves_is_never_refused(name: str, arguments: dict, runs_with: dict | None) -> None:
    checked = _check(name, **arguments)
    assert not checked.error and not checked.notes
    assert checked.call.arguments == (runs_with or arguments)


def test_a_wrapping_does_not_hide_that_something_is_missing() -> None:
    assert _check("run", input={"cmd": "rm -rf build"}).error.startswith("Missing required `command` argument.")
    assert _check("run", input="rm -rf build").error.startswith("Missing required `command` argument.")


_LOOKS = ("ls", "cat a.txt", "rg foo", "git status", "find . -name '*.py'", "sed -n 1,2p a.txt", "sort a.txt")
_DOES = (
    "rm a.txt", "ls > x", "ls; rm a.txt", "ls && rm a.txt", "echo $(rm a.txt)", "find . -delete", "sed -i s/a/b/ a.txt",
    "sort -o a.txt a.txt", "ls | tee x", "git checkout .", "npm run build", "touch x", "python -c 'print(1)'",
    "echo " + "$(" * 1500 + "ls" + ")" * 1500,  # too much for the policy to read
)  # fmt: skip


@pytest.mark.parametrize(
    ("command", "looks"), [*((c, True) for c in _LOOKS), *((c, False) for c in _DOES)], ids=lambda value: str(value)[:30]
)
def test_which_commands_only_look(tmp_path: Path, command: str, looks: bool) -> None:
    session = SessionInfo(id="s", workspace_root=str(tmp_path), title="", provider="lmstudio", active_model_id="m")
    assert only_looks(ToolCall(id="c", name="run", arguments={"command": command}), session) is looks
    # In another folder it is asked about like anything else
    assert not only_looks(ToolCall(id="c", name="run", arguments={"command": command, "cwd": "src"}), session)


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
    """Tools that note what ran, in which order, and how many ran at the same time. A command with `false` fails."""

    def __init__(self, loop) -> None:
        self.ran: list[str] = []
        self.most_commands = 0
        self.at_work: list[str] = []
        self.now = self.most = 0
        for name in ("read", "edit", "run", "search"):
            loop.register_tool(name, self._handler(name))

    def _handler(self, name: str):
        at_work = self.at_work

        async def handle(tc: ToolCall) -> ToolExecutionResult:
            self.now += 1
            self.most = max(self.most, self.now)
            what = f"{name}:{tc.argument('path', 'command', 'pattern')}"
            self.ran.append(what)
            at_work.append(name)
            self.most_commands = max(self.most_commands, at_work.count("run"))
            await asyncio.sleep(0.02)
            at_work.remove(name)
            self.now -= 1
            if "false" in what or "nope" in what:
                return ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=False, output="", error="It failed.")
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
    # The second read is no twin: it shows what the edit did
    assert tools.ran == ["read:a.py", "edit:a.py", "read:a.py"]
    assert [said[0], said[1], said[3]] == ["read done", "edit done", "read done"]
    assert said[2] == "[You sent this call twice in this step. It ran once, and its result is above.]"


async def test_a_command_with_an_effect_that_is_sent_twice_runs_twice(tmp_path: Path) -> None:
    calls = [("run", {"command": "echo a >> log"})] * 2 + [("run", {"command": "ls"})] * 2 + [("read", {"path": "a.py"})] * 2
    tools, said, _, _ = await _run(tmp_path, _step(*calls))
    assert tools.ran == ["run:echo a >> log", "run:echo a >> log", "run:ls", "read:a.py"]
    assert [("twice" in text) for text in said] == [False, False, False, True, False, True]


async def test_the_second_of_two_calls_does_not_say_that_it_worked_when_the_first_did_not(tmp_path: Path) -> None:
    same = ("edit", {"path": "a.py", "old": "a", "new": "b"})
    tools, said, events, _ = await _run(tmp_path, _step(("run", {"command": "false"}), same, same))
    assert tools.ran == ["run:false"]  # and the edits after it are skipped
    results = [e.data for e in events if e.type == "tool_result"]
    assert [r["ok"] for r in results] == [False, False, False]
    assert said[2] == (
        "ERROR: You sent this call twice in this step. "
        "The first one did not work: Skipped remaining mutating call after previous failure in batch."
    )
    assert len([e for e in events if e.type == "mistake_reflection"]) == 2  # not a third time for the same call


async def test_what_comes_after_a_change_sees_what_it_did(shop: Project) -> None:
    shop.write("a.py", "x = 1\n")
    shop.loop.adapter = ScriptedProviderAdapter([
        _step(("read", {"path": "a.py"}), ("edit", {"path": "a.py", "old": "x = 1", "new": "x = 3"}),
              ("read", {"path": "a.py"}), ("search", {"pattern": "x = 3"}),
              ("edit", {"path": "b.py", "new": "x = 4\n"}), ("read", {"path": "b.py"})),
        *[_DONE] * 4,
    ])  # fmt: skip
    events = [e async for e in shop.loop.run_turn(session=shop.session, user_text="Fix a.py")]
    came = [e.data["output"] for e in events if e.type == "tool_result"]
    assert came[0].endswith("x = 1") and came[2].endswith("x = 3") and "1: x = 3" in came[3] and came[5].endswith("x = 4")


async def test_reads_between_two_changes_still_run_at_the_same_time(tmp_path: Path) -> None:
    reads = [("read", {"path": f"{n}.py"}) for n in range(3)]
    tools, said, _, _ = await _run(
        tmp_path,
        _step(("edit", {"path": "a.py", "new": "x"}), *reads, ("run", {"command": "false"}), ("read", {"path": "z.py"}),
              ("edit", {"path": "b.py", "new": "x"})),
    )  # fmt: skip
    assert tools.ran == ["edit:a.py", "read:0.py", "read:1.py", "read:2.py", "run:false", "read:z.py"]
    assert tools.most == 3
    assert said[5] == "read done" and "Skipped remaining mutating call" in said[6]


async def test_a_command_that_looks_and_fails_stops_the_changes_after_it(tmp_path: Path) -> None:
    steps = _step(("run", {"command": "cat nope.txt"}), ("run", {"command": "ls"}), ("edit", {"path": "a.py", "new": "x"}))
    tools, said, _, _ = await _run(tmp_path, steps)
    assert tools.ran == ["run:cat nope.txt", "run:ls"]
    assert tools.most_commands == 1  # they share one terminal
    assert "Skipped remaining mutating call" in said[2]


async def test_a_call_that_the_check_cannot_read_runs_as_it_was_sent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: object) -> None:
        raise RecursionError("too deep")

    monkeypatch.setattr(turn_tools, "check_call", broken)
    tools, said, events, _ = await _run(tmp_path, _step(("read", {"path": "a.py"})))
    assert (tools.ran, said) == (["read:a.py"], ["read done"])
    assert events[-1].type == "done"


async def test_strange_arguments_do_not_end_the_answer(shop: Project) -> None:
    mixed = {"index": 0, "id": "m", "function": {"name": "edit", "arguments": "{'path': 'b.json', 'new': {1: 'a', 'b': 2}}"}}
    shop.write("a.py", "x = 1\n")
    shop.loop.adapter = ScriptedProviderAdapter([
        [ProviderStreamChunk(tool_call_deltas=[mixed, {**mixed, "index": 1, "id": "n"}])],
        _step(("read", {"path": "a.py", "start": "1" * 5_000}), ("run", {"command": "echo " + "$(" * 1500 + "ls" + ")" * 1500})),
        *[_DONE] * 4,
    ])  # fmt: skip
    events = [e async for e in shop.loop.run_turn(session=shop.session, user_text="Write b.json")]
    results = [e.data for e in events if e.type == "tool_result"]
    assert results[0]["ok"] and (shop.root / "b.json").is_file()
    assert results[2]["ok"] and results[2]["output"].endswith("x = 1")
    assert events[-1].type == "done"


async def test_a_note_about_a_slip_does_not_hide_that_nobody_tried_the_code_out(shop: Project) -> None:
    await shop.store.update_session_settings(shop.session.id, terminal_mode=TerminalMode.BYPASS)
    shop.session = await shop.store.get_session(shop.session.id)
    adapter = ScriptedProviderAdapter([
        _step(("run", {"command": "echo x=1 > b.py", "description": "Create b.py"})),
        _step(("run", {"command": "echo x=2 > b.py", "description": "Again"})),
        *[_DONE] * 4,
    ])  # fmt: skip
    shop.loop.adapter = adapter
    [e async for e in shop.loop.run_turn(session=shop.session, user_text="Write b.py")]
    assert any(str(m["content"]).startswith("[Verify changes]") for m in adapter.requests[-1].messages)
    said = [m["content"] for m in adapter.requests[-1].messages if m["role"] == "tool"]
    note = "[`run` takes no `description`. It was left out.]"
    assert said[0].endswith(f"\n{note}") and note not in said[1]  # once is enough


async def test_the_question_whether_a_command_looks_is_asked_only_where_it_decides_something(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[bool] = []

    def looks(tc: ToolCall, session: SessionInfo) -> bool:
        try:
            asyncio.get_running_loop()
            asked.append(False)
        except RuntimeError:
            asked.append(True)  # beside the event loop, so nothing else has to wait
        return only_looks(tc, session)

    monkeypatch.setattr(turn_tools, "only_looks", looks)
    await _run(tmp_path, _step(("run", {"command": "grep -rn foo ."})))
    assert asked == []
    await _run(tmp_path / "two", _step(("run", {"command": "grep -rn foo ."}), ("read", {"path": "a.py"})))
    assert asked and all(asked)


async def test_changes_keep_their_order_and_commands_that_only_look_run_beside_the_reads(tmp_path: Path) -> None:
    tools, said, _, _ = await _run(
        tmp_path,
        _step(("read", {"path": "a.py"}), ("run", {"command": "ls"}), ("edit", {"path": "b.py", "new": "x"}),
              ("edit", {"path": "a.py", "old": "a", "new": "b"}), ("run", {"command": "ls"}),
              ("search", {"pattern": "b"})),
    )  # fmt: skip
    assert tools.most == 2  # `ls` before any change ran at the same time as the read
    # The same `ls` after the changes is no twin: it sees what they did, and so does the search
    assert sorted(tools.ran[:2]) == ["read:a.py", "run:ls"]
    assert tools.ran[2:] == ["edit:b.py", "edit:a.py", "run:ls", "search:b"]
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
    assert said == ["read done\n[There is no tool `read_file`, so this ran as `read`. `read` takes no `lines`. It was left out.]"]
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
    # A tool of another program may take names of its own choice, so it stays as it is
    free = {"type": "function", "function": {"name": "db_put", "parameters": {"type": "object", "properties": {"id": {"type": "string"}}}}}
    assert constrained([free]) == [free]
    # An engine that is not known to do it is asked as before
    _, _, _, plain = await _run(tmp_path / "other", constrained_tool_calls="auto")
    assert "additionalProperties" not in json.dumps(build_openai_payload(plain.requests[0]))
