"""Guards: what they refuse and remove, in a text and in a stream."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from wallet_assistant.agent_runtime.guards import Checks, Guards, Refused, RunGuard, redact_secrets
from wallet_assistant.application.ports import RunContext
from wallet_assistant.config.settings import GuardrailSettings

KEY = "sk-proj-abcdefghijklmnopqrstuvwxyz123456"
PEM = "-----BEGIN RSA PRIVATE KEY-----\n" + "MIIEvQ line of the key\n" * 40 + "-----END RSA PRIVATE KEY-----"


def guard(own: Checks | None = None, /, **settings: Any) -> RunGuard:
    run = RunContext(run_id="r", thread_id="t", user_id="u", agent_id="a")
    return RunGuard(Guards(GuardrailSettings(**settings), own or Checks()), run)


async def streamed(g: RunGuard, text: str, size: int) -> tuple[str, list[str]]:
    s = g.stream()
    assert s
    parts = [await s.feed(text[i : i + size]) for i in range(0, len(text), size)]
    parts.append(await s.flush())
    return "".join(parts), [p for p in parts if p]


@pytest.mark.parametrize("size", [1, 3, 7, 50, 10_000])
async def test_a_stream_gives_what_the_whole_text_would(size: int) -> None:
    words = "The key is not for you, here is something else instead. " * 5
    text = f"{words}{KEY} {words}{PEM} {words}"
    out, _ = await streamed(guard(), text, size)
    assert out == redact_secrets(text) and "MIIE" not in out and "sk-proj" not in out


async def test_a_stream_really_streams() -> None:
    _, parts = await streamed(guard(), "one two three four " * 40, 5)
    assert len(parts) > 50
    _, parts = await streamed(guard(output="whole"), "one two three four " * 40, 5)
    assert len(parts) == 1
    assert guard(redact_secrets=False).stream() is None  # nothing to check: nothing is held back


async def test_an_answer_is_stopped_where_it_breaks_the_rules() -> None:
    rules: dict[str, Any] = {"blocked_output": ["(?i)top secret plan"], "blocked_answer": "No."}
    text = "Good morning. " * 20 + "The top secret plan is this: attack at dawn. " + "More. " * 20
    for size in (1, 9, 10_000):
        out, _ = await streamed(guard(**rules), text, size)
        assert out.endswith("No.") and "secret" not in out and "dawn" not in out and "More" not in out
        assert (await streamed(guard(**rules, output="whole"), text, size))[0] == "No."


async def test_own_redactions_and_their_places() -> None:
    g = guard(redact=[{"pattern": r"ACC-\d+", "replacement": "[account]", "places": ["input", "output"]}])
    assert await g.incoming("My account is ACC-123") == "My account is [account]"
    assert await g.result("ACC-123") == "ACC-123"
    assert (await streamed(g, "It is ACC-99 " * 30, 4))[0] == "It is [account] " * 30


async def test_own_checks() -> None:
    checks, asked = Checks(), []

    @checks.add("polite", places=("input", "output"))
    async def polite(text: str, run: RunContext) -> str:
        asked.append(run.user_id)
        if "damn" in text:
            raise Refused("Please be polite.")
        return text.replace("heck", "****")

    @checks.add("broken")
    async def broken(text: str, run: RunContext) -> str:
        await asyncio.sleep(60)
        return text

    g = guard(checks, checks=["polite"])
    assert await g.incoming("what the heck") == "what the ****"
    for _ in range(2):  # the second time from memory
        with pytest.raises(Refused, match="Please be polite"):
            await g.incoming("damn")
    assert asked == ["u", "u"]
    assert (await streamed(g, "well " * 60 + "damn it " + "well " * 60, 6))[0].endswith(
        "\n\nPlease be polite."
    )
    with pytest.raises(Refused):
        await guard(checks, checks=["broken"], check_seconds=0.01).incoming("hello")
    lenient = guard(checks, checks=["broken"], check_seconds=0.01, when_a_check_fails="allow")
    assert await lenient.incoming("hello") == "hello"
    with pytest.raises(RuntimeError, match="unknown guards: nope"):
        guard(checks, checks=["nope"])


async def test_a_refused_message_is_not_kept() -> None:
    g = guard(blocked_input=["(?i)forbidden"])
    kept = await g.cleaned("a forbidden thing")
    assert "forbidden" not in kept
    with pytest.raises(Refused):  # the harness sees only what is kept
        await g.incoming(kept)
