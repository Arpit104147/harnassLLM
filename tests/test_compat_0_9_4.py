"""What 0.9.4 saved with its browser still opens, and what this version saves still opens in 0.9.4.

The files in tests/fixtures/compat/0.9.4 were written by 0.9.4 itself, see make_fixtures.py there. That its settings,
chats and long jobs open at all is tested in test_compat_0_9_3.py, for every older version alike. Here is what belongs
to the browser, and the way back: somebody who goes back to 0.9.4 finds their settings as they were.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from collections.abc import AsyncIterator
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import pytest

from harnass.config import USER_SETTINGS, HarnessConfig, ProviderType
from harnass.models import LoadedModelInfo
from harnass.server import create_app
from tests.fakes.jobs import ScriptedModel, events
from tests.fixtures.compat.make_fixtures import PROJECT, TYPED, _another

SAVED = Path(__file__).parent / "fixtures" / "compat" / "0.9.4"
CHAT = SAVED / "browser"
TAG = "v0.9.4"
#: The settings of the browser that 0.9.4 had, with their standard. Names and meaning stay
BROWSER_SETTINGS = {"browser_tool": False, "page_check": True, "browser_gpu": False, "browser_evidence": False}


def _load(folder: Path, settings: dict[str, Any]) -> HarnessConfig:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    cfg = HarnessConfig.load_with_user_settings(global_config_dir=folder)
    assert cfg.problem == ""
    return cfg


def _read(name: str) -> Any:
    return json.loads((SAVED / name).read_text("utf-8"))


# ------------------------------------------------------------------ settings of 0.9.4


def test_who_changed_nothing_in_0_9_4_gets_the_standard_of_today(tmp_path: Path) -> None:
    cfg = _load(tmp_path, _read("settings_standard.json"))
    now = cfg.model_dump(mode="json", include=set(USER_SETTINGS))
    fresh = HarnessConfig(global_config_dir=tmp_path / "new").model_dump(mode="json", include=set(USER_SETTINGS))
    assert now == fresh
    assert {name: getattr(cfg, name) for name in BROWSER_SETTINGS} == BROWSER_SETTINGS


def test_the_settings_of_the_browser_keep_their_names_and_values(tmp_path: Path) -> None:
    saved = _read("settings_all_changed.json")
    cfg = _load(tmp_path, saved)
    changed = {name: not standard for name, standard in BROWSER_SETTINGS.items()}
    assert {name: saved[name] for name in BROWSER_SETTINGS} == changed  # the file holds the other value of each
    assert {name: getattr(cfg, name) for name in BROWSER_SETTINGS} == changed

    cfg.max_skills = 3
    written = json.loads(cfg.save_user_settings().read_text("utf-8"))
    assert {name: written[name] for name in BROWSER_SETTINGS} == changed  # also the one that the user typed in


def test_a_setting_that_0_9_4_did_not_have_starts_with_its_standard(tmp_path: Path) -> None:
    saved = _read("settings_all_changed.json")
    cfg = _load(tmp_path, saved)
    for name in set(USER_SETTINGS) - saved.keys():
        assert getattr(cfg, name) == HarnessConfig.model_fields[name].get_default(call_default_factory=True), name


# ------------------------------------------------------------------ the way back to 0.9.4


def _file_of_today(folder: Path) -> dict[str, Any]:
    """A settings file that this version wrote, with another value than the standard in every setting."""
    cfg = _load(folder, TYPED)
    for name in USER_SETTINGS:
        setattr(cfg, name, _another(cfg, name))
    return json.loads(cfg.save_user_settings().read_text("utf-8"))


def _fits(rule: dict[str, Any], value: object) -> bool:
    """Whether 0.9.4 takes this value: what does not fit is left out there, and the standard counts."""
    if "anyOf" in rule:
        return any(_fits(one, value) for one in rule["anyOf"])
    kinds = {"string": str, "boolean": bool, "integer": int, "number": (int, float), "array": list, "object": dict, "null": type(None)}
    if not isinstance(value, kinds[rule["type"]]) or (isinstance(value, bool) and rule["type"] != "boolean"):
        return False
    if "enum" in rule and value not in rule["enum"]:
        return False
    low, high = rule.get("minimum"), rule.get("maximum")
    return (low is None or value >= low) and (high is None or value <= high)  # type: ignore[operator]


def test_0_9_4_takes_every_value_that_this_version_saves(tmp_path: Path) -> None:
    """By the rules of 0.9.4, recorded from its code. This runs also where the history of the project is missing."""
    written, rules = _file_of_today(tmp_path), _read("reads.json")
    assert rules.keys() <= written.keys(), "0.9.4 would lose these: it does not find them any more"
    assert [name for name, rule in rules.items() if not _fits(rule, written[name])] == []


def test_the_recorded_rules_tell_right_from_wrong() -> None:
    rules = _read("reads.json")
    for name, good, bad in (
        ("browser_tool", True, "chromium"), ("voice_speed", 1, 3.0), ("verification_level", "deep", "ultra"),
        ("model_folders", None, "x"), ("lsp_idle_seconds", 10, 9), ("max_skills", 3, True),
    ):  # fmt: skip
        assert _fits(rules[name], good) and not _fits(rules[name], bad), name


_IN_0_9_4 = """
import json, sys
from pathlib import Path
from harnass.config import USER_SETTINGS, HarnessConfig

cfg = HarnessConfig.load_with_user_settings(global_config_dir=Path(sys.argv[1]))
read = cfg.model_dump(mode="json", include={*USER_SETTINGS, "browser_evidence"})
cfg.max_skills = 3
cfg.save_user_settings()
print(json.dumps({"problem": cfg.problem, "read": read, "code": HarnessConfig.load_with_user_settings.__code__.co_filename}))
"""


@pytest.fixture
def code_of_0_9_4(tmp_path: Path) -> Path:
    """The program of the tag, where the history of the project is there. GitHub's checkout has only the newest commit."""
    root = Path(__file__).parents[1]
    git = shutil.which("git")
    packed = subprocess.run([git, "-C", str(root), "archive", TAG, "backend"], capture_output=True) if git else None
    if packed is None or packed.returncode:
        pytest.skip(f"the tag {TAG} is not in this copy of the project, so only its recorded rules were asked")
    with tarfile.open(fileobj=io.BytesIO(packed.stdout)) as tar:
        tar.extractall(tmp_path / TAG, filter="data")
    return tmp_path / TAG / "backend"


def test_the_code_of_0_9_4_opens_a_settings_file_of_this_version(tmp_path: Path, code_of_0_9_4: Path) -> None:
    folder = tmp_path / "config"
    written = _file_of_today(folder)
    env = {**os.environ, "PYTHONPATH": str(code_of_0_9_4), "PYTHONDONTWRITEBYTECODE": "1"}
    ran = subprocess.run([sys.executable, "-c", _IN_0_9_4, str(folder)], capture_output=True, text=True, env=env, timeout=60)
    assert ran.returncode == 0, ran.stderr
    said = json.loads(ran.stdout)
    assert said["code"].startswith(str(code_of_0_9_4)) and said["problem"] == ""
    assert said["read"] == {name: written[name] for name in said["read"]}
    assert said["read"].keys() == _read("reads.json").keys()  # the recorded rules are about the same settings

    # 0.9.4 has written the file now. What only this version knows is still in it
    back = json.loads((folder / "settings.json").read_text("utf-8"))
    assert back == written | {"max_skills": 3}
    assert HarnessConfig.load_with_user_settings(global_config_dir=folder).browser_tool is True


# ------------------------------------------------------------------ the chat with the browser


class _Opened:
    """The saved chat, put where a user of 0.9.4 has it, and opened by the app of today."""

    def __init__(self, folder: Path) -> None:
        self.project = folder / "project"
        self.config = folder / "config"
        self.project.mkdir(parents=True)
        self.config.mkdir()
        (self.project / "index.html").write_text("<title>Fake</title>\n", encoding="utf-8")
        shutil.copyfile(CHAT / "sessions.db", self.config / "sessions.db")
        here = json.dumps(str(self.project))[1:-1]  # as it stands inside of JSON, also on Windows
        with closing(sqlite3.connect(self.config / "sessions.db")) as conn:
            conn.execute("UPDATE sessions SET workspace_root = ?", (str(self.project),))
            conn.execute("UPDATE messages SET attachments_json = replace(attachments_json, ?, ?)", (PROJECT, here))
            conn.execute("UPDATE archive_chunks SET file_path = replace(file_path, ?, ?)", (PROJECT, str(self.project)))
            conn.commit()
            (self.id,) = conn.execute("SELECT id FROM sessions").fetchone()
        self.folder = self.project / ".harness" / "sessions" / self.id
        shutil.copytree(CHAT / "session", self.folder)
        for facts in (self.folder / "attachments").glob("*.json"):
            facts.write_text(facts.read_text("utf-8").replace(PROJECT, here), encoding="utf-8")
        self.model = _Seeing()
        cfg = HarnessConfig.load_with_user_settings(global_config_dir=self.config, workspace_root=self.project)
        cfg.auto_index_graph = cfg.second_look = False
        self.app = create_app(cfg, adapter_overrides={ProviderType.LM_STUDIO: self.model})
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test", timeout=60)

    async def get(self, path: str = "") -> Any:
        answer = await self.http.get(f"/sessions/{self.id}{path}")
        assert answer.status_code == 200, (path, answer.text)
        return answer.json()


class _Seeing(ScriptedModel):
    async def list_models(self) -> list[LoadedModelInfo]:
        return [LoadedModelInfo(model_id="smolswarm-9b", provider=ProviderType.LM_STUDIO, supports_vision=True)]


@pytest.fixture
async def chat(tmp_path: Path) -> AsyncIterator[_Opened]:
    opened = _Opened(tmp_path)
    async with opened.app.router.lifespan_context(opened.app):
        yield opened
        await opened.http.aclose()


def _holds(now: Any, before: Any, at: str = "") -> None:
    """All that was there is there and the same. There may be more."""
    if isinstance(before, dict):
        for key, value in before.items():
            assert key in now, f"{at}.{key} is gone"
            _holds(now[key], value, f"{at}.{key}")
    elif isinstance(before, list):
        assert len(now) == len(before), at
        for index, value in enumerate(before):
            _holds(now[index], value, f"{at}[{index}]")
    else:
        assert now == before, at


async def test_the_chat_shows_the_same_messages_as_in_0_9_4(chat: _Opened) -> None:
    """`transcript.json` is what 0.9.4 gave its interface. The interface draws the chat from it, see compat-094.test.tsx."""
    here = json.dumps(str(chat.project))[1:-1]
    before = json.loads((CHAT / "transcript.json").read_text("utf-8").replace(PROJECT, here))
    now = await chat.get("/transcript")
    _holds(now["messages"], before["messages"])
    assert now["message_count"] == before["message_count"] == 55


async def test_every_browser_step_is_there_with_what_came_back(chat: _Opened) -> None:
    rows = [row["message"] for row in (await chat.get("/transcript"))["messages"]]
    calls = {call["id"]: call for row in rows for call in row["tool_calls"] if call["name"] in ("browser", "inspect_page")}
    done = [call["arguments"].get("action", "inspect_page") for call in calls.values()]
    assert done[:8] == ["open", "dom", "click", "press", "assert", "measure", "inspect_page", "screenshot"]
    answers = {row["tool_call_id"]: row["content"] for row in rows if row["role"] == "tool"}
    said = {name: answers[id] for id, name in zip(calls, done, strict=True)}
    assert '[1] button "Start"' in said["dom"]
    assert said["click"].startswith('ERROR: Nothing matches target "Stop"')
    assert said["assert"].startswith("PASSED: document.title === 'Fake'")
    assert said["measure"].startswith("Rendering: software")
    assert said["inspect_page"].startswith("Inspected http://127.0.0.1:") and "Title: Fake" in said["inspect_page"]
    # What the finish check found in the browser, for the user and for the model
    [check] = [row["content"] for row in rows if row["name"] == "test_check" and "browser" in row["content"].split("\n")[0]]
    assert check.startswith("Checked in the browser: 1 problem\n") and "score is not a number (index.html line 2)" in check


async def test_every_picture_still_opens(chat: _Opened) -> None:
    rows = [row["message"] for row in (await chat.get("/transcript"))["messages"]]
    pictures = [picture for row in rows if row["role"] == "tool" for picture in row["attachments"]]
    assert [p["name"] for p in pictures] == ["browser.png"] * 3
    for picture in pictures:
        answer = await chat.http.get(f"/sessions/{chat.id}/attachments/{picture['id']}")
        assert answer.status_code == 200 and answer.headers["content-type"] == "image/png"
        assert answer.content == (CHAT / "session" / "attachments" / picture["id"]).read_bytes()
        assert answer.content.startswith(b"\x89PNG")


async def test_the_proofs_from_the_browser_and_the_paused_job_are_there(chat: _Opened) -> None:
    wanted = (await chat.get("/requirements"))["items"]
    assert [(item["id"], item["status"]) for item in wanted] == [("R1", "verified"), ("R2", "pending"), ("R3", "unverified")]
    proofs = [proof for proof in wanted[0]["evidence"] if proof["method"] == "browser"]
    assert proofs and all(proof["passed"] and proof["text"].startswith("Browser assert passed: document.title") for proof in proofs)

    job = await chat.get("/job")
    assert (job["goal"], job["status"]) == ("Add a help page", "paused")
    assert [(task["title"], task["status"]) for task in job["tasks"]] == [("Write help.html", "done"), ("Link it", "open")]


async def test_the_parts_around_the_chat_open_too(chat: _Opened) -> None:
    assert [one["id"] for one in (await chat.http.get("/sessions")).json()] == [chat.id]
    panel = await chat.get("/browser")  # what the browser did was never saved for the panel, so it begins empty
    assert (panel["running"], panel["steps"], panel["screenshot_id"]) == (False, [], "")
    assert len((await chat.get("/archives"))["chunks"]) == 2
    assert (await chat.get("/analytics"))["session_id"] == chat.id


async def test_the_chat_goes_on_with_its_old_browser_steps(chat: _Opened) -> None:
    chat.model.script = ["It is called Fake."]
    told = events(await chat.http.post(f"/sessions/{chat.id}/chat", json={"message": "What is the title of the page?"}))
    assert told[-1][0] == "done", told[-1]
    read = chat.model.requests[0].messages
    assert any(m["role"] == "tool" and m["content"].startswith('Page: "Fake" index.html') for m in read)
    assert len((await chat.get("/transcript"))["messages"]) == 57
