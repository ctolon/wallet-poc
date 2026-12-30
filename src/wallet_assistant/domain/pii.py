"""Detection and reversible tokenisation of personal data."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Iterable


def luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def tckn_ok(value: str) -> bool:
    if len(value) != 11 or not value.isdigit() or value[0] == "0":
        return False
    d = [int(c) for c in value]
    tenth = (sum(d[0:9:2]) * 7 - sum(d[1:8:2])) % 10
    return d[9] == tenth and d[10] == sum(d[:10]) % 10


def normalize_iban(value: str) -> str:
    return re.sub(r"[\s-]", "", value).upper()


def iban_ok(value: str) -> bool:
    v = normalize_iban(value)
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", v) or (v.startswith("TR") and len(v) != 26):
        return False
    return int("".join(str(int(c, 36)) for c in v[4:] + v[:4])) % 97 == 1


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value)


def _card_ok(value: str) -> bool:
    digits = _digits(value)
    return len(digits) >= 13 and luhn_ok(digits)


# The start of a word, or the text right after an escaped line break: inside JSON "\\nTR33..." has no word boundary.
_START = r"(?:(?<![A-Za-z0-9_])|(?<=\\[nrt]))"

# Order matters: longer, stricter formats claim their text before looser ones. IBANs need no valid
# checksum here because a mistyped IBAN is still personal data.
_DETECTORS: list[tuple[str, re.Pattern[str], Callable[[str], bool], Callable[[str], str]]] = [
    ("EMAIL", re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), lambda v: True, str.lower),
    ("IBAN", re.compile(_START + r"TR\d{2}(?:[ -]?\d){22}\b", re.IGNORECASE), lambda v: True, normalize_iban),
    ("IBAN", re.compile(_START + r"[A-Z]{2}\d{2}(?:[ -]?[A-Z0-9]){11,30}\b"), iban_ok, normalize_iban),
    ("CARD", re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)"), _card_ok, _digits),
    (
        "PHONE",
        re.compile(
            r"(?<![\d+])(?:(?:\+|00)?90[ .-]?|0[ .-]?)?\(?5\d{2}\)?[ .-]?\d{3}[ .-]?\d{2}[ .-]?\d{2}(?!\d)"
        ),
        lambda v: True,
        _digits,
    ),
    ("TCKN", re.compile(r"(?<!\d)[1-9]\d{10}(?!\d)"), tckn_ok, str),
]
_TOKEN = re.compile(r"<[A-Z][A-Z_]*_\d+>")
_MAX_TOKEN = 40


def _replace(text: str, make: Callable[[str, str, Callable[[str], str]], str]) -> str:
    """Replace every detected value with `make(kind, value, normaliser)`."""
    for kind, pattern, valid, norm in _DETECTORS:
        out, done, pos = [], 0, 0
        while m := pattern.search(text, pos):
            # A pattern may run on into a neighbouring number or word ("4111... 12/27"), so when the whole
            # match is not valid, shorter ones that end at a separator are tried, and then later starts.
            raw = m.group()
            ends = [len(raw), *(i for i in range(len(raw) - 1, 0, -1) if raw[i] in " -")]
            end = next((e for e in ends if valid(raw[:e])), None)
            if end is None:
                pos = m.start() + 1
                continue
            out += [text[done : m.start()], make(kind, raw[:end], norm)]
            done = pos = m.start() + end
        text = "".join([*out, text[done:]])
    return text


def redact(text: str) -> str:
    """Irreversibly remove personal data. For logs, traces and audit records."""
    return _replace(text, lambda kind, raw, norm: f"[{kind}]")


Find = Callable[[str], Awaitable[Iterable[tuple[str, str]]]]
"""Kinds and values in a text that no pattern can tell, such as names."""


class PiiVault:
    """Swaps personal data for tokens and back.

    One vault lives for one run, in memory only. Checkpoints hold the original (encrypted) text, so a
    later run rebuilds an equivalent mapping and no lookup table has to be stored.
    """

    def __init__(self, find: Find | None = None) -> None:
        self._by_value: dict[tuple[str, str], str] = {}
        self._by_token: dict[str, str] = {}
        self._find, self._found, self._any = find, dict[str, str](), re.compile(r"(?!)")

    async def learn(self, texts: Iterable[str]) -> None:
        """Look for names in what is about to be masked. From then on they are masked wherever they appear."""
        if not self._find:
            return
        known = len(self._found)
        for found in await asyncio.gather(*(self._find(t) for t in dict.fromkeys(texts) if t.strip())):
            self._found |= {value: kind for kind, value in found}
        if len(self._found) > known:
            self._any = re.compile(
                r"(?<!\w)(?:"
                + "|".join(re.escape(v) for v in sorted(self._found, key=len, reverse=True))
                + r")(?!\w)"
            )

    def mask(self, text: str) -> str:
        return self._any.sub(
            lambda m: self._token(self._found[m.group()], m.group(), str), _replace(text, self._token)
        )

    def _token(self, kind: str, raw: str, norm: Callable[[str], str]) -> str:
        key = (kind, norm(raw))
        if key not in self._by_value:
            token = f"<{kind}_{sum(k == kind for k, _ in self._by_value) + 1}>"
            self._by_value[key] = token
            self._by_token[token] = raw
        return self._by_value[key]

    def unmask(self, text: str) -> str:
        return _TOKEN.sub(lambda m: self._by_token.get(m.group(), m.group()), text)

    def map(self, value: object, fn: Callable[[str], str]) -> object:
        """Apply `fn` to every string inside a JSON-like value."""
        if isinstance(value, str):
            return fn(value)
        if isinstance(value, dict):
            return {k: self.map(v, fn) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [self.map(v, fn) for v in value]
        return value


class StreamUnmasker:
    """Unmasks streamed text, holding back a tail that could be the start of a token."""

    def __init__(self, vault: PiiVault) -> None:
        self._vault = vault
        self._buf = ""

    def feed(self, text: str) -> str:
        self._buf += text
        cut = self._buf.rfind("<")
        open_tail = cut >= 0 and ">" not in self._buf[cut:] and len(self._buf) - cut < _MAX_TOKEN
        ready, self._buf = (self._buf[:cut], self._buf[cut:]) if open_tail else (self._buf, "")
        return self._vault.unmask(ready)

    def flush(self) -> str:
        ready, self._buf = self._buf, ""
        return self._vault.unmask(ready)
