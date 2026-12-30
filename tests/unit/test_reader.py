"""Reading files and cutting them into passages."""

from __future__ import annotations

import io
from itertools import pairwise
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from wallet_assistant.adapters.documents.reader import DocumentReader
from wallet_assistant.application.passages import split
from wallet_assistant.application.ports import TextPage
from wallet_assistant.config.settings import ParserSettings
from wallet_assistant.domain.errors import ValidationFailed


def pptx() -> bytes:
    from pptx import Presentation

    deck, out = Presentation(), io.BytesIO()
    for title, text in (("Prices", "A pen is 3 euros"), ("Delivery", "Two days")):
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text = title  # type: ignore[union-attr]
        slide.placeholders[1].text = text  # type: ignore[attr-defined]
    deck.save(out)
    return out.getvalue()


def xlsx() -> bytes:
    from openpyxl import Workbook

    book, out = Workbook(), io.BytesIO()
    sheet: Any = book.active
    sheet.title = "Prices"
    for row in (["Product", "Price"], ["Pen", 3], [None, None], ["Ink", 7.5]):
        sheet.append(row)
    book.save(out)
    return out.getvalue()


def docx() -> bytes:
    from docx import Document

    doc, out = Document(), io.BytesIO()
    doc.add_heading("Returns", 1)
    doc.add_paragraph("Within 30 days.")
    table = doc.add_table(rows=2, cols=2)
    for n, text in enumerate(("Country", "Fee", "France", "free")):
        table.cell(n // 2, n % 2).text = text
    doc.add_heading("Exceptions", 2)
    doc.save(out)
    return out.getvalue()


HTML = b"""<html><head><title>x</title><style>p{}</style></head><body><nav>Home</nav><header><h1>Returns</h1></header>
<p>Within <b>30</b>
days.</p><ul><li>unused</li><li>complete</li></ul><script>alert(1)</script><footer>Imprint</footer></body></html>"""


async def read(name: str, data: bytes) -> list[TextPage]:
    return await DocumentReader(ParserSettings).read(name, data)


async def test_the_common_formats_keep_headings_tables_and_pages() -> None:
    assert await read("a.pptx", pptx()) == [
        TextPage("# Prices\n\nA pen is 3 euros", 1),
        TextPage("# Delivery\n\nTwo days", 2),
    ]
    assert (await read("a.xlsx", xlsx()))[
        0
    ].text == "# Prices\n\nProduct: Pen | Price: 3\nProduct: Ink | Price: 7.5"
    assert (await read("a.csv", b"Product;Price\nPen;3\n"))[0].text == "Product: Pen | Price: 3"
    assert (await read("a.docx", docx()))[
        0
    ].text == "# Returns\n\nWithin 30 days.\n\nCountry: France | Fee: free\n\n## Exceptions"
    text = (await read("a.html", HTML))[0].text
    assert text.splitlines()[0] == "# Returns" and "Within 30 days." in text and "- unused" in text
    assert not any(word in text for word in ("alert", "Home", "Imprint", "p{}"))


async def test_what_is_easily_missed() -> None:
    from pptx import Presentation
    from pptx.util import Inches

    deck, out = Presentation(), io.BytesIO()
    group = deck.slides.add_slide(deck.slide_layouts[6]).shapes.add_group_shape()
    group.shapes.add_textbox(Inches(1), Inches(1), Inches(2), Inches(1)).text_frame.text = "In a group"
    deck.save(out)
    assert "In a group" in (await read("a.pptx", out.getvalue()))[0].text
    # Without </head>, which HTML allows.
    assert (
        "The text"
        in (await read("a.html", b"<html><head><title>T</title><body><p>The text</p></body></html>"))[0].text
    )


async def test_files_that_cannot_be_read_say_why() -> None:
    for name, data in (("a.docx", b"PKx"), ("a.pdf", b"%PDF-1.4 nothing")):
        with pytest.raises(ValidationFailed, match="could not be read"):
            await read(name, data)
    with pytest.raises(ValidationFailed, match=r"knowledge\.parser\.url"):
        await read("scan.png", b"x")


def scan() -> bytes:
    from pypdf import PdfWriter

    out, pdf = io.BytesIO(), PdfWriter()
    pdf.add_blank_page(100, 100)
    pdf.write(out)
    return out.getvalue()


async def test_a_service_reads_scans_and_only_what_needs_it() -> None:
    seen, answers = list[httpx.Request](), iter(["pending", "success", "success"])

    def docling(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if "result" in request.url.path:
            text = "# Contract\n\none\n\n<!-- next page -->\n\n<!-- image -->two"
            return httpx.Response(200, json={"status": "success", "document": {"md_content": text}})
        return httpx.Response(200, json={"task_id": "t1", "task_status": next(answers)})

    s = ParserSettings(url="http://docling:5001/", api_key=SecretStr("k"), languages=["en", "de"])
    reader = DocumentReader(lambda: s, httpx.MockTransport(docling))
    assert ".png" in reader.types and ".png" not in DocumentReader(ParserSettings).types
    assert (await reader.read("a.txt", b"text"))[0].text == "text" and not seen
    pages = await reader.read("scan.pdf", scan())
    assert [(p.number, p.text.strip()) for p in pages] == [(1, "# Contract\n\none"), (2, "two")]
    assert seen[0].headers["x-api-key"] == "k" and seen[0].content.count(b'name="ocr_lang"') == 2
    with pytest.raises(ValidationFailed, match=r"knowledge\.parser\.url"):
        await DocumentReader(ParserSettings).read("scan.pdf", scan())


def test_passages_end_at_headings_and_know_their_place() -> None:
    fees = "# Fees\n\n" + "Domestic transfers cost nothing at all. " * 8
    abroad = "## Abroad\n\n" + "A transfer abroad costs eight euros. " * 40
    found = split([TextPage(fees, 1), TextPage(abroad + "\n\n# Cards\n\nA card is free.", 2)], 600, 60)
    assert found[0].text.endswith("at all.") and found[0].source("fees.pdf") == "fees.pdf, page 1, Fees"
    assert (
        found[1].text.startswith("## Abroad") and found[1].heading == "Fees > Abroad" and found[1].page == 2
    )
    assert found[-1].heading in ("Cards", "Fees > Abroad") and all(len(p.text) <= 600 for p in found)
    whole = " ".join(p.text for p in found)
    assert "A card is free." in whole and whole.count("eight euros") >= 40


def test_short_sections_stay_together_and_code_has_no_headings() -> None:
    assert len(split([TextPage("# A\n\none\n\n# B\n\ntwo")], 1200)) == 1
    assert split([TextPage("```\n# not a heading\n```\n" + "word " * 300)], 400)[0].heading == ""
    plain = split(
        [TextPage("# A\n\n" + "word " * 100 + "\n\n# B\n\n" + "word " * 100)], 800, 0, by_headings=False
    )
    assert "# B" in plain[0].text


def test_passages_overlap_at_words() -> None:
    text = " ".join(f"word{n}" for n in range(400))
    found = split([TextPage(text)], 500, 80)
    for one, two in pairwise(found):
        assert two.text.split()[0] in one.text.split()
    assert {w for p in found for w in p.text.split()} == set(text.split())
    assert split([TextPage("   ")]) == []
