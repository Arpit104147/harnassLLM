"""The code index is read beside the answer: a message never waits for a big project."""

from __future__ import annotations

import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.engine import index_build, retrieval
from harnass.engine.explore import run_explore
from harnass.engine.retrieval import CodeIndex, close_indexes, code_index, code_note
from harnass.models import SessionInfo
from harnass.providers._streaming import stream_openai_chat
from harnass.providers.at_work import at_work, model_is_working
from harnass.providers.base import ProviderRequest
from harnass.tools.graph import GraphManager

HERE, AWAY = "http://127.0.0.1:1234/v1/chat/completions", "https://api.example.com/v1/chat/completions"


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[Path]:
    """Many small files, and the one that is asked for at the end of the alphabet."""
    root = tmp_path / "big"
    for n in range(150):
        path = root / f"pkg_{n // 30}" / f"part_{n:03}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"def part_number_{n}(value):\n    return value + {n}\n", encoding="utf-8")
    (root / "zoo.py").write_text("def feed_lions(meat):\n    return meat\n", encoding="utf-8")
    yield root.resolve()
    close_indexes()


@pytest.fixture
def slow_disk(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every file takes a while to read. Returns the names of those that were read."""
    look, read = CodeIndex._look_at, []

    def slowly(self: CodeIndex, rel: str, known: object) -> object:
        time.sleep(0.02)
        read.append(rel)
        return look(self, rel, known)

    monkeypatch.setattr(CodeIndex, "_look_at", slowly)
    monkeypatch.setattr(index_build, "_MOST_REST_S", 0.0)  # the tests need not be that polite
    return read


def _config(root: Path, **extra: object) -> HarnessConfig:
    return HarnessConfig(workspace_root=root, global_config_dir=root.parent / "settings", **extra)


def _until(done: Callable[[], bool], seconds: float = 30.0) -> bool:
    end = time.monotonic() + seconds
    while not done() and time.monotonic() < end:
        time.sleep(0.02)
    return done()


async def _explored(root: Path, config: HarnessConfig, question: str) -> str:
    session = SessionInfo(id="s", workspace_root=str(root), title="t", provider=ProviderType.LM_STUDIO, active_model_id="q")
    res = await run_explore(
        None, session, question=question, fs_tools=None, graph_manager=GraphManager(config), has_map=False, config=config,  # type: ignore[arg-type]
    )  # fmt: skip
    return res.output


async def test_a_message_does_not_wait_for_the_index(repo: Path, slow_disk: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    config = _config(repo)
    began = time.monotonic()
    await code_note(repo, config, "Why is part_number_7 so slow?")
    assert time.monotonic() - began < 1.5  # all files take 3 s and more, and it waited for them before
    assert len(slow_disk) < 100 and _until(lambda: bool(slow_disk))  # a slow system lists the files a little longer

    # Explore can wait longer, but not until the end, and it says that it does not know all files
    monkeypatch.setattr(retrieval, "_UPDATE_SECONDS", 0.2)
    index = code_index(repo, config)
    assert "code files were looked at, so something can be missing here. `search` looks at all" in await _explored(repo, config, "part_number_2")
    # Nobody asks any more, and it goes on by itself until every file is known
    assert _until(lambda: index._build is not None and index._build.ended)
    monkeypatch.undo()
    assert "feed_lions" in await _in_time(repo, config, "Why does feed_lions return the meat?")
    assert (index.partial, index._build.result.left_out) == ("", 0)
    assert "looked at" not in await _explored(repo, config, "feed_lions")


async def test_what_a_question_names_is_found_before_the_rest_is_read(
    repo: Path, slow_disk: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    if shutil.which("git") is None:
        pytest.skip("no git here")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "secret_part.key").write_text("feed_lions\n", encoding="utf-8")
    config = _config(repo, graph_max_code_files=5)
    note = await _in_time(repo, config, "Why does feed_lions return the meat?")
    assert note.splitlines()[1:] == ["- zoo.py:1-2 feed_lions"]
    assert slow_disk[0] == "zoo.py"
    # Git is only asked while the index does not know all files
    asked = []
    monkeypatch.setattr(retrieval, "_files_with", lambda root, names: asked.append(names) or [])
    whole = repo.parent / "small"
    whole.mkdir()
    (whole / "one.py").write_text("def one():\n    return 1\n", encoding="utf-8")
    small = CodeIndex(whole, _config(whole))
    small.update()
    asked.clear()
    small._last_update = 0.0
    assert small.retrieve("Why does feed_lions return the meat?", max_tokens=500) == [] and asked == []
    monkeypatch.undo()
    # Also a file that is left out because there are too many
    assert _until(lambda: code_index(repo, config)._build.ended)
    code_index(repo, config)._last_update = 0.0
    note = await _in_time(repo, config, "Look at part_number_144 please")
    assert note.splitlines()[1:] == ["- pkg_4/part_144.py:1-2 part_number_144"]


async def _in_time(root: Path, config: HarnessConfig, question: str) -> str:
    """The note behind a question. On a busy machine git can need longer than a message waits, so ask again then."""
    for _ in range(20):
        if note := await code_note(root, config, question):
            return note
    return ""


def test_one_build_at_a_time_and_none_after_the_project_is_closed(
    repo: Path, slow_disk: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(retrieval, "_UPDATE_SECONDS", 0.1)
    index = code_index(repo, _config(repo))
    asking = [threading.Thread(target=index.retrieve, args=(f"part_number_{n}",), kwargs={"max_tokens": 500}) for n in range(5)]
    for one in asking:
        one.start()
    for one in asking:
        one.join()
    reading = [t for t in threading.enumerate() if t.name == "code-index"]
    assert len(reading) == 1 and reading[0].daemon
    close_indexes(repo.parent / "another")
    assert reading[0].is_alive()
    close_indexes(repo.parent)
    assert not reading[0].is_alive()
    seen = len(slow_disk)
    assert seen < 151
    shutil.rmtree(repo)  # Windows would refuse that while the index is open
    time.sleep(0.1)
    assert len(slow_disk) == seen and not repo.exists()


async def test_it_waits_while_a_model_on_this_computer_works(repo: Path, slow_disk: list[str]) -> None:
    index = code_index(repo, _config(repo))
    async with at_work(HERE):
        index._refresh(0.0, "part")
        time.sleep(0.5)
        waiting = len(slow_disk)
        assert waiting <= 1
        time.sleep(0.3)
        assert len(slow_disk) == waiting
        # A tool of the model waits for it, so the model does not work. A slow system may need more than one such wait
        assert _until(lambda: index._refresh(0.3) or len(slow_disk) > waiting) and len(slow_disk) < 151
    async with at_work(AWAY):  # one on another computer needs nothing of this one
        seen = len(slow_disk)
        assert _until(lambda: len(slow_disk) > seen + 5)
    assert _until(lambda: index._build.ended) and len(set(slow_disk)) == 151


async def test_the_app_knows_when_a_model_on_this_computer_works() -> None:
    seen: list[bool] = []

    def answer(_: httpx.Request) -> httpx.Response:
        seen.append(model_is_working())
        return httpx.Response(200, text='data: {"choices": [{"delta": {"content": "Hi"}}]}\n\ndata: [DONE]\n\n')

    request = ProviderRequest(model_id="m", messages=[{"role": "user", "content": "Hi"}])
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        for address in (HERE, AWAY):
            chunks = stream_openai_chat(client, address, {}, request)
            async for _ in chunks:
                seen.append(model_is_working())
                break  # the user stops it
            await chunks.aclose()
            seen.append(model_is_working())
    assert seen == [True, True, False, False, False, False]


async def test_a_place_that_changed_is_right_although_not_all_files_were_looked_at(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(repo)
    index = code_index(repo, config)
    index.update()
    look = CodeIndex._look_at

    def slowly(self: CodeIndex, rel: str, known: object) -> object:
        if threading.current_thread().name == "code-index":
            time.sleep(0.05)
        return look(self, rel, known)

    monkeypatch.setattr(CodeIndex, "_look_at", slowly)
    monkeypatch.setattr(retrieval, "_NOTE_SECONDS", 20.0)
    (repo / "zoo.py").write_text("import os\n\n\ndef feed_lions(meat):\n    return meat\n", encoding="utf-8")
    index._last_update = 0.0
    assert "- zoo.py:4-5 feed_lions" in await code_note(repo, config, "Why does feed_lions return the meat?")
    (repo / "zoo.py").unlink()
    assert await code_note(repo, config, "Why does feed_lions return the meat?") == ""
