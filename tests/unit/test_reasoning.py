"""A model gets its own thinking back within one answer, if llm.models says so."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, ThinkingPart
from pydantic_ai.models.function import AgentInfo, DeltaThinkingPart, DeltaToolCall, FunctionModel

from wallet_assistant.agent_runtime.model import guarded, kept_reasoning
from wallet_assistant.config.settings import Backoff

RETRY = Backoff(first_seconds=0.01, max_seconds=0.01)


@pytest.mark.parametrize("keep", [True, False])
async def test_thinking_comes_back_after_a_tool_call(keep: bool) -> None:
    asked: list[list[ModelMessage]] = []

    async def answer(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
        asked.append(messages)
        if len(asked) == 1:
            yield {0: DeltaThinkingPart(content="The user ", signature="s1")}
            yield {0: DeltaThinkingPart(content="wants a look")}
            yield {1: DeltaToolCall("look", "{}", tool_call_id="c1")}
        else:
            yield "done"

    agent = Agent(guarded([(FunctionModel(stream_function=answer), False, keep)], 0, RETRY))

    @agent.tool_plain
    def look() -> str:
        return "seen"

    kept_reasoning.set({})
    result = await agent.run("hi")
    assert result.output == "done"

    def thoughts(messages: list[ModelMessage]) -> list[tuple[str, str | None]]:
        return [
            (x.content, x.signature)
            for m in messages
            if isinstance(m, ModelResponse)
            for x in m.parts
            if isinstance(x, ThinkingPart)
        ]

    assert thoughts(asked[1]) == ([("The user wants a look", "s1")] if keep else [])
    assert not thoughts(result.all_messages())  # what is saved has none
    kept_reasoning.set({("another-model", "c1"): [ThinkingPart("secret")]})
    asked[:] = [[]]
    await agent.run("go on", message_history=result.all_messages())
    assert not thoughts(asked[1])  # that of another model stays away
