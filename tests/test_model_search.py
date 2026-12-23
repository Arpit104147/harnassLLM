"""Tests for looking for models on Hugging Face: names, sizes, what fits, descriptions and errors."""

import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest

from harnass.config import HarnessConfig
from harnass.runtime import hub as hub_module
from harnass.runtime import manager as manager_module
from harnass.runtime.hub import HubClient, HubError, HubFile, HubGone, Room, SearchSort, judge, read_options
from harnass.runtime.model_card import read_card
from harnass.runtime.system import Memory
from harnass.server import create_app
from tests.fakes import llama_server
from tests.fakes.hub import FakeHub
from tests.fakes.models import chat_model, write_model


GB = 10**9


@pytest.fixture
def hub() -> Iterator[FakeHub]:
    with FakeHub() as fake:
        yield fake


@pytest.fixture
async def client(hub: FakeHub) -> AsyncIterator[HubClient]:
    made = HubClient(hub.url)
    yield made
    await made.close()


@pytest.fixture
async def app(hub: FakeHub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    """The app on a computer with 30 GB of memory, of which 20 GB are free."""
    monkeypatch.setattr(manager_module, "read_memory", lambda: Memory(30 * GB, 20 * GB))
    config = HarnessConfig(
        workspace_root=tmp_path,
        global_config_dir=tmp_path / "config",
        model_folders=[str(tmp_path / "models")],
        custom_engines=[llama_server.__file__],
        default_engine=llama_server.__file__,
        hub_url=hub.url,
    )
    made = create_app(config, auth_token=None)
    transport = httpx.ASGITransport(app=made)
    async with made.router.lifespan_context(made), httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        yield c


def _options(**files: float) -> list[hub_module.DownloadOption]:
    return read_options([HubFile(path=p, size=int(gb * GB), sha256="0" * 64) for p, gb in files.items()])


# ---------------------------------------------------------------- files


def test_sorts_files_into_versions_and_helpers() -> None:
    """Names as they are on Hugging Face."""
    found = _options(**{
        "Muse-Glimmer-1.5-30B-UD-Q4_K_XL.gguf": 15.7,
        "Muse-Glimmer-1.5-30B-NVFP4.gguf": 16.4,
        "BF16/Muse-Glimmer-1.5-30B-BF16-00001-of-00002.gguf": 40,
        "BF16/Muse-Glimmer-1.5-30B-BF16-00002-of-00002.gguf": 15.7,
        "Q2/Muse-Glimmer-1.5-30B-Q2_K-00001-of-00003.gguf": 9,  # the rest is missing
        "mmproj-Muse-Glimmer-1.5-30B-BF16.gguf": 3.9,
        "mmproj-Muse-Glimmer-1.5-30B-Q8_0.gguf": 2.1,
        "dflash/dflash-Muse-Glimmer-1.5-30B-Q8_0.gguf": 3,
        "MTP/mtp-Muse-Glimmer-1.5-30B-Q4_0.gguf": 1.4,
        "lora/Muse-Glimmer-1.5-30B-lora-q8_0.gguf": 0.1,
        "ngram/Muse-Glimmer-ngram-BF16.gguf": 41,
        "imatrix_unsloth.gguf": 0.1,
    })
    assert [(o.kind, o.label, len(o.files), round(o.size_bytes / GB, 1)) for o in found] == [
        ("model", "UD-Q4_K_XL", 1, 17.8),
        ("model", "NVFP4", 1, 18.5),
        ("model", "BF16", 2, 57.8),
        ("helper", "MTP Q4_0", 1, 1.4),
        ("helper", "DFlash Q8_0", 1, 3.0),
    ]
    assert {o.vision.path if o.vision else None for o in found} == {"mmproj-Muse-Glimmer-1.5-30B-Q8_0.gguf", None}


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (["loyal-6gb.gguf"], ["model loyal-6gb"]),
        (["Bonsai-9B-PQ2_0-MTP-Q8_0.gguf", "Bonsai-9B-Q2_0.gguf"], ["model PQ2_0-MTP-Q8_0", "model Q2_0"]),
        (["Qwen3.8-27B-draft-Q4_0.gguf", "Qwen3.8-27B-Q4_0.gguf"], ["helper Draft Q4_0", "model Q4_0"]),
        (["Draft-Writer-7B-Q4_0.gguf"], ["model Q4_0"]),
        (["Eagle2.5-8B-Q4_0.gguf"], ["model Q4_0"]),
        (["Qwen3-8B-eagle3-Q8_0.gguf"], ["helper Eagle Q8_0"]),
        (["heretic.Q4_K_M.gguf", "heretic.mmproj-f16.gguf", "heretic.IQ3_S.gguf"], ["model IQ3_S", "model Q4_K_M"]),
        (["A-4B-Q4_K_M.gguf", "A-4B-Q4_K_S.gguf"], ["model Q4_K_M", "model Q4_K_S"]),
        (["v1/A-Q4_0.gguf", "v2/A-Q4_0.gguf"], ["model Q4_0 (v1)", "model Q4_0 (v2)"]),
    ],
)
def test_names_what_sets_a_version_apart(names: list[str], expected: list[str]) -> None:
    assert sorted(f"{o.kind} {o.label}" for o in _options(**dict.fromkeys(names, 1.0))) == expected


def test_marks_what_fits_and_recommends_one() -> None:
    sizes = {"A-IQ2_M.gguf": 9, "A-Q3_K_M.gguf": 13, "A-Q4_K_M.gguf": 16, "A-Q8_0.gguf": 23, "A-F16.gguf": 50, "mtp-A.gguf": 1}

    def marks(free: float, graphics: float = 0) -> tuple[list[str], str, list[str]]:
        options = _options(**sizes)
        judge(options, Room(free=int(free * GB), total=30 * GB, graphics=int(graphics * GB)))
        fits = [o.fits for o in options if o.kind == "model"]
        assert options[-1].fits == ""  # a helper is loaded together with a model
        return fits, " ".join(o.label for o in options if o.recommended), [o.label for o in options if o.on_gpu]

    assert marks(20, 15) == (["now", "now", "now", "alone", "no"], "Q4_K_M", ["IQ2_M", "Q3_K_M"])
    # A tenth stays free for the conversation, so 16 GB do not fit into 17
    assert marks(17) == (["now", "now", "alone", "alone", "no"], "Q3_K_M", [])
    assert marks(11)[1] == "Q4_K_M"  # only two bits fit now, and those make mistakes
    unknown = _options(**sizes)
    judge(unknown, Room())
    assert {o.fits for o in unknown} == {""} and not any(o.recommended or o.on_gpu for o in unknown)


# ---------------------------------------------------------------- searching


async def test_nothing_is_asked_before_somebody_searches(app: httpx.AsyncClient, hub: FakeHub) -> None:
    for path in ("/engine", "/library", "/downloads", "/settings", "/models"):
        await app.get(path)
    assert hub.asked == []


async def test_finds_models_that_this_computer_can_run(app: httpx.AsyncClient, hub: FakeHub) -> None:
    files = {"M-Q4_K_M.gguf": 5 * GB, "mmproj-F16.gguf": GB}
    hub.add("maker/Small-9B-GGUF", files, gguf={"total": 9 * GB}, likes=5)
    hub.add("maker/Huge-700B-GGUF", {"H-Q4_K_M.gguf": 400 * GB}, gguf={"total": 700 * GB}, likes=9)
    hub.add("maker/Painter-GGUF", {"P-Q4_0.gguf": GB}, pipeline_tag="text-to-image")
    # The facts were read from a small extra file, so nobody knows the size
    hub.add("maker/Riddle-GGUF", {"R-Q4_0.gguf": 90 * GB}, gguf={"total": 10**7, "chat_template": None})
    hub.add("other/plain-3B-GGUF", {"p-Q8_0.gguf": 3 * GB}, gguf={"chat_template": "{{ messages }}"}, likes=7)

    popular = (await app.get("/hub/search")).json()
    assert [m["repo"] for m in popular["models"]] == ["maker/Small-9B-GGUF", "other/plain-3B-GGUF"]
    assert (popular["for_other_programs"], popular["too_big"], popular["limit_bytes"]) == (2, 1, 18 * GB)
    small, plain = popular["models"]
    assert (small["name"], small["publisher"], small["parameters"]) == ("Small 9B", "maker", "9B")
    assert (small["vision"], small["tools"], small["thinking"], small["likes"]) == (True, True, True, 5)
    assert (plain["vision"], plain["tools"], plain["thinking"]) == (False, False, False)
    assert abs(small["about_bytes"] - 5.4 * GB) < 0.1 * GB

    everything = (await app.get("/hub/search", params={"words": "maker", "fits": False, "sort": "likes"})).json()
    assert [m["name"] for m in everything["models"]] == ["Huge 700B", "Small 9B", "Riddle"]
    assert everything["models"][2]["tools"] is None  # not known, so no promise
    assert (await app.get("/hub/search", params={"words": "x" * 121})).status_code == 422


async def test_more_results_can_be_asked_for(
    client: HubClient, hub: FakeHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hub_module, "_PAGE", 2)
    for number in range(5):
        hub.add(f"maker/M{number}-3B-GGUF", {"m-Q4_0.gguf": GB}, downloads=number)
    names: list[str] = []
    cursor = ""
    for _ in range(3):
        found, _, cursor = await client.search("", SearchSort.DOWNLOADS, cursor)
        names += [m.name for m in found]
    assert names == ["M4 3B", "M3 3B", "M2 3B", "M1 3B", "M0 3B"] and cursor == ""
    asked = len(hub.asked)
    await client.search("", SearchSort.DOWNLOADS)
    assert len(hub.asked) == asked  # the same question is not sent twice in a few minutes


async def test_shows_everything_about_one_model(app: httpx.AsyncClient, hub: FakeHub, tmp_path: Path) -> None:
    mine = write_model(tmp_path / "models" / "maker" / "Tiny-GGUF" / "Tiny-3B-Q4_0.gguf", chat_model())
    hub.add(
        "maker/Tiny-3B-GGUF",
        {"Tiny-3B-Q4_0.gguf": mine.read_bytes(), "Tiny-3B-Q8_0.gguf": 3 * GB},
        tags=["gguf", "base_model:lab/Tiny-3B", "base_model:quantized:lab/Tiny-3B", "license:apache-2.0"],
        gated="auto",
    )
    model = (await app.get("/hub/model", params={"repo": "maker/Tiny-3B-GGUF"})).json()
    assert (model["license"], model["made_from"], model["context_length"]) == ("apache-2.0", "lab/Tiny-3B", 32768)
    assert model["page"] == f"{hub.url}/maker/Tiny-3B-GGUF" and model["needs_account"]
    assert [(o["label"], o["here"], o["fits"], o["on_gpu"]) for o in model["options"]] == [
        ("Q4_0", True, "now", True),
        ("Q8_0", False, "now", True),  # the stand-in engine has 8 GB of graphics memory
    ]
    assert (await app.get("/hub/model", params={"repo": "maker/Gone"})).status_code == 404


async def test_opens_only_pages_of_models(app: httpx.AsyncClient, hub: FakeHub, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", lambda address: opened.append(address) or len(opened) == 1)
    assert (await app.post("/hub/open", params={"repo": "maker/Tiny"})).status_code == 204
    assert (await app.post("/hub/open", params={"repo": "file:///etc/passwd"})).status_code == 404
    assert opened == [f"{hub.url}/maker/Tiny"]
    assert "The address is" in (await app.post("/hub/open", params={"repo": "maker/Tiny"})).json()["detail"]


async def test_problems_are_explained_in_plain_words(client: HubClient, hub: FakeHub, app: httpx.AsyncClient) -> None:
    hub.add("maker/Closed-3B-GGUF", {}, gated="manual", card="secret")
    with pytest.raises(HubGone, match="sign in"):
        await client.card("maker/Closed-3B-GGUF")
    with pytest.raises(HubGone, match="no longer on Hugging Face"):
        await client.details("maker/Nothing")
    for code, words in ((429, "short break"), (503, "problem right now")):
        hub.refuse_with = code
        with pytest.raises(HubError, match=words):
            await client.search("a", SearchSort.BEST)
    hub.refuse_with = 0
    hub.offline = True
    answer = await app.get("/hub/search", params={"words": "a"})
    assert answer.status_code == 502 and "Check the internet connection" in answer.json()["detail"]


# ---------------------------------------------------------------- descriptions


PAGE = "https://huggingface.co/lab/Muse-Glimmer-30B-GGUF"


def test_turns_a_description_into_plain_text() -> None:
    card = read_card(
        "---\nlicense: mit\ntags:\n- x\n---\n"
        '<div align="center">\n    <a href="https://discord.gg/x"><img src="https://x.io/d.png"></a>\n'
        "    <h1>Muse <b>Glimmer</b></h1>\n</div>\n<!-- hidden -->\n\n"
        "[![badge](https://img.shields.io/x.svg)](https://x.io) Quantized with llama.cpp, see our guide, it is great.\n\n"
        "**Muse Glimmer** is a [30B model](https://x.io/30b) for coding on small computers. It thinks first.\n\n"
        "```html\n<b>kept</b>\n```\n\n<table><tr><th>Test</th></tr><tr><td>71 %</td></tr></table>\n\n"
        "[start](./START.md) and [below](#use)\n<script>alert(1)</script>",
        PAGE,
    )
    assert card.summary == "Muse Glimmer is a 30B model for coding on small computers. It thinks first."
    assert card.text.startswith("# Muse Glimmer") and "```html\n<b>kept</b>\n```" in card.text
    assert "| Test |" in card.text and "| 71 % |" in card.text and card.had_pictures
    assert f"[start]({PAGE}/blob/main/START.md) and [below]({PAGE}#use)" in card.text
    for gone in ("license: mit", "hidden", "alert", ".png", ".svg", "discord", "<div", "<a"):
        assert gone not in card.text
    assert read_card("Just some short words.", PAGE).summary == ""
    assert read_card("", PAGE).text == ""


def test_indented_html_does_not_turn_into_code() -> None:
    card = read_card(
        '<div>\n  <p style="x">\n    Runs at <b>200 tokens</b> with <a href="https://x.io">this app</a>!\n'
        "    Second line\n  </p>\n</div>\n\n- one\n    - inner\n\n    real code\n",
        PAGE,
    )
    assert "\nRuns at **200 tokens** with [this app](https://x.io)!\nSecond line\n" in f"\n{card.text}\n"
    assert "- one\n    - inner\n\n    real code" in card.text


@pytest.mark.parametrize(
    "piece",
    ['<a href="', "![", "<a href='x'>", "<b>", "<!--", "<table>", "<h1>", "[ ](", "---\n", "<script>", "<div ", "[a",
     "<table><tr><td>", "![a](x(", "*", "_ ", "```\n", "<a href='x'>a</a>", "> ", "- "],
)
def test_a_hostile_description_cannot_hold_up_the_app(piece: str) -> None:
    before = time.monotonic()
    read_card((piece * 100_000)[:100_000] + "</table></a></b>", PAGE)
    assert time.monotonic() - before < 5  # a laptop under load needs well below a second
