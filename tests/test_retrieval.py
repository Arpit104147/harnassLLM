"""The one search over the code: what it finds, what it leaves out, and the explore without a model."""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.engine import explore, memory, retrieval
from harnass.engine.agent_policy import WARNING_TEXT, WARNING_TITLE, change_settings
from harnass.engine.explore import ExploreResult, explores_with_model, run_explore
from harnass.engine.retrieval import CodeIndex, RetrievalHit, choose, code_note, lsp_places
from harnass.models import LoadedModelInfo, SessionInfo, ToolCall, ToolExecutionResult
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.storage import SessionStore
from harnass.tools import lsp
from harnass.tools.graph import GraphBuildResult, GraphManager
from harnass.tools.lsp import LspSymbol
from tests.fakes import fake_lsp


CART = '''"""The cart of a shop."""


class Cart:
    def __init__(self):
        self.items = []

    def add(self, price):
        self.items.append(price)

    def total(self):
        return sum(self.items)


def apply_discount(price, rate):
    """Take a share off a price."""
    return price * (1 - rate)
'''
SHOP = '''from app.cart import Cart, apply_discount


def checkout(prices):
    cart = Cart()
    for price in prices:
        cart.add(apply_discount(price, 0.1))
    return cart.total()
'''
FORMAT = '''export function formatPrice(value) {
  return value.toFixed(2) + " EUR";
}
'''
VIEW = '''import { formatPrice } from "./format.js";

export function renderTotal(total) {
  return "<b>" + formatPrice(total) + "</b>";
}
'''
TEST_CART = '''from app.cart import Cart


def test_total():
    cart = Cart()
    cart.add(2)
    assert cart.total() == 2
'''


def _repo(root: Path) -> Path:
    files = {
        "app/__init__.py": "",
        "app/cart.py": CART,
        "app/shop.py": SHOP,
        "web/format.js": FORMAT,
        "web/view.js": VIEW,
        "tests/test_cart.py": TEST_CART,
        # Not part of the project's own code, or secret
        "node_modules/lib/index.js": "export function formatPrice() { return 'theirs'; }\n",
        "build_out/gen.py": "def apply_discount():\n    return 'generated'\n",
        ".gitignore": "build_out/\n",
        ".env": "SECRET_TOKEN=supersecret\n",
    }
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


@pytest.fixture(autouse=True)
def time_enough(monkeypatch: pytest.MonkeyPatch) -> None:
    """A message waits only a moment for the index. How long a busy machine takes is not what is tested here."""
    monkeypatch.setattr(retrieval, "_NOTE_WAIT_S", 20.0)
    monkeypatch.setattr(retrieval, "_NOTE_SECONDS", 30.0)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return _repo(tmp_path / "repo")


def _config(root: Path, **extra: object) -> HarnessConfig:
    return HarnessConfig(workspace_root=root, global_config_dir=root.parent / "settings", **extra)


def _index(root: Path, **extra: object) -> CodeIndex:
    return CodeIndex(root, _config(root, **extra))


def test_the_place_that_is_asked_for_comes_first(repo: Path) -> None:
    index = _index(repo)
    first = index.update()
    assert sorted(first.indexed) == ["app/__init__.py", "app/cart.py", "app/shop.py", "tests/test_cart.py", "web/format.js", "web/view.js"]
    assert (repo / ".harness" / retrieval.INDEX_NAME).is_file()

    hits = index.retrieve("Where is apply_discount defined?", max_tokens=2_000)
    assert (hits[0].path, hits[0].symbol) == ("app/cart.py", "apply_discount")
    assert hits[0].ref == "app/cart.py:15-17 apply_discount"
    assert {"bm25", "symbol"} <= set(hits[0].sources)

    hits = index.retrieve("change formatPrice to show two places", max_tokens=2_000)
    assert (hits[0].path, hits[0].symbol) == ("web/format.js", "formatPrice")
    hits = index.retrieve("the method that sums the cart", max_tokens=2_000)
    assert "app/cart.py" in [h.path for h in hits[:2]]
    assert any(h.symbol == "Cart.total" for h in hits[:3])
    # By its file name too
    assert index.retrieve("what does view.js do", max_tokens=2_000)[0].path == "web/view.js"

    every = [h.path for q in ("apply_discount", "formatPrice", "SECRET_TOKEN supersecret") for h in index.retrieve(q, max_tokens=5_000)]
    assert not any(p.startswith(("node_modules/", "build_out/")) or p == ".env" for p in every)


def test_only_changed_files_are_read_again(repo: Path) -> None:
    index = _index(repo)
    index.update()
    assert index.update().indexed == []

    cart = repo / "app" / "cart.py"
    cart.write_text(CART + "\n\ndef refund_order(order):\n    return -order\n", encoding="utf-8")
    again = index.update()
    assert (again.indexed, again.removed) == (["app/cart.py"], [])
    assert index.retrieve("refund_order", max_tokens=1_000)[0].ref == "app/cart.py:20-21 refund_order"

    # The same text with a new time: the hash says that nothing changed
    os.utime(cart, (cart.stat().st_atime, cart.stat().st_mtime + 5))
    assert index.update().indexed == []

    (repo / "web" / "format.js").unlink()
    gone = index.update()
    assert gone.removed == ["web/format.js"]
    assert all(h.path != "web/format.js" for h in index.retrieve("formatPrice", max_tokens=1_000))

    # A new index on the same project starts from the file
    assert CodeIndex(repo, _config(repo)).update().indexed == []


def test_a_place_is_named_once_and_the_budget_holds(repo: Path) -> None:
    same = [
        RetrievalHit("a.py", 10, 20, "run", 2.0, ["bm25"], 50),
        RetrievalHit("a.py", 10, 20, "run", 1.5, ["graph"], 50),
        RetrievalHit("a.py", 15, 18, "", 1.0, ["memory"], 10),
        RetrievalHit("b.py", 1, 5, "go", 1.2, ["symbol"], 30),
    ]
    merged = choose(same, 1_000)
    assert [h.ref for h in merged] == ["a.py:10-20 run", "b.py:1-5 go"]
    assert merged[0].sources == ["bm25", "graph", "memory"]
    # What does not fit is left out, also when a smaller one after it fits
    assert [h.path for h in choose(same, 40)] == ["b.py"]
    assert choose(same, 0) == []

    index = _index(repo)
    index.register_source("memory", lambda query, limit: [RetrievalHit("app/cart.py", 15, 16, "", 3.0, [], 5)])
    hits = index.retrieve("apply_discount", max_tokens=2_000)
    assert [h.ref for h in hits].count("app/cart.py:15-17 apply_discount") == 1
    assert "memory" in next(h for h in hits if h.symbol == "apply_discount").sources
    assert not any(h.ref.startswith("app/cart.py:15-16") for h in hits)
    for budget in (5, 30, 80, 400):
        assert sum(h.tokens for h in index.retrieve("cart total price discount", max_tokens=budget)) <= budget


async def test_sources_that_wait_and_a_source_that_breaks(repo: Path) -> None:
    index = _index(repo)

    async def remembered(query: str, limit: int) -> list[RetrievalHit]:
        return [RetrievalHit("memory:7", 1, 1, "the user prefers EUR", 4.0, [], 8)]

    def broken(query: str, limit: int) -> list[RetrievalHit]:
        raise RuntimeError("gone")

    index.register_source("memory", remembered)
    index.register_source("broken", broken)
    found = await index.aretrieve("formatPrice", max_tokens=2_000)
    assert "memory:7" in [h.path for h in found]
    # The search that cannot wait leaves it out, and does not leave a coroutine behind
    assert "memory:7" not in [h.path for h in index.retrieve("formatPrice", max_tokens=2_000)]


def test_affected_by_follows_imports_and_finds_tests(repo: Path) -> None:
    index = _index(repo)
    assert index.affected_by(["app/cart.py"]) == ["app/shop.py", "tests/test_cart.py"]
    assert index.affected_by([str(repo / "web" / "format.js")]) == ["web/view.js"]
    assert index.affected_by(["web/view.js"]) == []
    # Hits in changed files and in those that use them count more
    hits = index.retrieve("price", max_tokens=5_000, changed=["web/format.js"])
    assert hits[0].path == "web/format.js" and "changed" in hits[0].sources


async def test_the_map_of_the_project_is_one_of_the_sources(repo: Path) -> None:
    config = _config(repo)
    graph = GraphManager(config)
    built = await graph.ensure_graph(repo)
    if not built.ok:
        pytest.skip(f"no map here: {built.message}")
    index = CodeIndex(repo, config, graph_manager=graph)
    hits = index.retrieve("checkout", max_tokens=5_000)
    assert hits[0].ref == "app/shop.py:4-8 checkout"
    assert "graph" in hits[0].sources
    assert "app/shop.py" in index.affected_by(["app/cart.py"])


async def test_a_language_server_adds_places_when_there_is_one(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[str, int, int]] = []

    class FakeServers:
        names: list[LspSymbol] = []

        async def symbols(self, path: Path) -> list[LspSymbol]:
            return self.names

        async def references(self, path: Path, line: int, col: int) -> list[dict]:
            asked.append((path.name, line, col))
            return [{"uri": (repo / "app" / "shop.py").as_uri(), "range": {"start": {"line": 6, "character": 17}}}]

    monkeypatch.setattr(retrieval, "lsp_for", lambda root, config: FakeServers())
    hits = await _index(repo).aretrieve("apply_discount", max_tokens=5_000)
    assert asked == [("cart.py", 15, 5)]  # counted from 1: the letter where the name begins, not the space before it
    assert "lsp" in next(h for h in hits if h.path == "app/shop.py").sources
    # A decorator and a comment come before the name. The server knows the place, or else the text does
    rates = "import functools\n\n\n# load_rates is slow\n@functools.cache\ndef load_rates():\n    return {}\n"
    (repo / "app" / "rates.py").write_text(rates, encoding="utf-8")
    await _index(repo).aretrieve("load_rates", max_tokens=5_000)
    monkeypatch.setattr(FakeServers, "names", [LspSymbol("load_rates", "function", "app/rates.py", 5, 7, "", 6, 5)])
    await _index(repo).aretrieve("load_rates", max_tokens=5_000)
    assert asked[1:] == [("rates.py", 6, 5)] * 2
    # The places behind a question do without it, because it would hold up every message
    assert await code_note(repo, _config(repo), "Make apply_discount round to cents") and len(asked) == 3
    # Without a language server the search goes on as before
    monkeypatch.undo()
    assert (await _index(repo).aretrieve("apply_discount", max_tokens=5_000))[0].symbol == "apply_discount"
    assert lsp_places([{"path": str(repo / "a.py"), "line": 3}, {"nothing": 1}], repo.resolve()) == [("a.py", 3)]
    at = {"range": {"start": {"line": 1, "character": 0}}}
    named = [{"uri": (repo.resolve() / "my shop.py").as_uri(), **at}, {"uri": "untitled:Untitled-1", **at}]
    assert lsp_places(named, repo.resolve()) == [("my shop.py", 2)]


async def test_the_search_and_the_map_tool_reach_an_installed_server(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With the real layer in between, and a program that says for each question which place it was asked about."""
    log = repo.parent / "log.txt"
    monkeypatch.setenv("FAKE_LSP_LOG", str(log))
    monkeypatch.delenv(lsp.OFF_ENV, raising=False)
    monkeypatch.setattr(lsp, "SERVERS", {"python": ((sys.executable, fake_lsp.__file__),)})
    lsp.forget_installed()
    (repo / "app" / "use.py").write_text("import json\n\nprint(json.loads('1'))\n", encoding="utf-8")
    config, graph = _config(repo), GraphManager(_config(repo))
    try:
        hits = await _index(repo).aretrieve("apply_discount", max_tokens=5_000)
        assert "textDocument/references" in log.read_text("utf-8").splitlines()
        assert any("lsp" in h.sources for h in hits)

        async def no_map(root: Path, **_: object) -> GraphBuildResult:
            return GraphBuildResult(ok=False, status="skipped", message="No map here.")

        monkeypatch.setattr(graph, "ensure_graph", no_map)

        async def ask(name: str) -> ToolExecutionResult:
            call = ToolCall(id="m", name="map", arguments={"query": name})
            return await graph.graph_query(_session(repo, ProviderType.LM_STUDIO), call)

        said = await ask("apply_discount()")
        assert said.ok and said.output.splitlines() == [
            "Language server: `apply_discount` is defined in app/cart.py:15", "at 14:4", "Used at app/cart.py:1, app/cart.py:6 (Cart.__init__)",
        ]  # fmt: skip
        # A name that is defined nowhere here: a place that uses it leads to where it is
        assert "`loads` is defined in app/use.py:1\nat 2:11" in (await ask("json.loads")).output
        # Nothing about a question of several words, and nothing without a server
        assert not (await ask("the cart of the shop")).ok
        monkeypatch.setenv(lsp.OFF_ENV, "off")
        assert not (await ask("apply_discount")).ok
        assert config.lsp_enabled
    finally:
        await lsp.shutdown_all()
        lsp.forget_installed()


def test_a_setting_that_is_gone_does_not_keep_the_app_from_starting(tmp_path: Path) -> None:
    """Nothing could use `retrieval_embeddings`, so it is gone. A file that has it still loads."""
    assert not hasattr(HarnessConfig(), "retrieval_embeddings")
    (tmp_path / "settings.json").write_text('{"retrieval_embeddings": true, "retrieval_context": false}', encoding="utf-8")
    config = HarnessConfig.load_with_user_settings(workspace_root=tmp_path, global_config_dir=tmp_path)
    assert config.retrieval_context is False
    config.save_user_settings()


async def test_the_best_place_is_never_left_out_because_it_is_long(repo: Path) -> None:
    body = "".join(f"    total = total + price_{n} * rate_{n}  # step {n} of the long sum\n" for n in range(100))
    (repo / "app" / "long.py").write_text(f"def add_everything(total):\n{body}    return total\n", encoding="utf-8")
    res = await _explores(repo, "What does add_everything do?")
    assert "app/long.py:1-102 add_everything" in res.output and "   1| def add_everything(total):" in res.output
    assert "... to line 102" in res.output
    note = await code_note(repo, _config(repo), "Make add_everything faster")
    assert "- app/long.py:1-102 add_everything" in note
    # Only what is shown of a place counts
    long = [RetrievalHit("a.py", 1, 100, "a", 2.0, [], 1_000), RetrievalHit("b.py", 1, 100, "b", 1.9, [], 1_000)]
    assert [h.path for h in choose(long, 700, shown_lines=30)] == ["a.py", "b.py"]
    assert [h.path for h in choose(long, 100, shown_lines=30)] == ["a.py"]
    assert choose(long, 700) == []


async def test_a_link_out_of_the_project_is_not_followed(repo: Path) -> None:
    private = repo.parent / "private" / "notes.txt"
    private.parent.mkdir()
    private.write_text("def charge_card():\n    'MY PRIVATE NOTE'\n", encoding="utf-8")
    try:
        (repo / "link.py").symlink_to(private)
        (repo / "inside.py").symlink_to(repo / "app" / "cart.py")
    except OSError:
        pytest.skip("no links here")
    listed = retrieval.list_code_files(repo.resolve(), 100)
    assert "link.py" not in listed and "inside.py" in listed
    assert "PRIVATE" not in (await _explores(repo, "Where is charge_card?")).output
    # Also when a source names such a file itself
    index = retrieval.code_index(repo, _config(repo))
    index.register_source("other", lambda query, limit: [RetrievalHit("link.py", 1, 2, "", 9.0), RetrievalHit("../private/notes.txt", 1, 2, "", 8.0)])
    assert "PRIVATE" not in (await _explores(repo, "Where is charge_card?")).output


async def test_who_uses_a_file_is_found_quickly_and_beside_the_others(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Once(set):
        def __iter__(self) -> Iterator[str]:
            raise AssertionError("every import went through all files, which took 14 s in a big project")

    files = {"app/__init__.py", "app/cart.py", "app/shop.py"}
    by_tail = retrieval._by_tail(files)
    assert retrieval._resolve_import("app.cart", "app/shop.py", Once(files), by_tail) == ["app/cart.py"]

    (repo / "many.py").write_text("".join(f"import thing_{n}\n" for n in range(2_000)), encoding="utf-8")
    index = _index(repo)
    index.update()
    looked, free = [], []

    def slowly(*_: object) -> list[str]:
        looked.append(1)
        if len(looked) == 1:  # another chat gets the index meanwhile
            other = threading.Thread(target=lambda: free.append(index._lock.acquire(blocking=False)) or index._lock.release())
            other.start()
            other.join()
        time.sleep(0.0002)
        return []

    monkeypatch.setattr(retrieval, "_resolve_import", slowly)
    index.affected_by(["app/cart.py"], seconds=0.01)
    assert free == [True] and 0 < len(looked) <= 500
    looked.clear()
    index.affected_by(["app/cart.py"])
    assert len(looked) >= 2_000

    # Explore goes on without it when that takes too long
    monkeypatch.setattr(explore, "_USERS_SECONDS", 0.05)
    monkeypatch.setattr(CodeIndex, "affected_by", lambda self, paths, seconds=0.0: time.sleep(0.5) or ["app/shop.py"])
    res = await _explores(repo, "Where is apply_discount used?")
    assert res.ok and "apply_discount" in res.output and "Used by" not in res.output


async def test_a_memory_leads_to_the_function_it_is_about(repo: Path) -> None:
    """From the store, over the start of a message, to what Explore shows."""
    store = SessionStore(repo.parent / "db" / "harnass.db")
    await store.initialize()
    root = repo.resolve()
    text = "Refunds go through `apply_discount` in app/cart.py with a negative rate"
    try:
        assert await memory.remember_in_project(store, root, category="decision", content=text)
        await memory.relevant_memories(store, [f"project:{root}"], "how do refunds work")
    finally:
        await store.close()
    index = retrieval.code_index(repo, _config(repo))
    hits = await index.aretrieve("how do refunds work", max_tokens=2_000)
    assert ("app/cart.py:15-17 apply_discount", ["memory"]) in [(h.ref, h.sources) for h in hits]
    assert "  15| def apply_discount(price, rate):" in (await _explores(repo, "how do refunds work")).output


async def test_a_folder_of_generated_files_hides_nothing_and_what_is_left_out_is_said(repo: Path) -> None:
    pages = repo / "docs_site" / "gen"
    pages.mkdir(parents=True)
    for n in range(40):
        (pages / f"page_{n}.js").write_text(f"export const page{n} = {n}\n", encoding="utf-8")
    old = time.time() - 9_000
    for n in range(39):
        os.utime(pages / f"page_{n}.js", (old, old))
    index = _index(repo, graph_max_code_files=12)
    done = index.update()
    assert (done.total, done.left_out, done.complete) == (46, 34, True)
    assert index.retrieve("Where is formatPrice?", max_tokens=2_000)[0].path == "web/format.js"  # behind docs_site in the alphabet
    listed = retrieval.list_code_files(repo.resolve(), 12)
    assert "docs_site/gen/page_39.js" in listed  # the one that changed last
    said = (await _explores(repo, "Where is formatPrice?", graph_max_code_files=12)).output
    assert "Only 12 of 46 code files were looked at, so something can be missing here. `search` looks at all" in said
    retrieval.code_index(repo, _config(repo))._last_update = 0.0  # as if some time had passed
    assert "code files were looked at" not in (await _explores(repo, "Where is formatPrice?")).output


async def test_the_note_behind_a_question_names_only_named_places(repo: Path) -> None:
    config = _config(repo)
    note = await code_note(repo, config, "Make apply_discount round to cents")
    assert note.splitlines() == [retrieval.CODE_HEAD, "- app/cart.py:15-17 apply_discount"]
    assert await code_note(repo, config, "hello, how are you?") == ""
    for question in (
        "what does Cart.total do", "is cart.total right?", "look at `total` please", "the total function is slow", "is total() right",
    ):  # fmt: skip
        assert "Cart.total" in await code_note(repo, config, question), question
    assert "Cart" in (await code_note(repo, config, "why has the Cart no limit")).splitlines()[1]
    assert "web/view.js" in await code_note(repo, config, "clean up view.js")
    (repo / "web" / "my-view.js").write_text("export const wide = 1;\n", encoding="utf-8")
    retrieval.code_index(repo, config)._last_update = 0.0
    assert (await code_note(repo, config, "clean up my-view.js")).splitlines()[1:] == ["- web/my-view.js:1-1"]
    assert "checkout" in await code_note(repo, config, "please make the checkout faster than now")  # a long word, one function
    assert await code_note(repo, _config(repo, retrieval_context=False), "Make apply_discount round") == ""
    assert retrieval.estimate_tokens(note) < 60


async def test_everyday_messages_get_no_places(repo: Path) -> None:
    code = "\n\n".join(f"def {name}():\n    pass" for name in ("continue_download", "add", "_capital", "publish", "commit", "app", "result"))
    (repo / "app" / "words.py").write_text(f"{code}\n", encoding="utf-8")
    (repo / "app" / "more.py").write_text("def publish():\n    pass\n", encoding="utf-8")
    config = _config(repo)
    for message in (
        "please continue", "ok do it", "yes, go on", "run the tests again and tell me the result", "commit this", "undo that",
        "what is the capital of France?", "is this safe to publish?", "add a README", "Add the total of the cart", "e.g. like this.",
        "the shop is empty", "translate the page to Hindi", "Checkout",
    ):  # fmt: skip
        assert await code_note(repo, config, message) == "", message


def test_comments_belong_to_the_function_below_them(repo: Path) -> None:
    text = (
        "class Store:\n    def __init__(self):\n        self.kept = {}\n\n    # ---- reading\n\n    def fetch(self, key):\n"
        "        return self.kept[key]\n\n    # ---- writing\n    # and a second line\n    @property\n"
        "    def size(self):\n        return len(self.kept)\n\n    limit = 3\n\n\n# the end\n"
    )
    pieces = retrieval._chunks(retrieval.PurePosixPath("store.py"), text)
    assert pieces == [
        (1, 1, "Store"), (2, 3, "Store.__init__"), (5, 8, "Store.fetch"), (10, 14, "Store.size"), (15, 16, "Store"), (17, 19, ""),
    ]  # fmt: skip
    (repo / "app" / "store.py").write_text(text, encoding="utf-8")
    index = _index(repo)
    hits = index.retrieve("Store", max_tokens=5_000)
    assert [h.start_line for h in hits if h.symbol == "Store" and "symbol" in h.sources] == [1]  # the class is named once
    js = "// one\nfunction a() {\n  return 1;\n}\n\n/**\n * Two.\n */\nfunction b() {\n  return 2;\n}\n"
    assert retrieval._chunks(retrieval.PurePosixPath("a.js"), js) == [(1, 4, "a"), (6, 11, "b")]


def test_links_only_to_what_is_really_meant(repo: Path) -> None:
    for name, text in {
        "app/json.py": "X = 1\n", "app/log.py": "L = 1\n", "app/a.py": "A = 1\n", "lib/tool.py": "import json\nimport log\n",
        "tests/test_blog.py": "import re\n", "tests/test_catalog.py": "import re\n", "tests/test_log.py": "import re\n",
        "backend/pack/__init__.py": "", "backend/pack/core.py": "C = 1\n", "backend/pack/user.py": "from pack.core import C\n",
        "one/util.py": "U = 1\n", "two/util.py": "U = 2\n", "two/main.py": "import util\n",
    }.items():  # fmt: skip
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    index = _index(repo)
    assert index.affected_by(["app/json.py"]) == []  # `import json` means Python's own
    assert index.affected_by(["app/log.py"]) == ["tests/test_log.py"]  # not test_blog.py, and `import log` is not app.log
    assert index.affected_by(["app/a.py"]) == []
    assert index.affected_by(["backend/pack/core.py"]) == ["backend/pack/user.py"]
    assert (index.affected_by(["one/util.py"]), index.affected_by(["two/util.py"])) == ([], ["two/main.py"])


def test_one_odd_file_does_not_switch_the_search_off(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    index = _index(repo)
    read = CodeIndex._look_at

    def breaks(self: CodeIndex, rel: str, known: object) -> str:
        if rel == "app/shop.py":
            raise RecursionError("too deep")
        return read(self, rel, known)

    monkeypatch.setattr(CodeIndex, "_look_at", breaks)
    assert index.retrieve("apply_discount", max_tokens=2_000)[0].path == "app/cart.py"
    monkeypatch.undo()
    try:
        with open(os.path.join(os.fsencode(repo), b"caf\xe9.py"), "w") as file:
            file.write("x = 1\n")
    except (OSError, UnicodeError):
        return  # Windows and macOS have no such names
    assert _index(repo).retrieve("apply_discount", max_tokens=2_000)[0].path == "app/cart.py"
    os.mkfifo(repo / "pipe.py")  # reading it would never end
    looking = threading.Thread(target=_index(repo).update, daemon=True)
    looking.start()
    looking.join(20)
    assert not looking.is_alive()


async def _explores(root: Path, question: str, **settings: object) -> ExploreResult:
    config = _config(root, **settings)
    return await run_explore(
        _CountingAdapter(), _session(root, ProviderType.LM_STUDIO), question=question, fs_tools=None,  # type: ignore[arg-type]
        graph_manager=GraphManager(config), has_map=False, config=config,
    )  # fmt: skip


class _CountingAdapter(BaseProviderAdapter):
    def __init__(self) -> None:
        self.requests: list[ProviderRequest] = []

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return True

    async def stream_chat(
        self, request: ProviderRequest, cancel_event: asyncio.Event | None = None
    ) -> AsyncIterator[ProviderStreamChunk]:
        self.requests.append(request)
        yield ProviderStreamChunk(content_delta="Done.", prompt_tokens=10, completion_tokens=1, finish_reason="stop")


def _session(root: Path, provider: ProviderType, model: str = "qwen") -> SessionInfo:
    return SessionInfo(id="s1", workspace_root=str(root), title="t", provider=provider, active_model_id=model)


def test_which_models_explore_with_a_model(tmp_path: Path) -> None:
    config = _config(tmp_path)
    assert not explores_with_model(config, _session(tmp_path, ProviderType.LM_STUDIO))
    assert not explores_with_model(config, _session(tmp_path, ProviderType.LLAMA_CPP))
    assert not explores_with_model(config, _session(tmp_path, ProviderType.UNSLOTH_STUDIO))
    assert not explores_with_model(config, _session(tmp_path, ProviderType.OPENAI_COMPAT))  # 127.0.0.1
    assert not explores_with_model(_config(tmp_path, custom_url="http://192.168.1.20:1234/v1"), _session(tmp_path, ProviderType.OPENAI_COMPAT))
    # 0.9.4 phase 11: a model asks a helper model only at a cloud service, with Multi-Agent Mode on and confirmed
    assert not explores_with_model(_config(tmp_path, custom_url="https://api.example.com/v1"), _session(tmp_path, ProviderType.OPENAI_COMPAT))
    cloud = _session(tmp_path, ProviderType.OPENAI_COMPAT, "cloud/openrouter/some-model")
    assert not explores_with_model(config, cloud)
    on = _config(tmp_path)
    change_settings(on, source="ui", enabled=True, confirmation=f"{WARNING_TITLE} {WARNING_TEXT}")
    assert explores_with_model(on, cloud)
    assert not explores_with_model(on, _session(tmp_path, ProviderType.LM_STUDIO))


@pytest.mark.parametrize("provider", [ProviderType.LM_STUDIO, ProviderType.OPENAI_COMPAT])
async def test_a_local_model_explores_without_a_model_call(repo: Path, provider: ProviderType) -> None:
    config = _config(repo)
    adapter = _CountingAdapter()
    steps: list[dict] = []
    res = await run_explore(
        adapter, _session(repo, provider), question="Where is apply_discount used?", fs_tools=None,  # type: ignore[arg-type]
        graph_manager=GraphManager(config), has_map=False, config=config, call_id="e1", on_step=steps.append,
    )  # fmt: skip
    assert adapter.requests == []
    assert res.ok and (res.prompt_tokens, res.completion_tokens) == (0, 0)
    assert res.output.startswith("[Explore: ")
    assert "app/cart.py:15-17 apply_discount" in res.output
    assert "  15| def apply_discount(price, rate):" in res.output
    assert "app/shop.py" in res.output
    assert "supersecret" not in res.output
    assert len(res.output) <= 3_000
    assert (steps[0]["done"], steps[-1]["done"], steps[-1]["prompt_tokens"]) == (False, True, 0)

    scoped = await run_explore(
        adapter, _session(repo, provider), question="formatPrice", scope_path="web", fs_tools=None,  # type: ignore[arg-type]
        graph_manager=GraphManager(config), has_map=False, config=config,
    )  # fmt: skip
    assert "web/format.js" in scoped.output and "app/" not in scoped.output.split("Used by")[0]
    # Better places outside the folder take no room from those in it
    (repo / "web" / "note.py").write_text("def page(cart):\n    return cart\n", encoding="utf-8")
    for n in range(12):
        (repo / "app" / f"part_{n}.py").write_text("def total(cart):\n    return sum(cart) + total(cart)\n", encoding="utf-8")
    inside = await _index(repo).aretrieve("total cart", max_tokens=700, keep=lambda found: explore._in_scope(found, "web"))
    assert "web/note.py" in [h.path for h in inside] and all(h.path.startswith("web/") for h in inside)
    assert adapter.requests == []


async def test_a_code_question_carries_the_places_behind_it(repo: Path) -> None:
    from unittest.mock import patch

    from harnass import cli

    args = cli._build_parser().parse_args([
        "run", "--workspace", str(repo), "--prompt", "Make apply_discount round to cents", "--full-access", "--no-graph",
        "--model", "demo", "--base-url", "http://127.0.0.1:8000/v1", "--quiet", "--no-test-after-answer",
    ])  # fmt: skip
    adapter = _CountingAdapter()
    with patch("harnass.cli.create_provider_adapter", return_value=adapter):
        await cli._cmd_run(args, _config(repo))
    first = adapter.requests[0].messages
    asked = next(m for m in reversed(first) if m["role"] == "user")
    text = asked["content"] if isinstance(asked["content"], str) else str(asked["content"])
    assert "- app/cart.py:15-17 apply_discount" in text
    # Behind the question, and never in the part of the prompt that stays the same
    assert text.index("Make apply_discount") < text.index(retrieval.CODE_HEAD)
    assert all(retrieval.CODE_HEAD not in str(m["content"]) for m in first if m["role"] == "system")


def test_files_that_git_ignores_are_left_out(repo: Path) -> None:
    import shutil
    import subprocess

    if shutil.which("git") is None:
        pytest.skip("no git here")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "notes_ignored").mkdir()
    (repo / "notes_ignored" / "draft.py").write_text("def apply_discount():\n    pass\n", encoding="utf-8")
    (repo / ".gitignore").write_text("build_out/\nnotes_ignored/\n", encoding="utf-8")
    listed = retrieval.list_code_files(repo, 100)
    assert "app/cart.py" in listed and "web/view.js" in listed
    assert not any(p.startswith(("build_out/", "notes_ignored/", "node_modules/", ".harness/")) for p in listed)
    assert ".env" not in listed
