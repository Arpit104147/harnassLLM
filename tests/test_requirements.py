"""The requirements of a task: each with an id, a status and evidence, kept through restarts, compression and jobs."""

import json
from pathlib import Path

import httpx

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.archive import ChunkArchiver
from harnass.engine.checks import CheckResult
from harnass.engine.compress import REQUIREMENTS_HEAD, build_fast_summary, keep_requirements
from harnass.engine.rule_check import RuleBook
from harnass.models import ChatMessage
from harnass.server import create_app
from harnass.storage import SessionStore, WorkspaceLayout
from tests.fakes.jobs import PYTEST, JobServer, call, edit, events, only
from tests.test_long_jobs import _own_python

TASK = """A small game:
- The ball bounces off the walls.
- My best time is kept after I close the page.
- The score is shown at the top."""
GAME = "const ball = {x: 0};\nfunction bounce(ball) { ball.dx = -ball.dx; }\nlocalStorage.setItem('best', 3);\n"
TESTS = "def test_ball_bounces_off_walls():\n    pass\n\ndef test_best_time_is_kept():\n    pass\n"


def _book(root: Path) -> RuleBook:
    (root / "game.js").write_text(GAME)
    book = RuleBook.load(root / "rules.json")
    book.take(TASK)
    book.note_files(["game.js"])
    return book


def _status(book: RuleBook) -> dict[str, str]:
    return {item["id"]: item["status"] for item in book.checklist()}


def _run(ok: bool, *failing: str, error: str = "") -> CheckResult:
    return CheckResult(command="pytest", ran=True, ok=ok, failing=list(failing), first_error=error)


def test_every_requirement_has_an_id_and_the_users_exact_words(tmp_path: Path) -> None:
    items = _book(tmp_path).checklist()
    assert [(i["id"], i["text"], i["status"]) for i in items] == [
        ("R1", "The ball bounces off the walls.", "pending"),
        ("R2", "My best time is kept after I close the page.", "pending"),
        ("R3", "The score is shown at the top.", "pending"),
    ]
    assert items[0]["about"] == "A small game" and items[0]["method"] == "none" and items[0]["evidence"] == []


async def test_a_line_of_code_or_a_claim_never_verifies(tmp_path: Path) -> None:
    book = _book(tmp_path)

    async def ask(prompt: str) -> str:
        return "1 | DONE | game.js | function bounce(ball) { ball.dx = -ball.dx; }\n2 | MISSING | not kept\n3 | MISSING | none"

    _ = [n async for n in book.compare(tmp_path, ask, 4_000)]
    assert book.attach_evidence("R3", "none", "The model says that it is done.", True)
    assert book.attach_evidence("R2", "code", "game.js: localStorage.setItem('best', 3);", True)
    assert _status(book) == {"R1": "implemented", "R2": "implemented", "R3": "implemented"}
    first = book.checklist()[0]
    assert first["method"] == "code" and first["files"] == ["game.js"] and "bounce" in first["symbols"]
    assert first["evidence"] == [{"method": "code", "text": "game.js: function bounce(ball) { ball.dx = -ball.dx; }", "passed": True}]
    assert not book.attach_evidence("R9", "test", "passed", True)  # there is no such requirement


def test_a_test_the_app_ran_verifies_and_a_failing_one_fails(tmp_path: Path) -> None:
    book = _book(tmp_path)
    (tmp_path / "test_game.py").write_text(TESTS)
    book.note_files(["test_game.py"])
    changed = book.attach_test_run(tmp_path, _run(False, "test_game.py::test_best_time_is_kept", error="assert 0 == 3"))
    # the other test passed, the failing one is linked by its words, and the score has no test at all
    assert changed == ["R1", "R2"]
    assert _status(book) == {"R1": "verified", "R2": "failed", "R3": "pending"}
    second = book.checklist()[1]
    assert second["method"] == "test" and "test_game.py" in second["files"]
    assert second["evidence"][-1] == {"method": "test", "text": "Test test_best_time_is_kept failed: assert 0 == 3", "passed": False}

    book.attach_test_run(tmp_path, _run(True))
    assert _status(book) == {"R1": "verified", "R2": "verified", "R3": "pending"}
    book.attach_test_run(tmp_path, _run(False, "test_game.py::test_ball_bounces_off_walls"))
    assert _status(book)["R1"] == "failed"  # a later failure counts more than an earlier pass


def test_a_run_that_names_no_failure_and_tests_that_did_not_run_verify_nothing(tmp_path: Path) -> None:
    book = _book(tmp_path)
    (tmp_path / "test_game.py").write_text(TESTS)
    book.note_files(["test_game.py"])
    assert book.attach_test_run(tmp_path, _run(False)) == []  # which ones passed is not known
    assert book.attach_test_run(tmp_path, CheckResult(command="pytest", ran=False, ok=False)) == []
    assert set(_status(book).values()) == {"pending"}


def test_a_test_can_name_the_id_and_a_measurement_or_page_can_verify(tmp_path: Path) -> None:
    book = _book(tmp_path)
    (tmp_path / "game.test.js").write_text("it('R3 is on screen', () => {});\ntest('nothing to do with it', () => {});\n")
    book.attach_test_run(tmp_path, _run(True), ["game.test.js"])
    assert _status(book) == {"R1": "pending", "R2": "pending", "R3": "verified"}
    book.attach_evidence("R1", "browser", "The ball came back from the left wall.", True)
    book.attach_evidence("R2", "measurement", "best stayed 3 after a reload", False)
    assert _status(book) == {"R1": "verified", "R2": "failed", "R3": "verified"}


def test_blocked_and_waiting_for_a_failed_one(tmp_path: Path) -> None:
    book = _book(tmp_path)
    book.block("R1", "The physics library is not installed.")
    book.find("R3").depends = ["R1"]
    assert _status(book) == {"R1": "blocked", "R2": "pending", "R3": "blocked"}
    assert book.checklist()[0]["concerns"] == ["The physics library is not installed."]
    book.block("R1", "")
    assert _status(book)["R3"] == "pending"


async def test_evidence_about_code_that_is_gone_counts_no_more(tmp_path: Path) -> None:
    book = _book(tmp_path)

    async def ask(prompt: str) -> str:
        return "1 | DONE | game.js | function bounce(ball) { ball.dx = -ball.dx; }\n2 | MISSING | x\n3 | MISSING | x"

    _ = [n async for n in book.compare(tmp_path, ask, 4_000)]
    book.attach_evidence("R1", "browser", "It bounced.", True)
    (tmp_path / "game.js").write_text("const ball = {x: 0};\n")
    book.due(tmp_path)
    assert _status(book)["R1"] == "pending"


def test_the_checklist_is_kept_on_disk(tmp_path: Path) -> None:
    book = _book(tmp_path)
    book.attach_evidence("R2", "test", "Test test_best_time_is_kept passed", True)
    book.find("R3").depends = ["R2"]
    book.save()
    again = RuleBook.load(tmp_path / "rules.json")
    assert again.checklist() == book.checklist()
    assert again.find("R2").evidence[0].method == "test"
    again.take("Also:\n- The paddle moves with the arrow keys.\n- It stops at the edge.\n- It is blue.")
    assert [r.id for r in again.rules] == ["R1", "R2", "R3", "R4", "R5", "R6"]  # the first task is still open


def test_a_list_saved_by_an_older_version_still_loads(tmp_path: Path) -> None:
    book = _book(tmp_path)
    old = json.loads((tmp_path / "rules.json").read_text())
    for rule in old["rules"]:
        for name in ("id", "files", "symbols", "evidence", "depends", "concerns", "blocked"):
            del rule[name]
    old["rules"][0]["from_a_later_version"] = 1
    (tmp_path / "rules.json").write_text(json.dumps(old))
    again = RuleBook.load(tmp_path / "rules.json")
    assert [(r.id, r.text) for r in again.rules] == [(r.id, r.text) for r in book.rules]
    assert set(_status(again).values()) == {"pending"}


def test_compression_keeps_the_requirements_word_for_word(tmp_path: Path) -> None:
    book = _book(tmp_path)
    book.attach_test_run(tmp_path, _run(True), [])  # links nothing: there is no test file
    book.attach_evidence("R1", "browser", "It bounced.", True)
    card = book.card()
    assert card == (
        f"{REQUIREMENTS_HEAD}\n- R2 [pending] My best time is kept after I close the page.\n"
        "- R3 [pending] The score is shown at the top.\n- Verified: R1"
    )
    first = keep_requirements("Goal:\n- A game", card)
    # A second compression reads the first summary: the requirements are there once, and up to date
    book.attach_evidence("R2", "test", "Test test_best_time_is_kept passed", True)
    second = keep_requirements(build_fast_summary([], previous_summary=first), book.card())
    assert second.count(REQUIREMENTS_HEAD) == 1 and second.endswith("- R3 [pending] The score is shown at the top.\n- Verified: R1, R2")
    assert "Goal:\n- A game" in second
    assert keep_requirements("Goal:\n- A game", "") == "Goal:\n- A game"


async def test_a_compressed_chat_keeps_its_checklist(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".global", rollover_keep_recent_turns=1)
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    try:
        session = await store.create_session(workspace_root=ws, provider=ProviderType.LM_STUDIO, active_model_id="m")
        book = RuleBook.load(RuleBook.path_of(layout, session.id))
        book.take(TASK)
        for turn, text in enumerate((TASK, "Make it faster.", "Now the colours."), 1):
            await store.append_message(session.id, ChatMessage(role="user", content=text), turn)
            await store.append_message(session.id, ChatMessage(role="assistant", content="Done that."), turn)
        out = await ChunkArchiver(config=cfg, store=store).fast_compress(session=session, layout=layout, all_turns=True)
        assert out.triggered
        kept = (await store.get_session(session.id)).compressed_summary
        assert f"{REQUIREMENTS_HEAD}\n- R1 [pending] The ball bounces off the walls." in kept
        assert "- R2 [pending] My best time is kept after I close the page." in kept
    finally:
        await store.close()


async def test_the_route_shows_the_checklist_and_an_old_chat_has_none(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    app = create_app(HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".global", auto_index_graph=False))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
            body = {"workspace_root": str(ws), "active_model_id": "m"}
            sid = (await http.post("/sessions", json=body)).json()["id"]
            assert (await http.get(f"/sessions/{sid}/requirements")).json() == {"items": []}
            layout = WorkspaceLayout(ws, tmp_path / ".global")
            book = RuleBook.load(RuleBook.path_of(layout, sid))
            book.take(TASK)
            book.attach_evidence("R1", "browser", "It bounced.", True)
            items = (await http.get(f"/sessions/{sid}/requirements")).json()["items"]
            assert [(i["id"], i["status"]) for i in items] == [("R1", "verified"), ("R2", "pending"), ("R3", "pending")]
            assert items[0]["evidence"] == [{"method": "browser", "text": "It bounced.", "passed": True}]
            assert (await http.get("/sessions/nope/requirements")).status_code == 404


async def test_each_task_of_a_long_job_gets_its_requirements(tmp_path: Path) -> None:
    filler = "\n".join(f"- Part {n} of the old page stays exactly as it is now, with all its words." for n in range(1, 31))
    goal = f"Rebuild the page:\n{filler}\n- The best time is saved in localStorage under the key best."
    async with JobServer(tmp_path) as server:
        server.write("calc.py", "x = 1\n")
        server.write("test_calc.py", "def test_x():\n    assert True\n")
        await server.plan(goal, ("Keep the old page", "Nothing changes."), ("Save the best time", "In game.js."), check=PYTEST)
        server.write("test_best.py", "def test_best_time_is_saved():\n    assert True\n")
        await server.run(edit("a.txt", "1"), "Kept it.", edit("game.js", "localStorage.best = 1;\n"), "Saved it.")
        second = next(m for m in reversed(server.model.requests) if len(m.messages) == 2).messages[1]["content"]
        assert second.startswith("Task 2 of 2: Save the best time")
        assert "- R31: The best time is saved in localStorage under the key best." in second  # cut from the goal above
        items = (await server.http.get(f"/sessions/{server.id}/requirements")).json()["items"]
        best = next(i for i in items if i["id"] == "R31")
        assert best["status"] == "implemented"  # the model said that it is done, and no test of its own ran
        assert best["evidence"][-1]["text"] == "Task 2 is done, says the model: Saved it."


async def test_the_tests_after_an_answer_verify_what_they_are_about(tmp_path: Path) -> None:
    async with JobServer(tmp_path, test_after_answer=True, code_craft_review=False) as server:
        server.write("calc.py", "def add(a, b):\n    return a + b\n")
        server.write("test_calc.py", "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n")
        _own_python(server)
        mul = "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n"
        test = "from calc import mul\n\ndef test_mul_multiplies_two_numbers():\n    assert mul(2, 3) == 6\n"
        server.model.script += [
            call("read", path="calc.py"), edit("calc.py", mul), edit("test_mul.py", test), "Done.",
            "",  # the question which line does each rule: this model does not understand it
        ]  # fmt: skip
        message = "In calc.py:\n- mul multiplies two numbers.\n- sub subtracts one number from another.\n- Both have a docstring."
        stream = events(await server.http.post(f"/sessions/{server.id}/chat", json={"message": message}))
        assert [c["good"] for c in only("test_check", stream)] == [True]
        items = (await server.http.get(f"/sessions/{server.id}/requirements")).json()["items"]
        assert [(i["id"], i["status"]) for i in items] == [("R1", "verified"), ("R2", "pending"), ("R3", "pending")]
        assert items[0]["evidence"] == [{"method": "test", "text": "Test test_mul_multiplies_two_numbers passed", "passed": True}]
