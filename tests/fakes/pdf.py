"""Writes small PDF files with text, for tests.

`python -m tests.fakes.pdf handbook.pdf` makes a handbook of 30 pages to try the app with.
"""

from __future__ import annotations

import sys
from pathlib import Path


def _to_unicode(codes: dict[str, int]) -> bytes:
    pairs = "\n".join(f"<{code:02X}> <{char.encode('utf-16-be').hex().upper()}>" for char, code in codes.items())
    return (
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
        "1 begincodespacerange <00> <FF> endcodespacerange\n"
        f"{len(codes)} beginbfchar\n{pairs}\nendbfchar\nendcmap end end"
    ).encode()


def _stream(data: bytes, extra: str = "") -> bytes:
    return f"<< {extra} /Length {len(data)} >>\nstream\n".encode() + data + b"\nendstream"


def make_pdf(pages: list[str], *, scanned: bool = False) -> bytes:
    """Return a PDF with one page for every text. A scanned one shows a picture and holds no text."""
    codes: dict[str, int] = {}
    for char in "".join(pages).replace("\n", ""):
        ascii_code = ord(char) if 32 <= ord(char) < 127 else None
        if char not in codes:
            codes[char] = ascii_code or 128 + sum(1 for c in codes if not 32 <= ord(c) < 127)
    assert max(codes.values(), default=0) <= 255, "too many different letters for this little writer"
    # 1 catalog, 2 pages, 3 font, 4 its letters, 5 a picture; then a page and its content in turn
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Count {len(pages)} /Kids [{' '.join(f'{6 + 2 * i} 0 R' for i in range(len(pages)))}] >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /ToUnicode 4 0 R >>",
        _stream(_to_unicode(codes)),
        _stream(b"\x80", "/Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray /BitsPerComponent 8"),
    ]
    for i, text in enumerate(pages):
        if scanned:
            drawing = b"q 500 0 0 700 50 50 cm /Scan Do Q"
        else:
            lines = "".join(f"<{''.join(f'{codes[c]:02X}' for c in line)}> Tj T*\n" for line in text.split("\n"))
            drawing = f"BT /F1 11 Tf 14 TL 50 780 Td\n{lines}ET".encode()
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {7 + 2 * i} 0 R "
            f"/Resources << /Font << /F1 3 0 R >>{' /XObject << /Scan 5 0 R >>' if scanned else ''} >> >>".encode()
        )
        objects.append(_stream(drawing))
    out = bytearray(b"%PDF-1.7\n")
    places = []
    for number, body in enumerate(objects, 1):
        places.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    table = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{place:010d} 00000 n \n".encode() for place in places)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{table}\n%%EOF\n".encode()
    return bytes(out)


# A made-up handbook. Each of these facts stands on one page only, to ask about
FACTS = {
    4: "The gate code for members is 4719 and changes every spring.",
    9: "Water from the rain barrel may be used until the end of September.",
    14: "Compost is turned on the first Saturday of each month by two volunteers.",
    21: "A new member pays a deposit of 35 euros for the tool shed key.",
    27: "The summer party is held on the lawn behind the greenhouse on 12 July.",
}
_TOPICS = [
    "Welcome", "Plots", "Planting", "The gate", "Paths", "Tools", "Soil", "Seeds", "Water", "Watering times",
    "Neighbours", "Pests", "Weeds", "Compost", "Waste", "Fruit trees", "Bees", "Winter", "Meetings", "Fees",
    "The tool shed", "Safety", "Children", "Dogs", "Noise", "The greenhouse", "Festivals", "Photos",
    "Leaving the garden", "Contacts",
]  # fmt: skip


def handbook() -> list[str]:
    """Return the text of the 30 pages."""
    pages = []
    for number, topic in enumerate(_TOPICS, 1):
        filler = "\n".join(
            f"Point {i}: about {topic.lower()}, please be considerate and talk to the others first."
            for i in range(1, 13)
        )
        pages.append(f"{number}. {topic}\n{FACTS.get(number, '')}\n{filler}".replace("\n\n", "\n"))
    return pages


if __name__ == "__main__":
    Path(sys.argv[1]).write_bytes(make_pdf(handbook()))
    print(f"{sys.argv[1]}: 30 pages; facts on pages {', '.join(map(str, FACTS))}")
