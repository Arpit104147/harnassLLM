"""Animations that explain something: the model names parts and changes, the app checks each of them."""

import json
from functools import partial
from pathlib import Path

import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.engine import animation as scenes
from harnass.engine import animation_runner
from harnass.engine.animation import Animation
from harnass.engine.animation_runner import asks_for_animation
from harnass.engine.small_jobs import SmallJobs
from harnass.models import Attachment, LoadedModelInfo
from harnass.providers import ProviderError
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.server import create_app
from tests.fakes.animation_demo import TOPICS, told
from tests.fakes.animation_model import answer


def _steps(*told: tuple[str, str, str, str, str, str]) -> list[dict[str, str]]:
    names = ("what", "from", "to", "becomes", "note", "level")
    return [{"title": f"Number {n}", "say": f"Sentence {n}.", **dict(zip(names, step, strict=True))} for n, step in enumerate(told, 1)]


PLACES = [{"name": "Memory", "picture": "memory"}, {"name": "Swap", "picture": "disk"}]
STORY = {
    "title": "Virtual memory and swap",
    "shape": "row",
    "places": PLACES,
    "steps": _steps(
        ("Mail app", "Memory", "Memory", "", "open", ""),
        ("Browser", "", "Memory", "", "", "100 percent"),
        ("Mail app", "Memory", "Swap", "", "not used", "70 %"),
        ("Photo app", "", "Memory", "", "", ""),
    ),
}


class _Teller(BaseProviderAdapter):
    """Answers each small job in its form, like a model of a server that knows forms."""

    def __init__(self, story: object = STORY, *, forms: bool = True) -> None:
        self.requests: list[ProviderRequest] = []
        self.story, self.forms = story, forms

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return True

    async def stream_chat(self, request: ProviderRequest, cancel_event=None):
        form = request.extra_body.get("response_format")
        if form and not self.forms:
            raise ProviderError("response_format is not supported")
        self.requests.append(request)
        asked = request.messages[-1]["content"]
        if "Which picture shows it best?" in asked:
            answer: object = {"kind": "places"}
        elif "Somebody wants to understand" in asked:
            answer = self.story
        else:
            answer = "It is about memory."
        text = answer if isinstance(answer, str) else json.dumps(answer)
        yield ProviderStreamChunk(content_delta=text if form or isinstance(answer, str) else f"Here it is:\n```json\n{text}\n```")


def _made(places: list, *steps: tuple[str, str, str, str, str, str]) -> tuple[list[str], Animation]:
    """Return every change as text, and the animation."""
    made = scenes.read_moves({"title": "T", "places": places, "steps": _steps(*steps)})
    assert made
    return ["; ".join(" ".join(filter(None, (c.do, c.what, c.to and f"> {c.to}", c.words))) for c in s.changes) for s in made[0].steps], made[0]


def test_every_step_moves_something_between_places() -> None:
    changes, animation = _made(
        PLACES,
        ("Mail app", "Memory", "Memory", "", "open", ""),
        ("browser", "", "memory", "", "", "about 250%"),
        ("mail apps", "Memory", "Swap", "", "", "it is 37 °C"),
        ("Mail app", "Swap", "Memory", "Letter", "", ""),
    )
    # Slips in the names are put right, percent end at 100, and what is new comes from nowhere
    assert changes == ["mark Mail app open", "move Browser > Memory; value Memory 100 %", "move Mail app > Swap; value Swap 37 °C", "move Mail app > Memory; turn Mail app > Letter"]
    assert [(t.name, t.start) for t in animation.things] == [("Mail app", "Memory"), ("Browser", "nowhere"), ("Letter", "nowhere")]
    assert animation.where(0) == {"Mail app": ["Memory"], "Browser": [], "Letter": []}
    assert animation.where(4) == {"Mail app": [], "Browser": ["Memory"], "Letter": ["Memory"]}


def test_what_leaves_twice_is_copied() -> None:
    three = [{"name": n, "picture": ""} for n in ("Laptop", "Disk", "Cloud")]
    changes, animation = _made(three, ("Photo", "Laptop", "Disk", "", "", ""), ("Photo", "Laptop", "Cloud", "", "", ""), ("Photo", "Cloud", "Laptop", "", "", ""))
    assert changes[0] == "copy Photo > Disk" and animation.where(2)["Photo"] == ["Laptop", "Disk", "Cloud"] or animation.where(1)["Photo"] == ["Laptop", "Disk"]


def test_a_place_sends_and_does_not_walk_away() -> None:
    changes, _ = _made(PLACES, ("Memory", "Memory", "Swap", "", "data", ""), ("Swap", "Swap", "Memory", "", "", ""), ("Memory", "Memory", "Memory", "", "full", ""))
    assert changes == ["send Memory > Swap data", "send Swap > Memory Number 2", "mark Memory full"]
    # What a model lists as a place, but what only moves, is a thing
    _, animation = _made([*PLACES, {"name": "Page", "picture": "book"}], ("Page", "Swap", "Memory", "", "", ""), ("Page", "Memory", "Swap", "", "", ""), ("Page", "Swap", "Memory", "", "", ""))
    assert [p.name for p in animation.places] == ["Memory", "Swap"] and [t.name for t in animation.things] == ["Page"]
    # And a place that it forgot is added
    _, animation = _made(PLACES, ("Page", "Disk", "Memory", "", "", ""), ("Page", "Memory", "Swap", "", "", ""), ("Page", "Swap", "Disk", "", "", ""))
    assert [p.name for p in animation.places] == ["Memory", "Swap", "Disk"] and animation.places[-1].picture == "disk"


def test_pictures_and_broken_answers() -> None:
    assert scenes.picture_for("disc", "Swap") == "disk" and scenes.picture_for("", "Two letters") == "letter"
    assert scenes.picture_for("atom", "Worker Bee") == "insect" and scenes.picture_for("spaceship", "Thing") == "rocket"
    assert scenes.picture_for("no such", "Thing") == "box"
    # What a real model's animations showed: a leaf for a factory, a person for a bee, a pen for a consumer
    assert scenes.picture_for("factory", "Processing Plant") == "factory" and scenes.picture_for("atom", "Plant") == "leaf"
    assert scenes.picture_for("atom", "Bee body") == "insect" and scenes.picture_for("atom", "Body") == "user"
    assert scenes.picture_for("pen", "Consumer") == "user" and scenes.picture_for("atom", "Honeycomb") == "house"
    assert scenes.headline("Step 2", "Electrons leave the metal and go into the wire.") == "Electrons leave the metal and go…"
    assert scenes.headline("Light", "x") == "Light"
    for broken in ({}, {"places": PLACES}, {"places": "x", "steps": [1]}, {"places": PLACES[:1], "steps": _steps(*[("a", "", "", "", "", "")] * 4)}):
        assert scenes.read_moves(broken) is None


@pytest.mark.parametrize("forms", [True, False])
async def test_a_chat_answers_with_an_animation(tmp_path: Path, forms: bool) -> None:
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "global", auto_index_graph=False)
    model = _Teller(forms=forms)
    app = create_app(config, adapter_overrides={ProviderType.LM_STUDIO: model})
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        session = (await c.post("/sessions", json={"active_model_id": "m", "chat_only": True})).json()["id"]
        body = {"message": "how does virtual memory work", "animation": True}
        events = (await c.post(f"/sessions/{session}/chat", json=body)).text
        assert "Thinking up the steps: 4" in events and "event: done" in events
        # Which kind of picture fits is clear from the words, so there is one question, in its own form
        assert len(model.requests) == 1 and len(model.requests[0].messages) == 2
        if forms:
            form = model.requests[0].extra_body["response_format"]["json_schema"]["schema"]["properties"]
            assert set(form["steps"]["items"]["properties"]) == {"title", "what", "from", "to", "becomes", "note", "level", "say"}

        rows = await app.state.store.get_all_messages(session)
        answer = rows[-1].message.content
        assert [r.message.role for r in rows] == ["user", "assistant"]
        assert answer.startswith("```animation\n") and json.loads(answer.split("\n")[1])["ready"] == 4
        # The next answer reads what the animation said, and not where its boxes are
        await c.post(f"/sessions/{session}/chat", json={"message": "what was it about?"})
        said = str(model.requests[-1].messages)
        assert "[An animation was shown: Virtual memory and swap]" in said and '"places"' not in said
        # "Animate this" explains the answer before
        await c.post(f"/sessions/{session}/chat", json={"message": "animate this", "animation": True})
        assert "Keep to this text:\nIt is about memory." in model.requests[-1].messages[1]["content"]


async def test_without_a_story_the_chat_says_so(tmp_path: Path) -> None:
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "global", auto_index_graph=False)
    app = create_app(config, adapter_overrides={ProviderType.LM_STUDIO: _Teller("no")})
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        session = (await c.post("/sessions", json={"active_model_id": "m", "chat_only": True})).json()["id"]
        events = (await c.post(f"/sessions/{session}/chat", json={"message": "x y z", "animation": True})).text
        assert "I could not make an animation out of this" in events


@pytest.mark.parametrize(
    ("text", "wanted"),
    [
        ("animate how a letter gets to its address", True),
        ("can you explain photosynthesis with an animation?", True),
        ("show me an animation of the water cycle", True),
        ("make a short animation about how https works", True),
        ("animate merge sort", True),
        ("show me bubble sort 5 2 9 as an animation", True),
        ("animate this code:\na = 1\nprint(a)", True),
        # Work on a program, and talk about animations
        ("animate the menu with css", False),
        ("make an animation of a ball in python", False),
        ("write a python script that animates bubble sort", False),
        ("what is an animation?", False),
        ("i like animations of cats", False),
        ("how does virtual memory work", False),
    ],
)
def test_who_asks_plainly_gets_an_animation_without_the_button(text: str, wanted: bool) -> None:
    assert asks_for_animation(text) is wanted


@pytest.mark.parametrize("title", TOPICS)
def test_every_kind_of_topic_can_be_shown(title: str) -> None:
    """Eight topics of different kinds, as a careful model would tell them."""
    made = scenes.read_moves(told(title))
    assert made
    animation, busy = made
    assert [s.title for s in animation.steps] == [t for t, _, _ in TOPICS[title][2]] and all(s.changes for s in animation.steps)
    assert busy >= len(animation.steps) / 2 or title == "How a heater knows when to stop"
    assert len(animation.places) == len(TOPICS[title][1].split(", ")) and animation.ready == len(animation.steps)


# ---- What the runner does before it asks the model for places and things


class _Fills(_Teller):
    """Fills any kind of picture, and can be told what to answer first."""

    def __init__(self, *first: str, fail_after: int = 99) -> None:
        super().__init__()
        self.first, self.fail_after = list(first), fail_after

    async def stream_chat(self, request: ProviderRequest, cancel_event=None):
        self.requests.append(request)
        if len(self.requests) > self.fail_after:
            raise ProviderError("the server is gone")
        yield ProviderStreamChunk(content_delta=self.first.pop(0) if self.first else answer(request.messages[-1]["content"]) or "It is about memory.")


class _Web:
    def __init__(self, body: str = "") -> None:
        self.body, self.asked = body, []

    def search(self, query: str, max_results: int) -> list[dict[str, str]]:
        self.asked.append(query)
        if not self.body:
            raise OSError("no internet")
        return [{"title": "Mount Everest [facts]", "href": "https://example.org/everest", "body": "Everest is 8,849 m high."}]

    async def fetch(self, url: str) -> tuple[str, str]:
        return self.body, "text/html"


async def _talk(tmp_path: Path, model: BaseProviderAdapter, message: str, web: _Web | None = None, **more: object) -> tuple[str, str]:
    """Send one message in a new chat, and return the events and the saved answer."""
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "global", auto_index_graph=False)
    app = create_app(config, adapter_overrides={ProviderType.LM_STUDIO: model}, research_web=web)
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        session = (await c.post("/sessions", json={"active_model_id": "m", "chat_only": True, "web_enabled": web is not None})).json()["id"]
        events = (await c.post(f"/sessions/{session}/chat", json={"message": message, **more})).text
        rows = await app.state.store.get_all_messages(session)
        return events, rows[-1].message.content


def _title(answer_text: str) -> str:
    return json.loads(answer_text.split("\n")[1])["title"]


async def test_what_the_app_knows_needs_no_model(tmp_path: Path) -> None:
    model = _Fills()
    _, saved = await _talk(tmp_path, model, "animate dijkstra's algorithm")
    assert _title(saved) == "Dijkstra's shortest path" and model.requests == []
    _, saved = await _talk(tmp_path, model, "animate this code:\nx = 2\nprint(x * 3)")
    assert "It prints 6." in saved and model.requests == []
    # Without a wish for it, or with a no, it is a normal chat
    _, saved = await _talk(tmp_path, model, "animate dijkstra's algorithm", animation=False)
    assert "```animation" not in saved and model.requests


async def test_the_words_choose_the_picture_and_the_model_fills_it(tmp_path: Path) -> None:
    model = _Fills()
    events, saved = await _talk(tmp_path, model, "the history of the internet", animation=True)
    assert _title(saved) == "How the internet began" and len(model.requests) == 1
    assert "Thinking up the steps: 6" in events
    # Words that say nothing: the model is asked which picture fits
    model = _Fills('{"kind": "curve"}')
    _, saved = await _talk(tmp_path, model, "the mood of a student", animation=True)
    assert _title(saved) == "Awake and tired" and len(model.requests) == 2


async def test_wrong_sums_are_calculated_again(tmp_path: Path) -> None:
    def sums(result: int) -> str:
        return json.dumps({"title": "Sums", "steps": [{"title": "One", "line": "2 + 3 = 5", "say": "Add."}, {"title": "Two", "line": f"5 * 4 = {result}", "say": "Times."}]})

    model = _Fills(sums(25), sums(20))
    _, saved = await _talk(tmp_path, model, "calculate (2 + 3) * 4", animation=True)
    assert "5 * 4 = 20" in saved and "5 * 4 = 25" not in saved
    assert "5 * 4 = 25 is wrong, the result is 20" in model.requests[-1].messages[-1]["content"]


async def test_there_is_always_something_to_watch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A model that knows no forms and writes plain text still gives cards."""
    monkeypatch.setattr(animation_runner, "SmallJobs", partial(SmallJobs, waits=(0, 0)))
    text = "Bees fly to flowers and drink nectar.\nBack in the hive they pass it on.\nWith their wings they dry it, and it becomes honey."
    model = _Fills('{"kind": "places"}', text, text)
    _, saved = await _talk(tmp_path, model, "how do bees make honey", animation=True)
    assert "```animation" in saved and "Bees fly to flowers" in saved
    # A server that is gone is an error, as in every chat
    events, saved = await _talk(tmp_path, _Fills(fail_after=0), "virtual memory", animation=True)
    assert "event: error" in events and "the server is gone" in events


async def test_a_picture_in_which_nothing_moves_is_asked_for_again(tmp_path: Path) -> None:
    still = {**STORY, "steps": _steps(*[("Mail app", "Memory", "Memory", "", "here", "")] * 4)}
    model = _Fills(json.dumps(still), json.dumps(STORY))
    _, saved = await _talk(tmp_path, model, "how does virtual memory work", animation=True)
    assert '"do":"move"' in saved and "has to go to another place" in model.requests[1].messages[-1]["content"]


async def test_facts_come_from_the_web_when_it_is_on(tmp_path: Path) -> None:
    page = "<html><body><article><h1>Everest</h1><p>" + "Mount Everest is 8,849 metres high, and the tallest mountain in the world. " * 8 + "</p></article></body></html>"
    web, model = _Web(page), _Fills()
    events, saved = await _talk(tmp_path, model, "the tallest mountains in the world", web, animation=True)
    assert "Looking it up" in events and "8,849 metres" in model.requests[0].messages[-1]["content"]
    assert saved.endswith("Looked up: [Mount Everest facts](https://example.org/everest)")
    # Without internet, the model tells what it knows
    model = _Fills()
    _, saved = await _talk(tmp_path, model, "the tallest mountains in the world", _Web(), animation=True)
    assert "```animation" in saved and "Looked up" not in saved


def test_an_attached_file_is_what_the_animation_keeps_to(tmp_path: Path) -> None:
    file = tmp_path / "notes"
    file.write_text("Our library opens at nine.\n" + "The boiler is in the cellar.\n" * 300 + "\nThe alarm code changes every Monday.\n")
    item = Attachment(id="a", name="notes.md", kind="text", mime="text/markdown", size=9, path=str(file))
    picture = Attachment(id="b", name="a.png", kind="image", mime="image/png", size=9, path=str(file))
    assert "alarm code" in animation_runner._from_files([item, picture], "how the alarm code changes")
    assert "library opens at nine" in animation_runner._from_files([item], "this")
    assert animation_runner._from_files([picture], "this") == ""


async def test_a_chat_with_animations_stays_small(tmp_path: Path) -> None:
    """The data of a picture is long, but a model only ever reads what was said."""
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "global", auto_index_graph=False)
    model = _Fills()
    app = create_app(config, adapter_overrides={ProviderType.LM_STUDIO: model})
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        session = (await c.post("/sessions", json={"active_model_id": "m", "chat_only": True})).json()["id"]
        for question in ("animate the solar system", "animate selection sort", "animate the phases of the moon"):
            await c.post(f"/sessions/{session}/chat", json={"message": question})
        await c.post(f"/sessions/{session}/chat", json={"message": "thank you"})
        sent = str(model.requests[-1].messages)
        assert "Jupiter" in sent and '"put"' not in sent and len(sent) < 9_000
        # Also when the chat is made shorter
        done = await c.post(f"/sessions/{session}/compress")
        assert done.status_code == 200, done.text
        assert all('"put"' not in str(r.messages) for r in model.requests)
        await c.post(f"/sessions/{session}/chat", json={"message": "and now?"})
        assert '"put"' not in str(model.requests[-1].messages)
