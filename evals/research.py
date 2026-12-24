"""How right a research with a real model is.

    python -m evals.research --model ID --url http://127.0.0.1:8080 --record ~/research-web

With `--record` what the web answered is kept in that folder and used again, so that two models,
or two versions of the app, are compared on the same pages. The folder has to be outside the project.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harnass.config import HarnessConfig, ProviderType
from harnass.engine import research_checks as checks
from harnass.engine.research import CITE_RE, Research, SavedResearch
from harnass.engine.research_runner import ResearchRunner, Web
from harnass.providers import create_provider_adapter
from harnass.providers.base import BaseProviderAdapter
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools.web import WebTools, _sync_ddgs_search

QUESTIONS = Path(__file__).with_name("research_questions.json")


class LiveWeb:
    def __init__(self, folder: Path) -> None:
        config = HarnessConfig(workspace_root=folder, global_config_dir=folder)
        # Only reading of pages is used, which needs neither a project nor permissions
        self._tools = WebTools(config=config, layout=WorkspaceLayout(folder, folder), permissions=None)  # type: ignore[arg-type]

    def search(self, query: str, max_results: int) -> list[dict[str, Any]]:
        return _sync_ddgs_search(query, max_results)

    async def fetch(self, url: str) -> tuple[str, str]:
        return await self._tools.fetch_page(url)


class Recorded:
    """Answers from the folder, and asks the web only for what is not there yet."""

    def __init__(self, folder: Path, web: Web) -> None:
        self.folder, self.web = folder, web
        folder.mkdir(parents=True, exist_ok=True)

    def _file(self, kind: str, key: str) -> Path:
        return self.folder / f"{kind}-{hashlib.sha256(key.lower().encode()).hexdigest()[:16]}.json"

    def search(self, query: str, max_results: int) -> list[dict[str, Any]]:
        file = self._file("search", query)
        if not file.is_file():
            file.write_text(json.dumps(self.web.search(query, max_results)), encoding="utf-8")
        return json.loads(file.read_text(encoding="utf-8"))

    async def fetch(self, url: str) -> tuple[str, str]:
        file = self._file("page", url)
        if not file.is_file():
            file.write_text(json.dumps(await self.web.fetch(url)), encoding="utf-8")
        body, kind = json.loads(file.read_text(encoding="utf-8"))
        return body, kind


@dataclass
class Result:
    id: str
    decided: bool | None  # None if the question does not say what is right
    right: bool
    dropped: int
    unsourced: list[str]
    seconds: float
    note: str


def _said(research: Research) -> str:
    return " ".join([research.answer, *(p.text for p in research.parts if p.status == "done")])


def answered(research: Research, must: list[list[str]]) -> bool:
    """Say whether the report holds one word or number of each group."""
    # A problem counts by its result, not by the numbers on the way there
    said = research.answer if research.aim == "solve" else _said(research)
    text = CITE_RE.sub("", said).replace(",", "")
    return all(
        any(re.search(rf"(?<![\w.]){re.escape(word)}(?![\d])", text, re.IGNORECASE) for word in group)
        for group in must
    )


def unsourced_numbers(research: Research) -> list[str]:
    """Return the numbers of the report that no source has and that are not marked as the model's own."""
    sourced = " ".join(f"{f.text} {f.quote}" for p in research.parts for f in p.facts)
    texts = [p.text for p in research.parts if p.way == "web"]
    if any(p.way == "web" for p in research.parts):
        texts += [s for s in checks.sentences(research.answer) if "(not checked)" not in s]
    said = set().union(*(checks.numbers(CITE_RE.sub("", t)) for t in texts))
    return sorted(said - checks.numbers(sourced))


def right_way(research: Research, way: str | None) -> bool | None:
    if way is None:
        return None
    # What the model knows is only checked with one search, without reading a page
    read = any(p.way == "web" and p.pages for p in research.parts)
    return read if way == "web" else not read


async def run_question(
    item: dict[str, Any], *, adapter: BaseProviderAdapter, web: Web, model: str, folder: Path
) -> Result:
    layout = WorkspaceLayout(folder, folder / ".global")
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    try:
        session = await store.create_session(folder, ProviderType.OPENAI_COMPAT, model, research=True)
        saved = SavedResearch(research=Research(session_id=session.id, question=item["question"], aim=item.get("aim", "find")))
        runner = ResearchRunner(
            saved, session=session, layout=layout, store=store, adapter=adapter, web=web, cancel=asyncio.Event()
        )
        began = time.monotonic()
        async for _ in runner.run():
            pass
        research = saved.research
        return Result(
            id=item["id"],
            decided=right_way(research, item.get("way")),
            right=research.status == "done" and answered(research, item["must"]),
            dropped=sum(p.dropped for p in research.parts),
            unsourced=unsourced_numbers(research),
            seconds=time.monotonic() - began,
            note=research.note,
        )
    finally:
        await store.close()


def summary(results: Sequence[Result]) -> str:
    scored = [r.decided for r in results if r.decided is not None]
    return "\n".join(
        [
            f"Right decisions: {sum(scored)} of {len(scored)}",
            f"Right answers: {sum(r.right for r in results)} of {len(results)}",
            f"Dropped facts: {sum(r.dropped for r in results)}",
            f"Numbers without a source (must be 0): {sum(len(r.unsourced) for r in results)}",
            f"Time for each question: {sum(r.seconds for r in results) / max(1, len(results)):.0f} s",
        ]
    )


async def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", required=True)
    parser.add_argument("--url", default="http://127.0.0.1:8080", help="a server that speaks OpenAI's language")
    parser.add_argument("--record", type=Path, help="keep what the web answers in this folder")
    parser.add_argument("--only", help="ids or kinds, with commas")
    options = parser.parse_args(arguments)
    project = QUESTIONS.parent.parent
    if options.record and options.record.expanduser().resolve().is_relative_to(project):
        parser.error("The folder of --record has to be outside the project.")

    items = json.loads(QUESTIONS.read_text(encoding="utf-8"))
    if options.only:
        wanted = set(options.only.split(","))
        items = [i for i in items if {i["id"], i["kind"]} & wanted]
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        config = HarnessConfig(workspace_root=folder, global_config_dir=folder, custom_url=options.url)
        adapter = create_provider_adapter(ProviderType.OPENAI_COMPAT, config)
        web: Web = LiveWeb(folder)
        if options.record:
            web = Recorded(options.record.expanduser(), web)
        results = []
        for item in items:
            result = await run_question(item, adapter=adapter, web=web, model=options.model, folder=folder)
            results.append(result)
            way = {None: "-", True: "ok", False: "WRONG"}[result.decided]
            print(
                f"{result.id:<16} way {way:<5} answer {'ok' if result.right else 'WRONG':<5} "
                f"dropped {result.dropped}  unsourced {result.unsourced or 0}  {result.seconds:.0f} s  {result.note}",
                flush=True,
            )
        print("\n" + summary(results))


if __name__ == "__main__":
    asyncio.run(main())
