"""PDF, Word and LibreOffice files in a chat: reading them, and giving the model what it needs."""

import io
import zipfile
from pathlib import Path

import pytest
from pypdf import PdfWriter

from harnass.engine import doc_text
from harnass.tools import documents
from tests.fakes.pdf import FACTS, handbook, make_pdf
from tests.test_chat_features import PNG, _App


def _zip(files: dict[str, str | bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as packed:
        for name, body in files.items():
            packed.writestr(name, body)
    return out.getvalue()


_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _p(text: str, style: str = "", more: str = "") -> str:
    props = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else more
    return f"<w:p>{props}<w:r><w:t>{text}</w:t></w:r></w:p>"


def _docx(body: str) -> bytes:
    styles = f'<w:styles {_W}><w:style w:styleId="berschrift1"><w:name w:val="heading 1"/></w:style></w:styles>'
    return _zip(
        {"word/document.xml": f"<w:document {_W}><w:body>{body}</w:body></w:document>", "word/styles.xml": styles}
    )


_PLAN = _docx(
    _p("Kosten", "berschrift1")
    + _p("Die Müller GmbH zahlt 40 Euro.")
    + _p("first item", more="<w:pPr><w:numPr/></w:pPr>")
    + "<w:tbl><w:tr><w:tc>" + _p("Raum") + "</w:tc><w:tc>" + _p("Preis") + "</w:tc></w:tr></w:tbl>"
    + _p("Termine", "berschrift1")
    + _p("बैठक सोमवार को होगी।")
)

_ODT = _zip(
    {
        "mimetype": "application/vnd.oasis.opendocument.text",
        "content.xml": (
            '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
            'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
            'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"><office:body><office:text>'
            '<text:h text:outline-level="1">Trip</text:h><text:p>We leave<text:s text:c="2"/>on <text:span>Friday</text:span>.</text:p>'
            "<text:list><text:list-item><text:p>boots</text:p></text:list-item></text:list>"
            "<table:table><table:table-row><table:table-cell><text:p>Ort</text:p></table:table-cell>"
            "<table:table-cell><text:p>Köln</text:p></table:table-cell></table:table-row></table:table>"
            "</office:text></office:body></office:document-content>"
        ),
    }
)


async def _read(tmp_path: Path, raw: bytes, name: str) -> dict:
    file = tmp_path / name
    file.write_bytes(raw)
    kind = documents.kind_of(raw, name)
    assert kind
    return await documents.read(file, kind)


async def _problem(tmp_path: Path, raw: bytes, name: str) -> str:
    with pytest.raises(documents.DocumentProblem) as caught:
        await _read(tmp_path, raw, name)
    return str(caught.value)


async def test_a_pdf_is_read_page_by_page_also_with_umlauts_and_hindi(tmp_path: Path) -> None:
    raw = make_pdf(["Opening hours\nDie Tür öffnet früh.", "शुल्क\nसदस्यता शुल्क पचास रुपये है।"])
    doc = await _read(tmp_path, raw, "hours.pdf")
    assert doc["unit"] == "page" and doc["pages"] == 2
    assert "Die Tür öffnet früh." in doc["blocks"][0][1]
    assert "सदस्यता शुल्क पचास रुपये है।" in doc["blocks"][1][1]
    assert doc["headings"] == ["Opening hours", "शुल्क"]


async def test_a_word_file_has_headings_lists_and_tables(tmp_path: Path) -> None:
    doc = await _read(tmp_path, _PLAN, "plan.docx")
    assert doc["unit"] == "section" and doc["headings"] == ["Kosten", "Termine"]
    [first, second] = doc["blocks"]
    assert first == ["Kosten", "Kosten\nDie Müller GmbH zahlt 40 Euro.\n- first item\nRaum | Preis"]
    assert "बैठक सोमवार को होगी।" in second[1]


async def test_a_libreoffice_file_is_read(tmp_path: Path) -> None:
    doc = await _read(tmp_path, _ODT, "trip.odt")
    assert doc["blocks"] == [["Trip", "Trip\nWe leave  on Friday.\n- boots\nOrt | Köln"]]


async def test_what_cannot_be_read_gets_one_plain_sentence(tmp_path: Path) -> None:
    writer = PdfWriter(clone_from=io.BytesIO(make_pdf(["secret words on a page"])))
    writer.encrypt("pass", algorithm="RC4-128")
    locked = io.BytesIO()
    writer.write(locked)
    assert await _problem(tmp_path, locked.getvalue(), "a.pdf") == documents.LOCKED
    assert await _problem(tmp_path, make_pdf(["x", "x"], scanned=True), "scan.pdf") == documents.SCANNED
    assert await _problem(tmp_path, make_pdf([""]), "empty.pdf") == documents.NO_WORDS
    assert await _problem(tmp_path, b"%PDF-1.7\n" + b"\x01junk" * 100, "b.pdf") == documents.BROKEN
    assert await _problem(tmp_path, b"PK\x03\x04 not a zip", "c.docx") == documents.BROKEN
    assert await _problem(tmp_path, b"\xd0\xcf\x11\xe0rest", "d.docx") == documents.LOCKED
    assert await _problem(tmp_path, b"\xd0\xcf\x11\xe0rest", "old.doc") == documents.OLD_WORD
    odt = _zip({"content.xml": "x", "META-INF/manifest.xml": "<a><encryption-data/></a>"})
    assert await _problem(tmp_path, odt, "e.odt") == documents.LOCKED


async def test_a_protected_pdf_that_opens_without_a_password_is_read(tmp_path: Path) -> None:
    writer = PdfWriter(clone_from=io.BytesIO(make_pdf(["you may read this page"])))
    writer.encrypt("", owner_password="boss", algorithm="RC4-128")
    out = io.BytesIO()
    writer.write(out)
    doc = await _read(tmp_path, out.getvalue(), "a.pdf")
    assert "you may read this page" in doc["blocks"][0][1]


async def test_files_made_to_fill_the_computer_are_stopped(tmp_path: Path) -> None:
    bomb = _zip({"word/document.xml": b"0" * (210 * 1024 * 1024)})
    assert len(bomb) < 1024 * 1024
    assert await _problem(tmp_path, bomb, "bomb.docx") == documents.TOO_LARGE
    laughs = '<!DOCTYPE a [<!ENTITY a "aaaa">]><a>&a;</a>'
    assert await _problem(tmp_path, _zip({"word/document.xml": laughs}), "lol.docx") == documents.BROKEN
    many = make_pdf(["page of words here"] * (documents.MAX_PAGES + 1))
    assert await _problem(tmp_path, many, "many.pdf") == documents.TOO_MANY_PAGES


async def test_a_file_that_takes_too_long_is_given_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(documents, "TIME_LIMIT", 0.05)
    assert await _problem(tmp_path, make_pdf(handbook()), "slow.pdf") == documents.TOO_SLOW


def test_long_files_are_cut_into_passages_that_know_their_place() -> None:
    body = "\n".join(f"Line {i}: the pump was checked and works well." for i in range(1, 201))
    found = doc_text.passages({"unit": "lines", "blocks": [["", body]]})
    assert len(found) > 5 and all(doc_text.rough_tokens(text) <= 320 for _, text in found)
    assert found[0][0].startswith("1–") and found[-1][0].endswith("–200")
    hindi = doc_text.passages({"unit": "page", "blocks": [["3", "सदस्यता शुल्क पचास रुपये है। " * 200]]})
    assert len(hindi) > 3 and all(place == "3" and doc_text.rough_tokens(text) <= 320 for place, text in hindi)


async def _ask(app: _App, text: str, attachments: list[str] | None = None, context: int = 4096) -> str:
    """Send a question and return what the model got with it."""
    body = {"message": text, "attachments": attachments or [], "engine_context_length": context}
    await app.http.post(f"{app.url}/chat", json=body)
    return app.engine.requests[-1].messages[-1]["content"]


async def _upload(app: _App, name: str, raw: bytes, use: str = "") -> dict:
    answer = await app.http.post(f"{app.url}/attachments", params={"name": name, "use": use}, content=raw)
    assert answer.status_code == 200, answer.text
    return answer.json()


async def _sources(app: _App) -> list[dict]:
    return [row["message"]["sources"] for row in await app.rows() if row["message"]["role"] == "user"][-1]


async def test_a_short_document_goes_into_the_message_whole_with_page_marks(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        item = await _upload(app, "note.pdf", make_pdf(["The fee is 9 euros.", "Doors close at ten."]))
        assert item["pages"] == 2 and item["tokens"] > 0
        sent = await _ask(app, "when do doors close?", [item["id"]])
        assert "[File: note.pdf, 2 pages]\n[Page 1]\nThe fee is 9 euros.\n\n[Page 2]\nDoors close at ten." in sent
        assert await _sources(app) == []
        assert (await _ask(app, "and the fee?")) == "and the fee?"


async def test_a_long_one_is_looked_up_for_every_question(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        item = await _upload(app, "handbook.pdf", make_pdf(handbook()))
        first = await _ask(app, "what is the gate code?", [item["id"]])
        assert FACTS[4] in first and "handbook.pdf, page 4:" in first
        assert "[File: handbook.pdf, 30 pages. It is long." in first and "Headings: 1. Welcome;" in first
        assert doc_text.rough_tokens(first) < 900  # a context of 4,096
        [source] = await _sources(app)
        assert source["file"] == "handbook.pdf" and source["unit"] == "page" and source["how"] == "found"
        assert "4" in [p["place"] for p in source["passages"]]

        # A follow-up with a typo and no file
        before = app.engine.requests[-1].messages
        second = await _ask(app, "how big is the deposite for a new membr?")
        assert FACTS[21] in second and second.endswith("how big is the deposite for a new membr?")
        # What was sent before stays the same, so the engine does not read it again
        assert app.engine.requests[-1].messages[: len(before)] == before


async def test_a_question_without_a_fitting_word_gets_headings_and_beginning(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        item = await _upload(app, "handbook.pdf", make_pdf(handbook()))
        sent = await _ask(app, "what is this about?", [item["id"]])
        assert "Headings of handbook.pdf: 1. Welcome; 2. Plots" in sent or "handbook.pdf, page" in sent
        [source] = await _sources(app)
        assert source["how"] in ("beginning", "spread")
        assert (await _ask(app, "thanks!")) == "thanks!"


async def test_a_summary_takes_the_whole_file_if_it_fits_and_parts_from_all_over_if_not(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        item = await _upload(app, "handbook.pdf", make_pdf(handbook()))
        sent = await _ask(app, "summarise this", [item["id"]])
        [source] = await _sources(app)
        places = [int(p["place"]) for p in source["passages"]]
        assert source["how"] == "spread" and places[0] == 1 and places[-1] == 30
        assert doc_text.rough_tokens(sent) < 900
        whole = await _ask(app, "give me a sumary of the whole document", context=32_000)
        assert all(fact in whole for fact in FACTS.values()) and await _sources(app) == []
    async with _App(tmp_path / "two") as app:
        item = await _upload(app, "handbook.pdf", make_pdf(handbook()))
        sent = await _ask(app, "can you summarize it", [item["id"]], context=16_000)
        assert all(fact in sent for fact in FACTS.values()) and "[Page 30]" in sent


async def test_the_name_of_the_file_is_no_subject_of_a_summary(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        pages = handbook()
        pages[6] += "\nThe handbook was printed last year."
        item = await _upload(app, "handbook.pdf", make_pdf(pages))
        await _ask(app, "summarize the handbook", [item["id"]])
        [source] = await _sources(app)
        assert source["how"] == "spread"


async def test_the_choice_of_the_user_counts_as_long_as_it_fits(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        short = await _upload(app, "note.pdf", make_pdf(["The fee is 9 euros."]), "parts")
        sent = await _ask(app, "what is the fee?", [short["id"]])
        assert "note.pdf, page 1:" in sent and "[Page 1]" not in sent
        long = await _upload(app, "handbook.pdf", make_pdf(handbook()), "whole")
        sent = await _ask(app, "gate code?", [long["id"]])
        assert "[Page 30]" not in sent and FACTS[4] in sent


async def test_long_text_files_are_looked_up_too(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        lines = [f"entry {i}: nothing special happened" for i in range(900)]
        lines[700] = "entry 700: the heating broke down in the cellar"
        item = await _upload(app, "log.txt", "\n".join(lines).encode())
        sent = await _ask(app, "when did the heating break?", [item["id"]])
        assert "the heating broke down" in sent and len(sent) < 4000
        [source] = await _sources(app)
        assert source["unit"] == "lines" and "–" in source["passages"][0]["place"]


async def test_hindi_words_are_found(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        filler = "\n".join(f"पंक्ति {i} बगीचे के बारे में है।" for i in range(300))
        text = f"{filler}\nसदस्यता शुल्क पचास रुपये है।\n{filler}"
        item = await _upload(app, "niyam.txt", text.encode())
        assert "पचास रुपये" in await _ask(app, "सदस्यता शुल्क कितना है?", [item["id"]])


async def test_a_file_put_away_with_its_message_is_still_found(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        item = await _upload(app, "note.pdf", make_pdf(["The locker number is 58."]))
        await _ask(app, "keep this", [item["id"]])
        rows = await app.app.state.store.get_all_messages(app.session["id"])
        await app.app.state.store.mark_messages_archived(app.session["id"], [r.id for r in rows])
        assert "The locker number is 58." in await _ask(app, "what was the locker number?")


async def test_going_back_and_deleting_the_chat_forgets_the_passages(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        store = app.app.state.store
        item = await _upload(app, "handbook.pdf", make_pdf(handbook()))
        await _ask(app, "gate code?", [item["id"]])
        assert await store.document_passages(app.session["id"], item["id"])
        first = (await app.rows())[0]["id"]
        await app.http.post(f"{app.url}/rewind", json={"message_id": first})
        assert not await store.document_passages(app.session["id"], item["id"])
        await _ask(app, "gate code?", [item["id"]])
        await app.http.delete(app.url)
        assert not await store.document_passages(app.session["id"], item["id"])


async def test_a_file_is_looked_at_before_it_is_sent(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:

        async def inspect(name: str, raw: bytes, context: int = 4096) -> dict:
            params = {"name": name, "context": context}
            return (await app.http.post("/documents/inspect", params=params, content=raw)).json()

        long = await inspect("handbook.pdf", make_pdf(handbook()))
        assert long["pages"] == 30 and long["use"] == "parts" and not long["fits_whole"]
        assert long["why_not"] == "Too long: this model takes about 2,457 tokens at once."
        assert (await inspect("handbook.pdf", make_pdf(handbook()), 32_000))["use"] == "whole"
        assert (await inspect("scan.pdf", make_pdf(["x"], scanned=True)))["problem"] == documents.SCANNED
        assert (await inspect("a.bin", b"\x00\x01"))["problem"].startswith("Only PDF, Word")
        assert (await inspect("p.png", PNG))["tokens"] == 0
        refused = await app.attach("scan.pdf", make_pdf(["x"], scanned=True))
        assert refused.status_code == 415 and refused.json()["detail"] == documents.SCANNED


def test_the_formulas_of_a_word_file_are_read() -> None:
    """They were left out without a word, so a paper said "the energy is" and nothing behind it."""
    def r(text: str) -> str:
        return f"<m:r><m:rPr><m:sty m:val='p'/></m:rPr><m:t>{text}</m:t></m:r>"

    formulas = {
        f"{r('E=m')}<m:sSup><m:e>{r('c')}</m:e><m:sup>{r('2')}</m:sup></m:sSup>": "E=mc^2",
        f"<m:f><m:num>{r('a+b')}</m:num><m:den>{r('2')}</m:den></m:f>": "(a+b)/2",
        f"<m:nary><m:naryPr><m:chr m:val='∑'/></m:naryPr><m:sub>{r('i=1')}</m:sub><m:sup>{r('n')}</m:sup><m:e>{r('i')}</m:e></m:nary>": "∑_(i=1)^n i",
        f"<m:rad><m:radPr><m:degHide m:val='1'/></m:radPr><m:deg/><m:e>{r('x+1')}</m:e></m:rad>": "√(x+1)",
        f"<m:d><m:e>{r('x')}</m:e><m:e>{r('y')}</m:e></m:d>": "(x, y)",
    }
    maths = 'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'
    for formula, line in formulas.items():
        body = f"<w:p {maths}><w:r><w:t>Here</w:t></w:r><m:oMath>{formula}</m:oMath><w:r><w:t>counts.</w:t></w:r></w:p>"
        assert documents._read_here(_docx(body), "docx", "paper.docx")["blocks"][0][1] == f"Here {line} counts."
