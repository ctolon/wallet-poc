"""Checks of what goes in, what tools return, and what comes out, also while an answer is being streamed.

The rules are the same everywhere: a pattern refuses a text, a pattern removes a part of it, a check of your own in
`own/` decides, or a model does (`models.py`). They reduce risk; approval and the action ledger are what actually prevents harm.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from wallet_assistant.agent_runtime.trace import note
from wallet_assistant.application.ports import RunContext, RunEvent
from wallet_assistant.config.settings import GuardrailSettings, ModelGuard
from wallet_assistant.domain.errors import ValidationFailed

log = logging.getLogger(__name__)
Place = Literal["input", "tools", "output"]
PLACES: tuple[Place, ...] = ("input", "tools", "output")
OVERLAP = (
    200  # characters that two parts of a long text share, so that what is cut in two is seen once in full
)
AT_ONCE = 4  # parts of one text a model is asked about at the same time
WITHHELD = "[a guardrail withheld this result]"
LONGEST_WORD = 400
_SECRETS = [
    re.compile(p, re.DOTALL)
    for p in (
        r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{20,}",  # OpenAI, Anthropic, Langfuse and others
        r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
        r"\bgh[pousr]_[A-Za-z0-9]{30,}",
        r"\bxox[abprs]-[A-Za-z0-9-]{10,}",
        r"\bAIza[A-Za-z0-9_-]{35}",
        r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",
    )
]


class Refused(Exception):
    """Raised by a check that refuses the whole text. The user reads `answer`, or guardrails.blocked_answer."""

    def __init__(self, answer: str | None = None) -> None:
        super().__init__(answer)
        self.answer = answer


Check = Callable[[str, RunContext], Awaitable[str]]


@dataclass(frozen=True)
class RegisteredCheck:
    name: str
    check: Check
    places: tuple[Place, ...]


class Checks(dict[str, RegisteredCheck]):
    def add(self, name: str, *, places: tuple[Place, ...] = PLACES) -> Callable[[Check], Check]:
        def register(check: Check) -> Check:
            if name in self:
                raise RuntimeError(f"two guards are called '{name}'")
            self[name] = RegisteredCheck(name, check, places)
            return check

        return register


@dataclass(frozen=True)
class About:
    """What a judge may need to know besides the text."""

    place: Place
    user_id: str
    question: str = ""  # what the user had asked, when the text is an answer


@dataclass(frozen=True)
class Verdict:
    blocked: bool
    category: str = ""
    reason: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    text: str | None = None  # what the text should become, if it is not blocked


class Judge(Protocol):
    """Has an opinion on a text. Whatever it raises counts as a failure, see `when_it_fails`."""

    async def judge(self, text: str, about: About) -> Verdict: ...


Count = Callable[[str, str, str], None]
"""Guard, place, verdict."""


def parts(text: str, size: int) -> list[str]:
    """All of the text, none of it cut off."""
    return [text[i : i + size] for i in range(0, max(len(text) - OVERLAP, 1), size - OVERLAP)]


def pieces(text: str, size: int) -> list[str]:
    """For who may change them: they share nothing, and are cut between words."""
    out = list[str]()
    while len(text) > size:
        cut = max(text.rfind(" ", size // 2, size), text.rfind("\n", size // 2, size)) + 1 or size
        out, text = [*out, text[:cut]], text[cut:]
    return [*out, text]


def redact_secrets(text: str) -> str:
    for pattern in _SECRETS:
        text = pattern.sub("[SECRET]", text)
    return text


REFUSED = "[This message was refused.]"


class Guards:
    """The rules of this installation, ready for use."""

    def __init__(
        self,
        settings: GuardrailSettings,
        checks: Checks,
        judges: Mapping[str, Judge] | None = None,
        count: Count | None = None,
    ) -> None:
        if unknown := set(settings.checks) - set(checks):
            raise RuntimeError(f"guardrails.checks names unknown guards: {', '.join(sorted(unknown))}")
        self.settings, self._judges = settings, judges or {}
        self.count: Count = count or (lambda guard, place, verdict: None)
        self._refuse: dict[Place, list[re.Pattern[str]]] = {
            "input": [re.compile(p) for p in settings.blocked_input],
            "tools": [],
            "output": [re.compile(p) for p in settings.blocked_output],
        }
        secrets = [(p, "[SECRET]", "redact_secrets") for p in _SECRETS] if settings.redact_secrets else []
        own = {
            place: [
                (re.compile(r.pattern), r.replacement, "redact") for r in settings.redact if place in r.places
            ]
            for place in PLACES
        }
        self.removes: dict[Place, list[tuple[re.Pattern[str], str, str]]] = {
            "input": own["input"], "tools": secrets + own["tools"], "output": secrets + own["output"]
        }  # fmt: skip
        self.checks = {p: [checks[n] for n in settings.checks if p in checks[n].places] for p in PLACES}

    def judges(self, own: Sequence[str]) -> dict[str, tuple[ModelGuard, Judge]]:
        """Those for every agent, and the ones an agent names for itself."""
        if missing := set(own) - set(self._judges):  # rather no run than one without its guard
            raise ValidationFailed(f"guardrails.models has no '{min(missing)}' any more")
        return {n: (s, self._judges[n]) for n, s in self.settings.models.items() if s.for_all or n in own}

    def active(self, place: Place) -> bool:
        return bool(self._refuse[place] or self.removes[place] or self.checks[place])

    def refuses(self, place: Place, text: str) -> bool:
        return any(p.search(text) for p in self._refuse[place])


class RunGuard:
    """The rules at work in one run."""

    def __init__(self, guards: Guards, run: RunContext, own: Sequence[str] = ()) -> None:
        self.guards, self.settings, self._run = guards, guards.settings, run
        self.judges = guards.judges(own)
        self.report: Callable[[RunEvent], None] = lambda event: None
        self._inputs: dict[str, str | Refused] = {}
        self._question = ""

    def judged(self, place: Place) -> bool:
        return any(place in s.places for s, _ in self.judges.values())

    def _tell(self, place: Place, rule: str, verdict: str, text: str) -> None:
        self.guards.count(rule, place, verdict)
        if verdict != "allowed":
            log.info("guardrail", extra={"place": place, "rule": rule, "verdict": verdict})
        note("guardrail", place=place, rule=rule, text=text)

    def answer(self, refused: Refused) -> str:
        return refused.answer or self.settings.blocked_answer

    def refuse(self, place: Place, text: str) -> None:
        if self.guards.refuses(place, text):
            self._tell(
                place,
                f"blocked_{place}",
                "refused",
                "the message was refused before the model saw it"
                if place == "input"
                else "the answer was stopped",
            )
            raise Refused

    async def passes(self, place: Place, text: str, before: str = "") -> str:
        """The text without what the rules remove, after the checks. Raises `Refused`. `before` is what an answer said just before."""
        for pattern, replacement, rule in self.guards.removes[place]:
            text, count = pattern.subn(lambda _, new=replacement: new, text)
            if count:
                self._tell(
                    place, rule, "changed", f"{count} {'part was' if count == 1 else 'parts were'} removed"
                )
        for c in self.guards.checks[place]:
            try:
                async with asyncio.timeout(self.settings.check_seconds):
                    changed = await c.check(text, self._run)
            except Refused:
                self._tell(place, c.name, "refused", "refused")
                raise
            except Exception:
                log.exception("a guard failed", extra={"rule": c.name, "place": place})
                if self.settings.when_a_check_fails == "refuse":
                    self._tell(place, c.name, "failed", "refused, because the check itself failed")
                    raise Refused from None
                continue
            if changed != text:
                self._tell(place, c.name, "changed", "changed the text")
            text = changed
        here = [(name, s, judge) for name, (s, judge) in self.judges.items() if place in s.places]
        for name, s, judge in here:  # one after the other, each gets what the last one made of the text
            if s.action == "change" and text.strip():
                text = await self._ask(name, s, judge, place, text)
        if text.strip():
            # The others all at once: together they take as long as the slowest.
            asked = [
                self._ask(name, s, judge, place, before + text)
                for name, s, judge in here
                if s.action != "change"
            ]
            for found in await asyncio.gather(*asked, return_exceptions=True):
                if isinstance(found, BaseException):
                    raise found
        return text

    async def _ask(self, name: str, s: ModelGuard, judge: Judge, place: Place, text: str) -> str:
        """The text to go on with."""
        about, free, started = (
            About(place, self._run.user_id, self._question if place == "output" else ""),
            asyncio.Semaphore(AT_ONCE),
            time.monotonic(),
        )

        async def one(part: str) -> Verdict:
            async with free:
                verdict = await judge.judge(part, about)
            if verdict.input_tokens or verdict.output_tokens:
                self.report(
                    RunEvent(
                        "usage",
                        {
                            "input_tokens": verdict.input_tokens,
                            "output_tokens": verdict.output_tokens,
                            "model_calls": 1,
                        },
                    )
                )
            return verdict

        cut = pieces(text, s.max_chars) if s.action == "change" else parts(text, s.max_chars)
        try:
            async with asyncio.timeout(s.timeout):
                verdicts = await asyncio.gather(*(one(p) for p in cut))
        except Exception as e:
            log.warning("a guard failed", extra={"rule": name, "place": place, "reason": type(e).__name__})
            refuses = s.when_it_fails == "refuse" and s.action != "flag"
            self._tell(
                place,
                name,
                "failed",
                f"{'refused, because' if refuses else 'let through, although'} the check itself failed ({type(e).__name__})",
            )
            if refuses:
                raise Refused(s.answer or None) from None
            return text
        took = f"{time.monotonic() - started:.2f} s"
        bad = next(
            (
                v
                for v in verdicts
                if v.blocked
                and not (v.category and {x.strip() for x in v.category.split(",")} <= set(s.ignore))
            ),
            None,
        )
        changed = (
            "".join(p if v.text is None else v.text for p, v in zip(cut, verdicts, strict=True))
            if s.action == "change"
            else text
        )
        if not bad and changed != text:
            self._tell(place, name, "changed", f"changed the text, {took}")
            return changed
        bad = bad or (
            next((v for v in verdicts if v.text is not None), None) if s.action != "change" else None
        )
        if not bad:
            self._tell(place, name, "allowed", f"passed, {took}")
            return text
        why = ": ".join(x for x in (bad.category, bad.reason) if x)
        if s.action == "flag":
            self._tell(place, name, "flagged", f"flagged and let through, {took}. {why}")
            return text
        self._tell(place, name, "refused", f"refused, {took}. {why}")
        raise Refused(s.answer or None)

    async def incoming(self, text: str) -> str:
        """Asked again when a run goes on after a stop, so an answer counts for the whole run."""
        if text not in self._inputs:
            self._question = text
            try:
                self.refuse("input", text)
                clean = await self.passes("input", text)
                self._inputs[text] = self._inputs[clean] = clean
            except Refused as e:
                self._inputs[text] = e
        found = self._inputs[text]
        if isinstance(found, Refused):
            raise found
        return found

    async def cleaned(self, text: str) -> str:
        """For the history: neither a refused message nor what a rule removes is kept there. Refusing is up to the harness."""
        try:
            return await self.incoming(text)
        except Refused as e:
            self._inputs[REFUSED] = e
            return REFUSED

    def known(self) -> dict[str, Any]:
        """What another process needs, so that it neither asks a second time nor lets a refused message through."""
        refused = self._inputs.get(REFUSED)
        return {
            "question": self._question,
            "passed": [k for k, v in self._inputs.items() if not isinstance(v, Refused)],
            "refused": isinstance(refused, Refused),
            "answer": refused.answer if isinstance(refused, Refused) else None,
        }

    def remember(self, known: dict[str, Any]) -> None:
        self._question = known["question"]
        self._inputs |= {text: text for text in known["passed"]}
        if known["refused"]:
            self._inputs[REFUSED] = Refused(known["answer"])

    async def result(self, text: str) -> str:
        try:
            return await self.passes("tools", text)
        except Refused as e:
            return e.answer or WITHHELD

    def stream(self) -> StreamGuard | None:
        return StreamGuard(self) if self.guards.active("output") or self.judged("output") else None


class StreamGuard:
    """Checks an answer while it is written. What it lets through is what the user sees and what is saved.

    It holds back the last `hold_chars`, and never cuts a word or a match in two. Models get `judge_chars` at a time, up to
    the end of a sentence if there is one, together with as much of what came before. With `output: whole` nothing is sent
    until the whole answer has passed.
    """

    def __init__(self, guard: RunGuard) -> None:
        self._guard, self._rules, self._s = guard, guard.guards, guard.settings
        self._held, self._sent = "", ""
        self._judged = guard.judged("output")
        self.refused = False

    def _cut(self) -> int:
        """Up to where the text can go on."""
        hold, held = self._s.hold_chars, self._held
        # Own checks may cost something, so they get longer pieces.
        least = self._s.judge_chars if self._judged else hold if self._rules.checks["output"] else 0
        if len(held) <= hold + least:
            return 0
        end = len(held) - hold
        sentence = (
            max(held.rfind(mark, 0, end) for mark in (". ", "? ", "! ", "\n")) + 1 if self._judged else 0
        )
        cut = (
            sentence if sentence > least // 2 else max(held.rfind(" ", 0, end), held.rfind("\n", 0, end)) + 1
        )
        if not cut and end > LONGEST_WORD:  # languages that do not put spaces between words
            cut = end
        spans = [m.span() for p, _, _ in self._rules.removes["output"] for m in p.finditer(held)]
        while crossing := [a for a, b in spans if a < cut and (cut < b or b == len(held))]:
            cut = min(crossing)
        return cut

    async def feed(self, text: str) -> str:
        if self.refused:
            return ""
        self._held += text
        if self._s.output == "whole":
            return ""
        return await self._release(self._cut())

    async def flush(self) -> str:
        return "" if self.refused else await self._release(len(self._held))

    async def _release(self, cut: int) -> str:
        try:
            self._guard.refuse("output", self._sent[-self._s.hold_chars :] + self._held)
            if not cut:
                return ""
            head, self._held = self._held[:cut], self._held[cut:]
            out = await self._guard.passes(
                "output", head, self._sent[-self._s.judge_chars :] if self._judged else ""
            )
        except Refused as e:
            self.refused, self._held = True, ""
            return ("\n\n" if self._sent else "") + self._guard.answer(e)
        self._sent = (self._sent + out)[-max(2 * self._s.hold_chars + 1, self._s.judge_chars) :]
        return out


current_guard: ContextVar[RunGuard | None] = ContextVar("guard", default=None)
