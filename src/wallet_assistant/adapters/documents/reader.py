"""Turns files into text. Headings become Markdown headings, which decide where the text is cut."""

from __future__ import annotations

import asyncio
import csv
import io
import mimetypes
import time
import zipfile
from collections.abc import Callable, Iterable
from html.parser import HTMLParser
from typing import Any

import httpx

from wallet_assistant.adapters.extras import needs
from wallet_assistant.application.ports import TextPage
from wallet_assistant.config.settings import ParserSettings
from wallet_assistant.domain.errors import ValidationFailed

_OFFICE = "application/vnd.openxmlformats-officedocument."
BUILT_IN = {
    ".pdf": "application/pdf",
    ".docx": f"{_OFFICE}wordprocessingml.document",
    ".pptx": f"{_OFFICE}presentationml.presentation",
    ".xlsx": f"{_OFFICE}spreadsheetml.sheet",
    ".html": "text/html",
    ".htm": "text/html",
    ".csv": "text/csv",
    ".txt": "text/plain",
    ".md": "text/markdown",
}
WITH_SERVICE = (
    ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".doc", ".ppt", ".xls", ".odt", ".ods", ".odp", ".rtf", ".epub", ".eml",
)  # fmt: skip


class DocumentReader:
    """Reads the common formats itself. A docling-serve server reads scans, pictures and the other formats."""

    def __init__(self, settings: Callable[[], ParserSettings], transport: Any = None) -> None:
        self._settings, self._transport = settings, transport

    @property
    def types(self) -> dict[str, str]:
        more = {x: mimetypes.guess_type(f"x{x}")[0] or "application/octet-stream" for x in WITH_SERVICE}
        return {**BUILT_IN, **(more if self._settings().url else {})}

    async def read(self, name: str, data: bytes) -> list[TextPage]:
        """Raises ValidationFailed when there is no way to read the file; other errors are worth another try."""
        s, suffix = self._settings(), f".{name.rsplit('.', 1)[-1].lower()}"
        if suffix in BUILT_IN and not (s.url and s.use == "always"):
            pages = await asyncio.to_thread(_read, suffix, data, s.max_unpacked_mb)
            if any(p.text.strip() for p in pages) or suffix != ".pdf":
                return pages
            if not s.url:
                raise ValidationFailed(
                    "there is no text in the PDF; knowledge.parser.url names a service that reads scans"
                )
        elif not s.url:
            raise ValidationFailed(f"{suffix} files need knowledge.parser.url")
        return await self._ask(s, name, data)

    async def _ask(self, s: ParserSettings, name: str, data: bytes) -> list[TextPage]:
        mark = "\n\n<!-- next page -->\n\n"
        form: dict[str, Any] = {
            "to_formats": "md",
            "image_export_mode": "placeholder",
            "md_page_break_placeholder": mark.strip(),
        }
        if s.languages:
            form["ocr_lang"] = s.languages
        headers = {"X-Api-Key": s.api_key.get_secret_value()} if s.api_key else {}
        end = time.monotonic() + s.timeout
        async with httpx.AsyncClient(
            base_url=(s.url or "").rstrip("/"), headers=headers, timeout=60, transport=self._transport
        ) as http:
            reply = await http.post(
                "/v1/convert/file/async", files={"files": (name.rsplit("/", 1)[-1], data)}, data=form
            )
            task = reply.raise_for_status().json()
            while task["task_status"] in ("pending", "started"):
                if time.monotonic() > end:
                    raise ValidationFailed(
                        f"the file could not be read within {s.timeout:g} seconds (knowledge.parser.timeout)"
                    )
                task = (
                    (await http.get(f"/v1/status/poll/{task['task_id']}", params={"wait": 2}))
                    .raise_for_status()
                    .json()
                )
                await asyncio.sleep(0.2)
            if task["task_status"] != "success":
                raise ValidationFailed("the parser service could not read the file")
            result = (await http.get(f"/v1/result/{task['task_id']}")).raise_for_status().json()
        text = (result.get("document") or {}).get("md_content") or ""
        if result.get("status") not in ("success", "partial_success"):
            reasons = [str(e.get("error_message", "")) for e in result.get("errors") or []]
            raise ValidationFailed(
                f"the parser service could not read the file: {' '.join(reasons)[:300] or 'no reason given'}"
            )
        pages = text.replace("<!-- image -->", "").split(mark.strip())
        return [TextPage(p, n if len(pages) > 1 else None) for n, p in enumerate(pages, 1)]


def _read(suffix: str, data: bytes, unpacked_mb: int) -> list[TextPage]:
    try:
        if suffix in (".docx", ".pptx", ".xlsx"):
            _check_size(data, unpacked_mb)
        return _READERS[suffix](data)
    except (ValidationFailed, RuntimeError):  # the latter: a package is missing
        raise
    except Exception as e:
        raise ValidationFailed(f"the file could not be read ({type(e).__name__})") from e


def _check_size(data: bytes, unpacked_mb: int) -> None:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if sum(x.file_size for x in z.infolist()) > unpacked_mb * 2**20:
            raise ValueError("the document is too large when unpacked")


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1254"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValidationFailed("the text file has an unknown encoding")


def _text(data: bytes) -> list[TextPage]:
    return [TextPage(_decode(data))]


def _pdf(data: bytes) -> list[TextPage]:
    with needs("reading PDF files", "documents"):
        from pypdf import PdfReader
    return [TextPage(p.extract_text() or "", n) for n, p in enumerate(PdfReader(io.BytesIO(data)).pages, 1)]


def _rows(rows: Iterable[Iterable[Any]]) -> Iterable[str]:
    """`Product: Pen | Price: 3` for each row, so that a passage from the middle of a table still says what is what."""
    header, more = list[str](), False
    for row in rows:
        cells = ["" if c is None else " ".join(str(c).split()) for c in row]
        if not any(cells):
            continue
        if not header:
            header = cells
            continue
        more = True
        named = (
            f"{header[n]}: {c}" if n < len(header) and header[n] else c for n, c in enumerate(cells) if c
        )
        yield " | ".join(named)
    if header and not more:
        yield " | ".join(h for h in header if h)


def _csv(data: bytes) -> list[TextPage]:
    text = _decode(data)
    try:
        dialect: Any = csv.Sniffer().sniff(text[:8192], ",;\t|")
    except csv.Error:
        dialect = csv.excel
    return [TextPage("\n".join(_rows(csv.reader(io.StringIO(text), dialect))))]


def _xlsx(data: bytes) -> list[TextPage]:
    with needs("reading Excel files", "documents"):
        from openpyxl import load_workbook
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    return [
        TextPage(f"# {sheet.title}\n\n" + "\n".join(_rows(sheet.iter_rows(values_only=True))))
        for sheet in book.worksheets
    ]


def _docx(data: bytes) -> list[TextPage]:
    with needs("reading Word files", "documents"):
        from docx import Document
        from docx.table import Table
    out = list[str]()
    for part in Document(io.BytesIO(data)).iter_inner_content():
        if isinstance(part, Table):
            out.append("\n".join(_rows([c.text for c in row.cells] for row in part.rows)))
            continue
        style = (part.style.name if part.style else "") or ""
        level = (
            1
            if style == "Title"
            else int(style[-1])
            if style.startswith("Heading ") and style[-1].isdigit()
            else 0
        )
        out.append(f"{'#' * min(level, 6)} {part.text}" if level and part.text.strip() else part.text)
    return [TextPage("\n\n".join(x for x in out if x.strip()))]


def _shapes(shapes: Iterable[Any]) -> Iterable[Any]:
    """Also those inside of groups."""
    for shape in shapes:
        if hasattr(shape, "shapes"):
            yield from _shapes(shape.shapes)
        else:
            yield shape


def _pptx(data: bytes) -> list[TextPage]:
    with needs("reading PowerPoint files", "documents"):
        from pptx import Presentation
    pages = []
    for number, slide in enumerate(Presentation(io.BytesIO(data)).slides, 1):
        title, out = slide.shapes.title, list[str]()
        for shape in _shapes(slide.shapes):
            if shape.has_text_frame and (text := shape.text_frame.text.strip()):
                out.append(
                    f"# {' '.join(text.split())}"
                    if title is not None and shape.shape_id == title.shape_id
                    else text
                )
            elif shape.has_table:
                out.append("\n".join(_rows([c.text for c in row.cells] for row in shape.table.rows)))
        if (
            slide.has_notes_slide
            and slide.notes_slide.notes_text_frame
            and (notes := slide.notes_slide.notes_text_frame.text.strip())
        ):
            out.append(notes)
        pages.append(TextPage("\n\n".join(out), number))
    return pages


class _Html(HTMLParser):
    """Text and headings; what surrounds the content of a page is left out."""

    SKIP = ("script", "style", "noscript", "template", "svg", "nav", "footer", "aside", "title")
    BREAK = (
        "p",
        "div",
        "section",
        "article",
        "main",
        "br",
        "li",
        "ul",
        "ol",
        "table",
        "tr",
        "pre",
        "blockquote",
        "dt",
        "dd",
        "figcaption",
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._skip: list[str] = []
        self._pre = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in self.SKIP:
            self._skip.append(tag)
        if self._skip:
            return
        if len(tag) == 2 and tag[0] == "h" and tag[1] in "123456":
            self.out.append(f"\n\n{'#' * int(tag[1])} ")
        elif tag in self.BREAK:
            self.out.append("\n- " if tag == "li" else "\n")
        elif tag in ("td", "th"):
            self.out.append(" | ")
        self._pre += tag == "pre"

    def handle_endtag(self, tag: str) -> None:
        if tag in self._skip:
            while self._skip.pop() != tag:
                pass
            return
        if not self._skip and (tag in self.BREAK or (len(tag) == 2 and tag[0] == "h" and tag[1] in "123456")):
            self.out.append("\n\n" if tag not in ("li", "tr", "br") else "\n")
        self._pre = max(0, self._pre - (tag == "pre"))

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.out.append(data if self._pre else _squeezed(data))


def _squeezed(text: str) -> str:
    words = " ".join(text.split())
    return (" " if text[:1].isspace() else "") + words + (" " if words and text[-1:].isspace() else "")


def _html(data: bytes) -> list[TextPage]:
    parser = _Html()
    parser.feed(_decode(data))
    parser.close()
    lines, out = (line.strip() for line in "".join(parser.out).split("\n")), list[str]()
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return [TextPage("\n".join(out))]


_READERS: dict[str, Callable[[bytes], list[TextPage]]] = {
    ".pdf": _pdf, ".docx": _docx, ".pptx": _pptx, ".xlsx": _xlsx, ".html": _html, ".htm": _html, ".csv": _csv, ".txt": _text, ".md": _text,
}  # fmt: skip
