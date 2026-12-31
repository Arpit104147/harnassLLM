"""Mutation testing at the end of an answer, and with the button in Changes for everything the chat has changed."""

import asyncio
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from harnass.engine import answer_tests, mutation, small_mistakes, verification
from harnass.engine.checks import CheckResult
from harnass.permissions.broker import ApprovalScope
from harnass.server import routes_small_mistakes
from harnass.server.live_turns import LiveTurns
from harnass.storage import WorkspaceLayout
from harnass.tools.snapshots import SnapshotManager
from tests.fakes.jobs import QUICK, SILENT, JobServer, call, edit, events, only

ADULT = "def is_adult(age):\n    return age >= 18\n"
WEAK = "from people import is_adult\n\ndef test_adult():\n    assert is_adult(30)\n"
STRONG = WEAK + "    assert is_adult(18) is True and is_adult(17) is False\n"


@pytest.fixture
async def people(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[JobServer]:
    """A chat that has changed `people.py`, whose test is weak. The tests run with a quick program."""
    monkeypatch.setattr(routes_small_mistakes, "find_test_command", lambda root: QUICK)
    monkeypatch.setattr(mutation, "tempfile", _Folder(tmp_path / "copies"))
    async with JobServer(tmp_path, test_after_answer=False, verify_after_edit=False, mutation_max_mutants=4) as server:
        server.write("people.py", "def is_adult(age):\n    return age > 0\n")
        server.write("test_people.py", WEAK)
        server.model.script += [call("read", path="people.py"), edit("people.py", ADULT), "Done."]
        await _say(server, "Adults are 18 or older.")
        yield server


class _Folder:
    """`tempfile`, with a folder of the test's own, so that it can see whether a copy stays."""

    def __init__(self, folder: Path) -> None:
        folder.mkdir()
        self.folder = folder

    def mkdtemp(self, prefix: str) -> str:
        return tempfile.mkdtemp(prefix=prefix, dir=self.folder)

    def gettempdir(self) -> str:
        return str(self.folder)


async def _say(server: JobServer, message: str) -> list[tuple[str, dict]]:
    return events(await server.http.post(f"/sessions/{server.id}/chat", json={"message": message}))


async def _try(server: JobServer, answer: ApprovalScope | None = ApprovalScope.ONCE) -> list[tuple[str, dict]]:
    """Press the button, and answer the question whether the tests may run."""
    running = asyncio.create_task(server.http.post(f"/sessions/{server.id}/small-mistakes"))
    if answer is not None:
        asked = await _question(server, running)
        assert asked["target"] == QUICK
        await server.http.post(f"/sessions/{server.id}/permissions/{asked['request_id']}", json={"scope": answer.value})
    return events(await running)


async def _question(server: JobServer, running: asyncio.Task) -> dict:
    for _ in range(400):
        if asked := (await server.http.get(f"/sessions/{server.id}/permissions")).json():
            return asked[0]
        assert not running.done(), running.result().text
        await asyncio.sleep(0.02)
    raise AssertionError("Nobody asked whether the tests may run")


async def _last(server: JobServer) -> dict:
    return (await server.http.get(f"/sessions/{server.id}/small-mistakes")).json()


# --------------------------------------------------------------------------- at the end of an answer


async def test_by_itself_it_runs_last_and_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HARNASS_NO_FINISH_CHECKS", raising=False)
    # Deep would also ask the model for reviews, which would need a longer script
    monkeypatch.setattr(verification, "mutation_wanted", lambda config: config.mutation_testing != "off")
    monkeypatch.setattr(answer_tests.AnswerTests, "_usable_command", _pytest)
    monkeypatch.setattr(answer_tests, "run_check", _all_pass)
    settings = {"test_after_answer": True, "mutation_testing": "deep", "code_craft_review": True}
    tried: list[str] = []

    async def run(root: Path, changed: dict, *_: object, **__: object) -> AsyncIterator[mutation.Report]:
        tried.append((root / "people.py").read_text("utf-8"))
        yield mutation.Report(True, killed=3)

    monkeypatch.setattr(mutation, "run", run)
    async with JobServer(tmp_path, **settings) as server:
        server.write("people.py", "def is_adult(age):\n    return age > 0\n")
        server.write("test_people.py", WEAK)
        better = ADULT.replace("age >= 18", "18 <= age")
        server.model.script += [
            call("read", path="people.py"), edit("people.py", ADULT), edit("more.py", "x = 1\n"), "Done.",
            # The app asks for a look over a change of two files, and that changes the code once more
            call("read", path="people.py"), edit("people.py", better), "Now it reads better.",
        ]  # fmt: skip
        stream = await _say(server, "Adults are 18 or older.")
        checks = only("test_check", stream)
        assert [c["for_user"] for c in checks] == ["All tests pass.", "All tests pass.", "Mutation testing: the tests caught 3 of 3 small mistakes"]
        assert tried == [better]  # not the code of before the review
        assert stream[-1][0] == "done" and [kind for kind, _ in stream].index("done") == len(stream) - 1
        assert (await _last(server))["said"] == checks[-1]["for_user"]  # it is still there after a reload


async def _pytest(_: object) -> str:
    return "pytest"


async def _all_pass(terminal: object, session: object, command: str, **_: object) -> CheckResult:
    return CheckResult(command=command, ran=True, ok=True, passed=1)


# --------------------------------------------------------------------------- with the button


async def test_the_button_tries_the_changed_code_whatever_the_settings_say(people: JobServer) -> None:
    assert people.config.mutation_testing == "off" and await _last(people) is None
    files = people.files()
    stream = await _try(people)
    assert stream[0] == ("status", {"stage": "small_mistakes", "label": "Mutation testing: looking for the tests"})
    labels = [s["label"] for s in only("status", stream)]
    assert "Mutation testing: 0 of 4" in labels and labels[-1] == "Mutation testing: 4 of 4"
    (found,) = only("test_check", stream)
    assert found["for_user"].startswith("Mutation testing: the tests caught 2 of 4 small mistakes, 2 went unnoticed by the 1 test")
    assert found["detail"].splitlines()[0].startswith("- Not caught: people.py line 2: ")
    assert stream[-1] == ("done", {})
    assert people.files() == files and not list((people.root.parent / "copies").iterdir())

    last = await _last(people)
    assert last["ran"] and last["said"] == found["for_user"] and not last["outdated"]
    assert {(m["file"], m["line"], m["old"], m["new"]) for m in last["unnoticed"]} == {("people.py", 2, ">=", ">"), ("people.py", 2, "18", "19")}
    assert "files" not in last
    people.write("people.py", ADULT + "\n")
    assert (await _last(people))["outdated"]

    people.model.script += [call("read", path="test_people.py"), edit("test_people.py", STRONG), "Done."]
    await _say(people, "Test the limit, too.")
    assert "the tests caught 4 of 4 small mistakes" in only("test_check", await _try(people))[0]["for_user"]
    assert (await _last(people))["unnoticed"] == []


async def test_no_to_the_question_means_that_nothing_runs(people: JobServer) -> None:
    stream = await _try(people, ApprovalScope.DENY)
    (found,) = only("test_check", stream)
    assert found["for_user"].startswith("Mutation testing did not run: the tests may not run (") and "Denied by user." in found["for_user"]
    last = await _last(people)
    assert not last["ran"] and last["said"] == found["for_user"]


async def test_the_command_of_a_job_was_confirmed_with_it(people: JobServer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routes_small_mistakes, "find_test_command", lambda root: "")
    assert "no test command was found" in only("test_check", await _try(people, None))[0]["for_user"]
    await people.plan("Write a note", ("Write a.txt", ""), check=QUICK)
    await people.run(edit("a.txt", "a"), "Wrote it.")
    stream = await _try(people, None)
    assert not only("permission_request", stream) and "caught 2 of 4" in only("test_check", stream)[0]["for_user"]


async def test_stop_keeps_what_was_found_so_far(people: JobServer, monkeypatch: pytest.MonkeyPatch) -> None:
    real, tried = mutation._Trial.with_text, 0

    async def stop_after_two(trial: mutation._Trial, name: str, text: str) -> object:
        nonlocal tried
        result, tried = await real(trial, name, text), tried + 1
        if tried == 3:  # the first one only shows whether the file is loaded
            await people.pause()
        return result

    monkeypatch.setattr(mutation._Trial, "with_text", stop_after_two)
    stream = await _try(people)
    assert stream[-1] == ("aborted", {"reason": "cancelled_by_user"}) and tried == 3
    assert only("test_check", stream)[0]["for_user"].endswith("2 not tried: it was stopped")
    assert (await _last(people))["said"].endswith("2 not tried: it was stopped")
    assert not list((people.root.parent / "copies").iterdir())


async def test_it_waits_for_nobody_and_nobody_waits_for_it(people: JobServer) -> None:
    path = f"/sessions/{people.id}/small-mistakes"
    people.model.script.append(SILENT)
    answering = asyncio.create_task(people.http.post(f"/sessions/{people.id}/chat", json={"message": "Think"}))
    await asyncio.wait_for(people.model.waiting.wait(), 20)
    busy = await people.http.post(path)
    assert busy.status_code == 409 and "still answering" in busy.json()["detail"]
    other = await people.new_session()
    away = await people.http.post(f"/sessions/{other}/small-mistakes")  # in the same folder
    assert away.status_code == 409 and away.json()["detail"].startswith("Another chat is at work in this folder.")
    await people.pause()
    await answering

    running = asyncio.create_task(people.http.post(path))
    asked = await _question(people, running)
    for refused in (
        await people.http.post(path),
        await people.http.post(f"/sessions/{people.id}/chat", json={"message": "Go on"}),
        await people.http.post(f"/sessions/{people.id}/job", json={"goal": "More"}),
        await people.http.post(f"/sessions/{people.id}/archive"),
    ):
        assert refused.status_code == 409 and refused.json()["detail"].startswith("Small mistakes are being tried"), refused.request.url
    assert asked["target"] == QUICK
    assert (await people.http.post(f"/sessions/{people.id}/abort")).json()["aborted"]
    assert events(await running)[-1][0] == "aborted"
    assert await _last(people) is None  # stopped before anything was tried

    chat = await people.new_session(chat_only=True)
    assert (await people.http.post(f"/sessions/{chat}/small-mistakes")).status_code == 409


async def test_agents_come_first(people: JobServer, monkeypatch: pytest.MonkeyPatch) -> None:
    turns = LiveTurns(10)
    router = routes_small_mistakes.build_small_mistakes_router(people.config, people.app.state.store, people.app.state.bundle, turns)
    monkeypatch.setattr(people.app.router, "routes", [*router.routes, *people.app.router.routes])
    async with turns.hold(people.id, "Agents are at work in this chat. Cancel them or wait."):  # as a run of agents does
        busy = await people.http.post(f"/sessions/{people.id}/small-mistakes")
        assert busy.status_code == 409 and busy.json()["detail"].startswith("Agents are at work in this chat.")


async def test_a_job_that_runs_comes_first(people: JobServer) -> None:
    await people.plan("Write a note", ("Write a.txt", ""))
    job = await people.run_until_silent(SILENT)
    busy = await people.http.post(f"/sessions/{people.id}/small-mistakes")
    assert busy.status_code == 409 and busy.json()["detail"] == "The job is running. Pause it first."
    await people.pause()
    await job


# --------------------------------------------------------------------------- which files, and what is kept


def test_what_a_chat_has_changed(tmp_path: Path) -> None:
    root = tmp_path / "shop"
    root.mkdir()
    layout = WorkspaceLayout(root, tmp_path / ".global")
    snapshots = SnapshotManager(layout)
    texts = {"a.py": "x = 1\n\n\ndef f():\n    return 1\n", "same.py": "y = 1\n", "test_a.py": "", "style.css": "p {}\n"}
    for name, text in texts.items():
        (root / name).write_bytes(text.encode())
    assert small_mistakes.changed_in_chat(layout, "s") == {}

    step = 0
    for name, new in (
        ("a.py", texts["a.py"].replace("return 1", "return 2")), ("a.py", texts["a.py"].replace("return 1", "return 3")),
        ("same.py", "y = 2\n"), ("same.py", "y = 1\n"), ("test_a.py", "z = 1\n"), ("style.css", "p { margin: 0 }\n"), ("new.ts", "let a = 1\n"),
    ):  # fmt: skip
        step += 1
        snapshots.save_before_write("s", step, root / name)
        (root / name).write_bytes(new.encode())
    # Compared with how the file was before the chat, not before the last edit. The newest first
    changed = small_mistakes.changed_in_chat(layout, "s")
    assert changed == {"new.ts": None, "a.py": {5}} and list(changed) == ["new.ts", "a.py"]
    (root / "new.ts").unlink()
    assert list(small_mistakes.changed_in_chat(layout, "s")) == ["a.py"]


def test_a_result_that_cannot_be_kept_or_read_is_none(tmp_path: Path) -> None:
    layout = WorkspaceLayout(tmp_path, tmp_path / ".global")
    small_mistakes.keep(layout, "gone", mutation.Report(True, killed=1))  # the chat was deleted meanwhile
    assert not layout.sessions_dir.exists() and small_mistakes.last(layout, "gone") is None
    layout.session_paths("s")
    small_mistakes.keep(layout, "s", mutation.Report(True, killed=1))
    found = small_mistakes.last(layout, "s")
    assert found and found.ran and not found.outdated
    # A new test may notice more, so an edit of the chat to any file makes the result old
    SnapshotManager(layout).save_before_write("s", 1, tmp_path / "test_new.py")
    (tmp_path / "test_new.py").write_text("x = 1\n")
    assert small_mistakes.last(layout, "s").outdated  # type: ignore[union-attr]
    small_mistakes.path_of(layout, "s").write_text("{")
    assert small_mistakes.last(layout, "s") is None
