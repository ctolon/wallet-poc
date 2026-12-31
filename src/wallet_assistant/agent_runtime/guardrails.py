"""Puts the guards of `guards/` around Pydantic AI. Answers are checked where they are made, in model.py."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ToolReturn
from pydantic_ai_harness import GuardrailResult, InputGuardrail, ToolGuardrail
from pydantic_ai_harness.guardrails import ToolResultInfo

from wallet_assistant.agent_runtime.guards import Refused, RunGuard, current_guard
from wallet_assistant.agent_runtime.tools.base import to_json


async def _incoming(prompt: str) -> GuardrailResult:
    if guard := current_guard.get():
        try:
            await guard.incoming(prompt)
        except Refused as e:
            return GuardrailResult.block(guard.answer(e))
    return GuardrailResult.allow()


async def _clean(guard: RunGuard, value: Any) -> Any:
    if isinstance(value, str):
        return await guard.result(value)
    if isinstance(value, ToolReturn):
        content = value.content
        if isinstance(content, Sequence) and not isinstance(content, str):
            content = [await _clean(guard, x) if isinstance(x, str) else x for x in content]
        else:
            content = await _clean(guard, content)
        return replace(value, return_value=await _clean(guard, value.return_value), content=content)
    if isinstance(
        value, dict | list
    ):  # structured results: the same object, or its text without what was removed
        text = to_json(value)
        clean = await guard.result(text)
        return value if clean == text else clean
    return value


async def _result(info: ToolResultInfo) -> GuardrailResult:
    guard = current_guard.get()
    clean = await _clean(guard, info.result) if guard else info.result
    return GuardrailResult.allow() if clean == info.result else GuardrailResult.replace(clean)


def guardrails() -> list[AbstractCapability[Any]]:
    return [
        InputGuardrail(_incoming, id="guard_input"),
        ToolGuardrail(result_guard=_result, id="guard_results"),
    ]
