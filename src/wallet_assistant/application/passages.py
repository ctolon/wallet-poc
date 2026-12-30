"""Cuts a document into the passages that are searched, and says where each one stands in it."""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass

from wallet_assistant.application.ports import TextPage

_HEADING = re.compile(r"(#{1,6})[ \t]+(\S.*?)[ \t#]*$")


@dataclass(frozen=True)
class Passage:
    text: str
    page: int | None = None
    heading: str = ""
    """The headings above it, such as `Fees > Abroad`."""

    def source(self, name: str) -> str:
        """What the model and the user see as the origin."""
        parts = [name[-120:], f"page {self.page}" if self.page else "", self.heading[-100:]]
        return ", ".join(p for p in parts if p)


def _headings(text: str) -> Iterator[tuple[int, str]]:
    at, fenced, path = 0, False, list[tuple[int, str]]()
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and (found := _HEADING.match(line)):
            level = len(found[1])
            path = [*(p for p in path if p[0] < level), (level, found[2])]
            yield at, " > ".join(name for _, name in path)
        at += len(line) + 1


def split(
    pages: list[TextPage], size: int = 1200, overlap: int = 150, by_headings: bool = True
) -> list[Passage]:
    """Passages of at most `size` characters. They end at a heading if there is one, else at a paragraph, line, sentence or word."""
    text, starts, numbers = "", [0], list[int | None]([None])
    for page in pages:
        clean = "\n".join(line.rstrip() for line in page.text.replace("\r\n", "\n").split("\n")).strip()
        if clean:
            text += "\n\n" if text else ""
            starts.append(len(text))
            numbers.append(page.number)
            text += clean
    headings = list(_headings(text))
    places = [at for at, _ in headings]

    out, start = list[Passage](), 0
    while start < len(text):
        end = following = min(start + size, len(text))
        # A section of its own, unless it is so short that it says little without the next one.
        section = bisect_right(places, start + size // 4)
        if by_headings and section < len(places) and places[section] <= end:
            end = following = places[section]
        elif end < len(text):
            window = text[start:end]
            for sep in ("\n\n", "\n", ". ", " "):
                cut = window.rfind(sep)
                if cut > size // 2:
                    end = start + cut + len(sep)
                    break
            following = max(end - overlap, start + 1)
            space = text.find(" ", following, end)  # do not start inside a word
            following = space + 1 if overlap and space >= 0 else following
        piece = text[start:end]
        at = start + len(piece) - len(piece.lstrip())
        if piece := piece.strip():
            above = bisect_right(places, at) - 1
            out.append(
                Passage(
                    piece, numbers[bisect_right(starts, at) - 1], headings[above][1] if above >= 0 else ""
                )
            )
        start = following
    return out
