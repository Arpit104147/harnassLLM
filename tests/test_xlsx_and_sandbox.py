"""Tests for Phase 4: pure-Python `.xlsx` reader and isolated Python data sandbox."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from harnass.tools import data_sandbox, documents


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


@pytest.mark.asyncio
async def test_data_sandbox_charts_and_blocks_network_and_writes(tmp_path: Path) -> None:
    save_dir = tmp_path / "attachments"
    res = await data_sandbox.run_analysis(
        "import harnass_plot as hp\n"
        "hp.bar(['Jan', 'Feb'], [120, 185], title='Sales', filename='sales.svg')\n"
        "print('TOTAL=305')\n",
        save_dir=save_dir,
        title="Sales chart",
    )
    assert res.ok, res.error
    assert "TOTAL=305" in res.output
    assert "sales.svg" in res.output
    assert any(p.suffix == ".json" for p in save_dir.iterdir())

    net_res = await data_sandbox.run_analysis("import socket\nsocket.socket()\n")
    assert not net_res.ok
    assert "blocked" in (net_res.error or "").lower()

    write_res = await data_sandbox.run_analysis(f"open({str(tmp_path / 'escape.txt')!r}, 'w').write('x')")
    assert not write_res.ok
    assert not (tmp_path / "escape.txt").exists()
