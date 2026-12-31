"""Levels of checks: what each one turns on, which one the app recommends, and the limits of repairs."""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from harnass.config import HarnessConfig
from harnass.engine import job_runner, verification
from harnass.engine.attempts import SameFixes, failure_of
from harnass.engine.job import MAX_TRIES
from harnass.providers.base import ProviderError
from harnass.engine.verification import Level, RepairLimits, applied, decide, limits, recommend_level, weakened_tests
from tests.fakes.jobs import PYTEST, QUICK, JobServer, ScriptedModel, call, edit, events, only

CALC = "def add(a, b):\n    return a + b\n"
TESTS = "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n"
MUL = CALC + "\ndef mul(a, b):\n    return a * b\n"
MUL_WRONG = CALC + "\ndef mul(a, b):\n    return a + b\n"
TEST_MUL = "from calc import mul\n\ndef test_mul():\n    assert mul(2, 3) == 6\n"
ONE = ("Add mul", "In calc.py, with a test in test_mul.py.")

RISKY = "Add a login page that checks passwords"


def _config(tmp_path: Path, **settings: object) -> HarnessConfig:
    return HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".global", **settings)


# --------------------------------------------------------------------------- what a level turns on


def test_balanced_is_the_standard_and_keeps_every_setting(tmp_path: Path) -> None:
    config = _config(tmp_path)
    assert config.verification_level == "balanced"
    assert applied(config, Level.BALANCED) is config
    assert limits(config, Level.BALANCED) == RepairLimits(tries=MAX_TRIES)
    # Somebody who turned checks off keeps them off
    own = _config(tmp_path, second_look=False, page_check=False, rule_check=False, test_after_answer=True)
    assert applied(own, Level.BALANCED) is own
    assert decide(None, RISKY, online=True) == decide("balanced", RISKY) == verification.Decision(Level.BALANCED)
    assert verification.level_of("strange") is Level.BALANCED
    assert verification.asks(Level.BALANCED) == ""


def test_each_level_sets_the_checks_the_app_has(tmp_path: Path) -> None:
    config = _config(tmp_path, page_check=False)
    fast = applied(config, Level.FAST)
    assert (fast.second_look, fast.rule_check, fast.page_check, fast.code_craft_review) == (False, False, False, False)
    assert fast.test_after_answer is config.test_after_answer
    deep = applied(config, Level.DEEP)
    assert (deep.second_look, deep.rule_check, deep.test_after_answer, deep.code_craft_review) == (True, True, True, True)
    assert deep.page_check is False  # the browser only where the user allows it
    assert config.rule_check and not config.test_after_answer and not config.code_craft_review  # nothing was changed
    tries = [limits(config, level).tries for level in Level]
    assert tries == [2, MAX_TRIES, MAX_TRIES, 5]
    rounds = [verification.KNOBS[level].review_rounds for level in Level]
    assert rounds == sorted(rounds) and rounds[0] == 0 and rounds[-1] > 1
    assert "edge cases" in verification.asks(Level.DEEP)
    assert "generated inputs" in verification.asks(Level.EXTREME)


def test_a_level_is_never_saved(tmp_path: Path) -> None:
    config = _config(tmp_path)
    config.save_user_settings()
    applied(config, Level.DEEP).save_user_settings()
    assert HarnessConfig.load_with_user_settings(global_config_dir=tmp_path / ".global").test_after_answer is False


def test_the_users_limits_come_before_those_of_the_level(tmp_path: Path) -> None:
    config = _config(tmp_path, repair_max_tries=4, repair_max_minutes=3, repair_max_tokens=900, repair_max_cost=0.2)
    assert limits(config, Level.FAST) == RepairLimits(tries=4, minutes=3, tokens=900, cost=0.2)
    assert limits(_config(tmp_path), Level.FAST).minutes == 10
    some = RepairLimits(tries=3, minutes=2, tokens=1_000, cost=0.5)
    assert some.reached(seconds=60, tokens=10, cost=0.1) == ""
    assert some.reached(seconds=120, tokens=10, cost=0) == "The repairs reached their limit of 2 minutes."
    assert some.reached(seconds=0, tokens=1_000, cost=0) == "The repairs reached their limit of 1,000 tokens."
    assert some.reached(seconds=0, tokens=0, cost=0.6) == "The repairs reached their limit of 0.5 in cost."
    assert RepairLimits(tries=3).reached(seconds=10**6, tokens=10**9, cost=10**3) == ""


# --------------------------------------------------------------------------- which level fits


@pytest.mark.parametrize(
    ("task", "level"),
    [
        ("What does this function return?", Level.FAST),
        ("why does the app start so slowly", Level.FAST),
        ("Fix the typo in the README", Level.FAST),
        ("Rename the variable x to count", Level.FAST),
        ("Add a dark mode switch to the settings page", Level.BALANCED),
        ("How do I add a button and make it save the form?", Level.BALANCED),
        (RISKY, Level.DEEP),
        ("Write a migration that renames the users table", Level.DEEP),
        ("Delete old records from the database every night", Level.DEEP),
        ("Make a snake game in the browser", Level.DEEP),
        ("Build it:\n- a list\n- a filter\n- a sort\n- paging\n- an export to CSV", Level.DEEP),
    ],
)
def test_the_recommended_level(task: str, level: Level) -> None:
    found = recommend_level(task)
    assert found.level is level and found.why


def test_extreme_is_never_recommended_and_little_room_keeps_it_balanced() -> None:
    texts = [RISKY, "A game with physics, multiplayer, passwords and a migration\n" + "- must work\n" * 30, "x" * 9_000]
    assert all(recommend_level(text).level is not Level.EXTREME for text in texts)
    small = recommend_level(RISKY, context_length=8_192)
    assert small.level is Level.BALANCED and "little room" in small.why
    assert recommend_level(RISKY, online=True, budget=0.1).level is Level.BALANCED
    assert recommend_level(RISKY, online=True, budget=20).level is Level.DEEP


def test_auto_never_raises_the_cost_of_an_online_model() -> None:
    online = decide("auto", RISKY, online=True)
    assert (online.level, online.suggested) == (Level.BALANCED, Level.DEEP)
    assert "Deep checks could help here, because it touches login" in online.note
    assert "Pick Deep under Checks" in online.note
    assert decide("auto", RISKY, online=False) == verification.Decision(Level.DEEP, why="it touches login")
    # Lower costs nothing, so that is used
    assert decide("auto", "What is this?", online=True).level is Level.FAST
    # What the user chose counts, and nothing is suggested
    for chosen in ("fast", "balanced", "deep", "extreme"):
        assert decide(chosen, RISKY, online=True) == verification.Decision(Level(chosen))


# --------------------------------------------------------------------------- repairs that repeat or weaken tests


def test_the_same_repair_twice_in_a_row() -> None:
    same = SameFixes()
    assert not same.again("a", "test_x|boom")
    assert same.again("a", "test_y|other")  # the same files
    assert not same.again("b", "test_z|new")
    assert same.again("c", "test_z|new")  # the same failing test with the same error
    assert not same.again("", "")
    assert not same.again("", "")  # nothing known is never the same
    same.forget()
    assert not same.again("c", "test_z|new")
    assert failure_of(["b", "a"], "took 0.25s") == failure_of(["a", "b"], "took 0.31s") != ""
    assert failure_of([], "") == ""


def test_tests_that_were_made_weaker() -> None:
    old = b"def test_a():\n    assert f(1) == 2\n\ndef test_b():\n    assert f(2) == 3\n    assert f(3) == 4\n"
    fewer = b"def test_a():\n    assert f(1) == 2\n"
    skipped = b"import pytest\n\n@pytest.mark.skip\n" + old
    weaker = old.replace(b"    assert f(3) == 4\n", b"")
    js = b"it('adds', () => {\n  expect(add(1, 2)).toBe(3);\n});\n"
    found = weakened_tests(
        [
            ("tests/test_f.py", old, None),
            ("test_g.py", old, fewer),
            ("test_h.py", old, skipped),
            ("test_i.py", old, weaker),
            ("src/add.test.ts", js, js.replace(b"it(", b"it.skip(")),
            ("test_new.py", None, b"def test_c():\n    pass\n"),  # new
            ("calc.py", old, b""),  # no test file
            ("test_j.py", old, old + b"\ndef test_c():\n    assert f(4) == 5\n"),  # stronger
        ]
    )
    assert found == [
        "tests/test_f.py was deleted",
        "1 test removed from test_g.py",
        "tests in test_h.py are skipped now",
        "test_i.py checks less than before",
        "tests in src/add.test.ts are skipped now",
    ]
    assert weakened_tests([("test_g.py", old, fewer)], "Remove the tests for the old parser") == []


# --------------------------------------------------------------------------- in a long job


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(job_runner, "_ERROR_WAITS_S", (0, 0))
    return tmp_path


async def _calc(server: JobServer, check: str = QUICK) -> None:
    server.write("calc.py", CALC)
    server.write("test_calc.py", TESTS)
    await server.plan("Add mul", ONE, check=check)


async def test_balanced_gives_a_task_three_tries_as_before(folder: Path) -> None:
    async with JobServer(folder) as server:
        await _calc(server)
        stream = await server.run(edit("calc.py", MUL_WRONG), edit("test_mul.py", TEST_MUL), "Added.", "Right.", "Sure.")
        job = await server.job()
        assert [t["attempt"] for t in only("job_task", stream)] == [1, 2, 3]
        assert job["most_tries"] == 3
        assert job["note"].startswith("Task 1 did not work out after 3 tries.")


async def test_fast_gives_two_tries_and_a_limit_of_the_user_comes_first(folder: Path) -> None:
    async with JobServer(folder, verification_level="fast") as server:
        await _calc(server)
        await server.run(edit("calc.py", MUL_WRONG), edit("test_mul.py", TEST_MUL), "Added.", "Right.")
        job = await server.job()
        assert (job["tasks"][0]["tries"], job["most_tries"]) == (2, 2)
        assert job["note"].startswith("Task 1 did not work out after 2 tries.")
    (folder / "one").mkdir()
    async with JobServer(folder / "one", repair_max_tries=1) as server:
        await _calc(server)
        await server.run(edit("calc.py", MUL_WRONG), edit("test_mul.py", TEST_MUL), "Added.")
        assert (await server.job())["note"].startswith("Task 1 did not work out after 1 try.")


async def test_repairs_end_at_the_limit_of_tokens_and_keep_the_best_state(folder: Path) -> None:
    async with JobServer(folder, repair_max_tokens=1) as server:
        await _calc(server)
        await server.run(edit("calc.py", MUL_WRONG), edit("test_mul.py", TEST_MUL), "Added.")
        job = await server.job()
        assert job["tasks"][0]["tries"] == 1 and job["status"] == "failed"
        assert job["note"].startswith("Task 1 stopped after 1 try. The repairs reached their limit of 1 tokens.")
        assert "1 test fails: test_mul." in job["note"]
        assert server.files()["calc.py"] == MUL_WRONG  # what was done stays


async def test_the_same_repair_twice_starts_over_and_then_stops(folder: Path) -> None:
    async with JobServer(folder, verification_level="extreme", second_look=False) as server:
        await _calc(server)
        stream = await server.run(
            edit("calc.py", MUL_WRONG), edit("test_mul.py", TEST_MUL), "Added mul.",
            "It is right.",  # nothing new: the same files and the same error
            edit("calc.py", MUL_WRONG), edit("test_mul.py", TEST_MUL), "Added mul again.",  # a fresh start
            "It is right.",
        )  # fmt: skip
        job = await server.job()
        assert [t["attempt"] for t in only("job_task", stream)] == [1, 2, 3, 4]
        assert any(d.get("label") == "Starting over from the state before this task" for d in only("status", stream))
        assert job["tasks"][0]["tries"] == 4 and job["most_tries"] == 5
        assert job["note"].startswith(
            "Task 1 stopped after 4 tries. The same repair was tried twice in a row, and it failed the same way."
        )
        assert server.files()["calc.py"] == MUL_WRONG
        assert not server.model.script  # the fifth try was never asked for
        first = next(r for r in server.model.requests if "Task 1 of 1" in str(r.messages[-1]["content"]))
        assert "generated inputs" in first.messages[-1]["content"]


async def test_more_tries_also_wait_after_errors_of_the_model_server(folder: Path) -> None:
    async with JobServer(folder, verification_level="extreme") as server:
        await _calc(server)
        stream = await server.run(*[ProviderError("The engine crashed.")] * 5)
        job = await server.job()
        assert job["tasks"][0]["tries"] == 5 and job["note"].startswith("Task 1 did not work out after 5 tries.")
        assert stream[-1][0] == "done"


async def test_a_repair_that_skips_the_tests_is_not_done(folder: Path) -> None:
    broken = MUL.replace("return a + b", "return a - b", 1)
    skipped = "import pytest\n" + TESTS.replace("def test_add", "@pytest.mark.skip\ndef test_add")
    async with JobServer(folder) as server:
        await _calc(server, check=PYTEST)
        stream = await server.run(
            edit("calc.py", broken), "Added mul.",
            edit("test_calc.py", skipped, old=TESTS), "The tests pass now.",
            call("read", path="calc.py"), edit("calc.py", MUL), "Fixed add.",  # the last try starts over, with the tests as they were
        )  # fmt: skip
        checks = [(c["good"], c["for_user"]) for c in only("job_check", stream)]
        assert checks[1] == (False, "The tests were made weaker: tests in test_calc.py are skipped now.")
        assert checks[-1][0] is True and len(checks) == 3
        assert "Error: The tests were made weaker" in server.model.requests[-3].messages[-1]["content"]
        assert server.files()["test_calc.py"] == TESTS
        assert (await server.job())["tasks"][0]["status"] == "done"


# --------------------------------------------------------------------------- one message, and the settings


class _Online(ScriptedModel):
    def is_away(self, model_id: str) -> bool:
        return True


@pytest.fixture
async def online(tmp_path: Path) -> AsyncIterator[JobServer]:
    async with JobServer(tmp_path, _Online(), verification_level="auto") as server:
        yield server


async def test_a_message_online_only_suggests_more_checks(online: JobServer) -> None:
    online.model.script = ["I would hash them.", "Fine."]
    body = {"message": RISKY, "plan_mode": False}
    stream = events(await online.http.post(f"/sessions/{online.id}/chat", json=body))
    note = only("test_check", stream)[0]
    assert note["good"] and note["outcome"] == "not_checked" and "Pick Deep under Checks" in note["for_user"]
    # Chosen for this one message, nothing is suggested
    stream = events(await online.http.post(f"/sessions/{online.id}/chat", json={**body, "verification_level": "fast"}))
    assert not only("test_check", stream)


async def test_the_settings_keep_the_level_and_the_limits(online: JobServer) -> None:
    settings = (await online.http.get("/settings")).json()
    assert (settings["verification_level"], settings["repair_max_tries"]) == ("auto", 0)
    changed = {"verification_level": "deep", "repair_max_tries": 4, "repair_max_minutes": 20}
    answer = await online.http.patch("/settings", json=changed)
    assert answer.status_code == 200 and {k: answer.json()[k] for k in changed} == changed
    assert (await online.http.patch("/settings", json={"verification_level": "highest"})).status_code == 422
    assert (await online.http.patch("/settings", json={"repair_max_tries": 99})).status_code == 422
