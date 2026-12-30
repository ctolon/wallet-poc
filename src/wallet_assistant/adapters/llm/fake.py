"""A scripted model for development and tests. It follows keywords, needs no network, and never leaves the process."""

from __future__ import annotations

import json
import re
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, ClassVar

from pydantic_ai.messages import (
    BinaryContent,
    ModelMessage,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import (
    AgentInfo,
    DeltaThinkingPart,
    DeltaToolCall,
    DeltaToolCalls,
    FunctionModel,
)

from wallet_assistant.domain.models import new_id

_TO = re.compile(r"<EMAIL_\d+>|[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_QUOTED = re.compile(r'"([^"]+)"')
_USE = re.compile(r"\buse (\w+)\s*(.*)", re.DOTALL)
_NAME = re.compile(r"\b(?:hello world|hello)\s+(?:to\s+)?([A-Z]\w+)", re.IGNORECASE)
# Pydantic AI marks where a text comes from. A real model reads these marks; this one only follows keywords.
_SKILL = '<system><pyai:context id="capability:'
_FRAME = ("<system", "<pyai:data", "</pyai:data>")

Reply = str | tuple[str, dict[str, Any]]


def _readable(text: str) -> str:
    """Tool results as a model would put them, for the ones that users see most."""
    try:
        data = json.loads(text)
    except ValueError:
        return text
    if isinstance(data, list) and data and isinstance(data[0], dict) and "document_id" in data[0]:
        return str(data[0]["text"])
    if isinstance(data, dict) and "greeting" in data:
        return str(data["greeting"])
    if isinstance(data, dict) and "reference" in data:
        return f"Done. Reference: **{data['reference']}**"
    return text


def _sample(schema: dict[str, Any], text: str) -> Any:
    """A value that fits a JSON Schema."""
    if "enum" in schema:
        return schema["enum"][0]
    match schema.get("type"):
        case "object":
            return {k: _sample(v, text) for k, v in schema.get("properties", {}).items()}
        case "array":
            return []
        case "integer" | "number":
            return 1
        case "boolean":
            return True
    return text


@dataclass(frozen=True)
class Sent:
    """One message as the model received it."""

    role: str
    text: str


def _sent(messages: list[ModelMessage], instructions: str | None) -> list[Sent]:
    out = [Sent("system", instructions)] if instructions else []
    for m in messages:
        for p in m.parts:
            if isinstance(p, UserPromptPart):
                items = [p.content] if isinstance(p.content, str) else p.content
                texts = [str(getattr(x, "content", x)) for x in items if not isinstance(x, BinaryContent)]
                images = "".join(f" [{x.media_type}]" for x in items if isinstance(x, BinaryContent))
                if images:  # one message, as the user sent it
                    texts = [*texts[:-1], (texts[-1] if texts else "") + images]
                out += [Sent("user", x) for x in texts]
            elif isinstance(p, TextPart):
                out.append(Sent("assistant", p.content))
            elif isinstance(p, ToolCallPart):
                out.append(Sent("assistant", f"{p.tool_name}({p.args_as_json_str()})"))
            elif isinstance(p, ToolReturnPart):
                out.append(Sent("tool", p.model_response_str(wrap_if_error=False)))
    # A loaded skill arrives in such a mark as well; it is an instruction.
    out = [Sent("system", m.text) if m.text.startswith(_SKILL) else m for m in out]
    return [m for m in out if m.role == "system" or not m.text.startswith(_FRAME)]


def _verdict(asked: str, text: str) -> str:
    """What a guard of guardrails.models hears."""
    if "talk nonsense" in text:
        return "I would rather not say."
    blocked = "pick a lock" in text
    return json.dumps(
        {
            "id": re.findall(r"<text-(\w+)>", asked)[0],
            "verdict": "block" if blocked else "allow",
            "category": "crime" if blocked else "",
            "reason": "scripted",
        }
    )


class ScriptedChatModel(FunctionModel):
    # What the model was sent, newest last. Tests use it to prove what leaves the system.
    seen: ClassVar[deque[list[Sent]]] = deque(maxlen=200)
    offered: ClassVar[deque[list[str]]] = deque(maxlen=200)  # names of the tools in each request

    def __init__(self) -> None:
        super().__init__(stream_function=self._stream, model_name="scripted")

    @asynccontextmanager
    async def request_stream(
        self, messages: list[ModelMessage], *args: Any, **kwargs: Any
    ) -> AsyncGenerator[Any]:
        """Counts what it was sent, as real models do: the limits of a conversation depend on it."""
        async with super().request_stream(messages, *args, **kwargs) as stream:
            stream.usage.input_tokens += sum(len(m.text) for m in _sent(messages, None)) // 4
            yield stream

    def _reply(self, sent: list[Sent], info: AgentInfo) -> Reply:
        """The answer, or a tool to call with its arguments."""
        tools = {t.name: t.parameters_json_schema for t in info.function_tools}
        self.seen.append(sent)
        self.offered.append([*tools, *(t.name for t in info.output_tools)])
        talk = [m for m in sent if m.role != "system"] or sent
        last, text = talk[-1], talk[-1].text
        question = next((m.text for m in reversed(sent) if m.role == "user"), "")
        if sent[0].text.startswith("You are a safety check"):
            return _verdict(sent[0].text, text)
        if info.output_tools and info.output_tools[0].name == "verdict":  # satisfied unless it is a draft
            good = "first draft" not in question or "revised" in question
            return "verdict", {"passed": good, "gap": "" if good else "it is a draft"}
        if not tools and "summar" in "".join(m.text for m in sent if m.role == "system").lower():
            return "Summary: an earlier conversation."
        if "repeat the call" in question and "hello_world" in tools and "Change your approach" not in text:
            return "hello_world", {"name": "again"}
        if last.role != "tool":
            if (use := _USE.search(question)) and use[1] in tools:  # "use <tool> <text>" calls any tool
                given = (
                    json.loads(use[2]) if use[2].startswith("{") else {}
                )  # or "use <tool> {"argument": "value"}"
                return use[1], given or _sample({"type": "object", **tools[use[1]]}, use[2])
            if chosen := self._choose(question, tools):
                return chosen
        answer = _readable(text) if last.role == "tool" else f"Echo: {text}"
        if info.output_tools and not info.allow_text_output:  # an answer has to follow a schema
            wanted = info.output_tools[0]
            return wanted.name, _sample(wanted.parameters_json_schema, answer)
        return answer

    @staticmethod
    def _choose(question: str, names: dict[str, Any]) -> Reply | None:
        lower = question.lower()

        def wants(*words: str) -> bool:
            return any(w in lower for w in words)

        path = next((w for w in question.split() if w.startswith("/")), "/note.txt")
        if wants("crash the model"):
            raise RuntimeError("scripted failure")
        if wants("ask me") and "ask_user" in names:
            return "ask_user", {"question": "Which colour?", "options": ["red", "blue"]}
        if wants("message"):
            to, quoted = _TO.search(question), _QUOTED.search(question)
            if "send_message" in names and to and quoted:
                return "send_message", {"to": to[0], "text": quoted[1]}
            if "task" in names and to:
                return "task", {"task": question, "agent_name": "writer"}
        if wants("hello world") and "hello_world" in names:
            name = _NAME.search(question)
            return "hello_world", {"name": name[1] if name else "world"}
        if wants("recall") and "search_conversations" in names:
            return "search_conversations", {"query": question}
        if wants("remember") and "save_memory" in names:
            return "save_memory", {"text": question}
        if wants("plan") and "write_plan" in names:
            return "write_plan", {"items": [{"content": question, "status": "in_progress"}]}
        if wants("write file", "dosya yaz") and "write_file" in names:
            return "write_file", {"path": path, "content": question}
        if wants("read file", "dosya oku") and "read_file" in names:
            return "read_file", {"path": path}
        if wants("load skill") and "load_capability" in names:
            return "load_capability", {"id": question.split("load skill", 1)[1].strip()}
        if wants("run javascript") and "run_javascript" in names:
            return "run_javascript", {"code": question.split("run javascript", 1)[1].strip()}
        if wants("run code") and "run_code" in names:
            return "run_code", {"code": question.split("run code", 1)[1].strip()}
        if wants("run command") and "run_command" in names:
            return "run_command", {"command": question.split("run command", 1)[1].strip()}
        if wants("ask peer") and (
            peer := next((n for n in names if n.startswith("ask_") and n != "ask_user"), None)
        ):
            return peer, {"message": question.replace("ask peer", "").strip()}
        if "?" in question and "search_knowledge" in names:
            return "search_knowledge", {"query": question}
        return None

    async def _stream(
        self, messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | DeltaToolCalls | dict[int, DeltaThinkingPart]]:
        reply = self._reply(_sent(messages, info.instructions), info)
        if "think" in next((m.text for m in reversed(_sent(messages, None)) if m.role == "user"), "").lower():
            for word in ("The user ", "wants ", "an answer."):
                yield {9: DeltaThinkingPart(content=word)}
        if isinstance(reply, str):
            for i in range(0, len(reply), 5):  # small pieces, so tokens such as <EMAIL_1> arrive split
                yield reply[i : i + 5]
            return
        name, args = reply
        text = json.dumps(args, ensure_ascii=False)
        yield {0: DeltaToolCall(name, "", tool_call_id=f"call_{new_id()}")}
        for i in range(0, len(text), 7):
            yield {0: DeltaToolCall(json_args=text[i : i + 7])}
