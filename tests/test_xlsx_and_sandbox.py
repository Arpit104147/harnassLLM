"""Excel files, and Python that a model runs on attached data."""

from __future__ import annotations

import io
import os
import zipfile
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from harnass.config import ProviderType, TerminalMode
from harnass.engine.loop import AgentLoop
from harnass.models import Attachment, ToolCall, ToolExecutionResult
from harnass.permissions.broker import (
    ApprovalScope,
    PermissionDecision,
    PermissionManager,
    PermissionPromptRequest,
)
from harnass.tools import data_sandbox, documents, walls
from tests.test_code_accuracy_v064 import _make_env, _ScriptedAdapter


def _make_sample_xlsx(path: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Sales" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
        )
        zf.writestr(
            "xl/sharedStrings.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<si><t>Month</t></si><si><t>Revenue</t></si><si><t>Jan</t></si><si><t>Feb</t></si></sst>",
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
            '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2"><v>120</v></c></row>'
            '<row r="3"><c r="A3" t="s"><v>3</v></c><c r="B3"><v>185</v></c></row>'
            "</sheetData></worksheet>",
        )
    raw = buf.getvalue()
    path.write_bytes(raw)
    return raw


@pytest.mark.asyncio
async def test_xlsx_reader_parses_shared_strings_and_rejects_xxe(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "sales.xlsx"
    raw = _make_sample_xlsx(xlsx_path)
    assert documents.kind_of(raw, "sales.xlsx") == "xlsx"
    parsed = await documents.read(xlsx_path, "xlsx")
    assert parsed["unit"] == "sheet"
    assert parsed["headings"] == ["Sales"]
    body = parsed["blocks"][0][1]
    assert "| Month | Revenue |" in body
    assert "| Jan | 120 |" in body
    assert "| Feb | 185 |" in body

    bad_path = tmp_path / "xxe.xlsx"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("xl/workbook.xml", '<!DOCTYPE foo [<!ENTITY xxe "bad">]><workbook/>')
    bad_path.write_bytes(buf.getvalue())
    with pytest.raises(documents.DocumentProblem):
        await documents.read(bad_path, "xlsx")


behind_walls = pytest.mark.skipif(not walls.available(), reason="This system cannot wall a program in")


@pytest.fixture
def no_walls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(walls, "available", lambda: False)


def _answer(allowed: bool) -> Callable[[], Awaitable[PermissionDecision]]:
    async def ask() -> PermissionDecision:
        return PermissionDecision(allowed=allowed, reason="" if allowed else "The user said no.")

    return ask


@behind_walls
async def test_an_analysis_reads_the_data_and_draws_a_chart(tmp_path: Path) -> None:
    table = tmp_path / "sales.csv"
    table.write_text("month,sales\nJan,120\nFeb,185\n", encoding="utf-8")
    att = Attachment(id="a1", name="sales.csv", kind="text", mime="text/csv", size=9, path=str(table))
    save_dir = tmp_path / "attachments"
    res = await data_sandbox.run_analysis(
        "import datetime, os, random, sqlite3, statistics, tempfile, threading, zoneinfo\n"
        "import harnass_plot as hp\n"
        "rows = hp.load_table('sales.csv')\n"
        "nums = [int(r['sales']) for r in rows]\n"
        "hp.bar([r['month'] for r in rows], nums, title='Sales', filename='sales.svg')\n"
        "worker = threading.Thread(target=lambda: print('TOTAL=%d' % sum(nums)))\n"
        "worker.start(); worker.join()\n"
        "tempfile.TemporaryFile().write(b'x')\n"
        "print(zoneinfo.ZoneInfo('Asia/Kolkata'), sorted(os.listdir('data')))\n",
        attachments=[att],
        save_dir=save_dir,
    )
    assert res.ok, res.error
    assert "TOTAL=305" in res.output and "['sales.csv']" in res.output and "sales.svg" in res.output
    assert any(p.suffix == ".json" for p in save_dir.iterdir())


@behind_walls
async def test_the_walls_hold(tmp_path: Path) -> None:
    """Every way out is tried in one run. What is only switched off in Python would show up here."""
    mine = tmp_path / "mine.txt"
    mine.write_text("private", encoding="utf-8")
    ways = {
        "read": f"open({str(mine)!r}).read()",
        "read below Python": f"os.read(os.open({str(mine)!r}, os.O_RDONLY), 9)",
        "write": f"pathlib.Path({str(mine)!r}).write_text('x')",
        "add a file": f"pathlib.Path({str(tmp_path / 'new.txt')!r}).write_text('x')",
        "delete": f"os.remove({str(mine)!r})",
        "empty": f"os.truncate({str(mine)!r}, 0)",
        "rename": f"os.rename({str(mine)!r}, {str(tmp_path / 'other.txt')!r})",
        "lock out": f"os.chmod({str(mine)!r}, 0)",
        "link": f"os.symlink({str(mine)!r}, 'out/chart.svg')",
        "hard link": f"os.link({str(mine)!r}, 'out/chart2.svg')",
        "look around": f"os.listdir({str(Path.home())!r})",
        "look into the system": "open('/proc/self/environ').read()",
        "start a program": "os.posix_spawn('/usr/bin/true', ['true'], {})",
        "copy itself": "os.fork() or os._exit(0)",
        "network": "_socket.socket()",
        "network below Python": "check(libc.socket(2, 1, 0))",
        "network through io_uring": "check(libc.syscall(425, 8, bytes(120)))",
        "stop another program": f"os.kill({os.getpid()}, 0)",
        "limit another program": f"resource.prlimit({os.getpid()}, resource.RLIMIT_CPU, (1, 1))",
        "shared memory": "check(libc.shmget(0, 4096, 0o1600))",
        "take the walls off": "check(libc.syscall(446, 0, 0))",
    }
    code = (
        "import _socket, ctypes, os, pathlib, resource\n"
        "libc = ctypes.CDLL(None)\n"
        "def check(result):\n    if result < 0: raise OSError('refused')\n"
        f"for name, way in {ways!r}.items():\n"
        "    try: eval(way)\n"
        "    except OSError: continue\n"
        "    print('WAY OUT:', name)\n"
        "resource.getrlimit(resource.RLIMIT_NOFILE)\n"  # its own limits it may see
        "print('all tried')\n"
    )
    res = await data_sandbox.run_analysis(code, save_dir=tmp_path / "charts")
    assert res.ok, res.error
    assert res.output.strip().endswith("all tried") and "WAY OUT" not in res.output, res.output
    assert mine.read_text(encoding="utf-8") == "private"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["charts", "mine.txt"]


def test_an_installed_app_may_read_its_own_modules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    program = tmp_path / "backend" / "harnassllm"
    (tmp_path / "backend" / "_internal").mkdir(parents=True)
    monkeypatch.setattr(walls.sys, "executable", str(program))
    assert tmp_path / "backend" not in walls.python_files()
    monkeypatch.setattr(walls.sys, "frozen", True, raising=False)
    monkeypatch.setattr(walls.sys, "_MEIPASS", str(tmp_path / "backend" / "_internal"), raising=False)
    assert {tmp_path / "backend", tmp_path / "backend" / "_internal"} <= set(walls.python_files())


async def test_without_walls_nothing_runs_before_the_user_agrees(tmp_path: Path, no_walls: None) -> None:
    code = "open('out/a.txt', 'w').write('x'); print('it ran')"
    for ask, wanted in ((None, "nobody can be asked"), (_answer(False), "The user said no.")):
        res = await data_sandbox.run_analysis(code, ask=ask)
        assert not res.ok and wanted in (res.error or "") and "it ran" not in res.output
    res = await data_sandbox.run_analysis(code, ask=_answer(True))
    assert res.ok and "it ran" in res.output


async def test_walls_that_do_not_hold_count_as_none(monkeypatch: pytest.MonkeyPatch) -> None:
    tries: list[bool] = []

    async def run(script: Path, *, walled: bool) -> tuple[int, bytes, bytes]:
        tries.append(walled)
        return (data_sandbox.NO_WALLS, b"", b"") if walled else (0, b"it ran", b"")

    monkeypatch.setattr(walls, "available", lambda: True)
    monkeypatch.setattr(data_sandbox, "_run_script", run)
    assert not (await data_sandbox.run_analysis("print(1)", ask=_answer(False))).ok
    assert tries == [True]
    assert "it ran" in (await data_sandbox.run_analysis("print(1)", ask=_answer(True))).output
    assert tries == [True, True, False]


async def test_a_chart_that_is_a_link_is_not_taken(tmp_path: Path, no_walls: None) -> None:
    mine = tmp_path / "mine.svg"
    mine.write_text("<svg/>", encoding="utf-8")
    code = f"import os; os.symlink({str(mine)!r}, 'out/chart.svg')"
    res = await data_sandbox.run_analysis(code, save_dir=tmp_path / "charts", ask=_answer(True))
    assert res.ok and "chart.svg" not in res.output


@pytest.mark.parametrize(
    ("mode", "asked", "allowed"),
    [
        (TerminalMode.BASIC, 0, False),
        (TerminalMode.ADVANCED, 2, True),
        (TerminalMode.ACCEPT_EDITS, 2, True),
        (TerminalMode.BYPASS, 0, True),
    ],
)
async def test_who_is_asked_about_python_without_walls(
    tmp_path: Path, mode: TerminalMode, asked: int, allowed: bool
) -> None:
    """Also after "Always allow", because the next code is another one."""
    seen: list[PermissionPromptRequest] = []

    async def say_always(request: PermissionPromptRequest) -> PermissionDecision:
        seen.append(request)
        return PermissionDecision(allowed=True, scope=ApprovalScope.ALWAYS)

    perms = PermissionManager(tmp_path / "permissions.db", approval_callback=say_always)
    await perms.initialize()
    try:
        for _ in range(2):
            decision = await perms.authorize_analysis("s1", tmp_path, "print(1)", mode)
            assert decision.allowed is allowed
        assert len(seen) == asked
        assert all((r.risk_level, r.target) == ("unwalled", "print(1)") for r in seen)
    finally:
        await perms.close()


@pytest.mark.parametrize("chat_only", [True, False])
async def test_the_model_can_calculate_with_an_attached_table(tmp_path: Path, chat_only: bool) -> None:
    """In Chat, the tool used to be offered and then refused."""
    ws, cfg, layout, store, perms, _, _ = await _make_env(tmp_path)
    try:
        table = tmp_path / "sales.csv"
        table.write_text("month,sales\nJan,4\nFeb,7\n", encoding="utf-8")
        att = Attachment(id="a1", name="sales.csv", kind="text", mime="text/csv", size=9, path=str(table))
        session = await store.create_session(
            workspace_root=ws,
            provider=ProviderType.OPENAI_COMPAT,
            active_model_id="demo-model",
            chat_only=chat_only,
        )
        call = {"name": "analyze", "arguments": {"code": "print(4 + 7)"}}
        adapter = _ScriptedAdapter([{"tool_calls": [call]}, {"content": "11."}])
        loop = AgentLoop(config=cfg, layout=layout, store=store, adapter=adapter)
        ran: list[str] = []

        async def analyze(tc: ToolCall) -> ToolExecutionResult:
            ran.append(str(tc.argument("code")))
            return ToolExecutionResult(tool_call_id=tc.id, tool_name="analyze", ok=True, output="11")

        loop.register_tool("analyze", analyze)
        events = [ev async for ev in loop.run_turn(session=session, user_text="add them up", attachments=[att])]
        assert "analyze" in [t["function"]["name"] for t in adapter.requests[0].tools]
        assert ran == ["print(4 + 7)"]
        assert [e.data["ok"] for e in events if e.type == "tool_result"] == [True]
    finally:
        await perms.close()
        await store.close()


# ---------------------------------------------------------------- tables as people have them

_NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


def _workbook(path: Path, rows: str, *, styles: str = "", settings: str = "") -> Path:
    with zipfile.ZipFile(path, "w") as packed:
        packed.writestr("xl/workbook.xml", f'<workbook {_NS}><workbookPr {settings}/><sheets><sheet name="Results"/></sheets></workbook>')
        packed.writestr("xl/worksheets/sheet1.xml", f"<worksheet {_NS}><sheetData>{rows}</sheetData></worksheet>")
        if styles:
            packed.writestr("xl/styles.xml", f"<styleSheet {_NS}>{styles}</styleSheet>")
    return path


def _cell(ref: str, value: str) -> str:
    return f'<c r="{ref}" t="inlineStr"><is><t>{value}</t></is></c>'


def _load(folder: Path, name: str) -> list[dict[str, str]]:
    """The loader as an analysis has it: a file of its own that knows nothing of the app."""
    space: dict[str, object] = {}
    exec(compile(data_sandbox._HARNASS_PLOT_SOURCE, "harnass_plot", "exec"), space)
    space["DATA_DIR"] = folder
    return space["load_table"](name)  # type: ignore[operator]


def test_an_empty_cell_does_not_move_the_others(tmp_path: Path) -> None:
    """The file leaves empty cells out, so the 9 of the treated group stood under the control group."""
    header = _cell("A1", "name") + _cell("B1", "control") + _cell("C1", "treated") + _cell("E1", "name")
    _workbook(tmp_path / "a.xlsx", f'<row r="1">{header}</row><row r="2">{_cell("A2", "s1")}{_cell("C2", "9")}</row><row r="3"/>')
    assert _load(tmp_path, "a.xlsx") == [{"name": "s1", "control": "", "treated": "9", "col3": "", "name_2": ""}]


_DAYS = (
    '<numFmts><numFmt numFmtId="164" formatCode="dd/mm/yyyy\\ hh:mm"/><numFmt numFmtId="165" formatCode="[h]:mm"/>'
    '<numFmt numFmtId="166" formatCode="0.0&quot; days&quot;"/></numFmts>'
    '<cellXfs><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="164"/><xf numFmtId="165"/><xf numFmtId="166"/><xf numFmtId="20"/></cellXfs>'
)


async def test_days_and_times_are_no_bare_numbers(tmp_path: Path) -> None:
    values = [("A", "1", "45292"), ("B", "2", "45292.5"), ("C", "3", "1.5"), ("D", "4", "2.5"), ("E", "5", "0.25"), ("F", "0", "45292")]
    head = "".join(_cell(f"{column}1", f"h{column}") for column, *_ in values)
    row = "".join(f'<c r="{column}2" s="{style}"><v>{value}</v></c>' for column, style, value in values)
    file = _workbook(tmp_path / "a.xlsx", f'<row r="1">{head}</row><row r="2">{row}</row>', styles=_DAYS)
    expected = ["2024-01-01", "2024-01-01 12:00:00", "1.5", "2.5", "06:00:00", "45292"]
    assert list(_load(tmp_path, "a.xlsx")[0].values()) == expected
    [[_, table]] = (await documents.read(file, "xlsx"))["blocks"]
    assert f"| {' | '.join(expected)} |" in table
    old_mac = _workbook(tmp_path / "b.xlsx", f'<row r="1">{head}</row><row r="2">{row}</row>', styles=_DAYS, settings='date1904="1"')
    assert _load(tmp_path, "b.xlsx")[0]["hA"] == "2028-01-02"
    assert "| 2028-01-02 |" in (await documents.read(old_mac, "xlsx"))["blocks"][0][1]


async def test_what_is_left_out_of_a_long_table_is_said(tmp_path: Path) -> None:
    rows = "".join(f'<row r="{n}"><c r="A{n}"><v>{n}</v></c><c r="CZ{n}"><v>1</v></c></row>' for n in range(1, 5_201))
    found = await documents.read(_workbook(tmp_path / "a.xlsx", rows), "xlsx")
    said = "[This is only the first 5,000 rows of this sheet, 200 more are left out and only the first 100 of 104 columns."
    assert len(found["blocks"]) == 50 and all(said in text for _, text in found["blocks"])
    small = await documents.read(_workbook(tmp_path / "b.xlsx", '<row r="1"><c r="A1"><v>1</v></c></row>'), "xlsx")
    assert "left out" not in str(small)


@pytest.mark.parametrize(
    ("raw", "rows"),
    [
        ("\ufeffname,score\ns1,9\n".encode(), [{"name": "s1", "score": "9"}]),
        ("name;Größe\nJürgen;1,85\n".encode("cp1252"), [{"name": "Jürgen", "Größe": "1,85"}]),
        ("name\tscore\r\ns1\t9\r\n".encode("utf-16"), [{"name": "s1", "score": "9"}]),
        (b'"Smith, John";age\n"a;b";3\n\n', [{"Smith, John": "a;b", "age": "3"}]),
        (b"id,id,\n1,2,3\n4\n", [{"id": "1", "id_2": "2", "col2": "3"}, {"id": "4", "id_2": "", "col2": ""}]),
        (b'only\n"two\nlines"\n', [{"only": "two\nlines"}]),
        (b"", []),
    ],
)
def test_tables_as_text_are_read_as_they_were_saved(tmp_path: Path, raw: bytes, rows: list[dict[str, str]]) -> None:
    (tmp_path / "a.csv").write_bytes(raw)
    assert _load(tmp_path, "a.csv") == rows
