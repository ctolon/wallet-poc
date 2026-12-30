"""Model adapters over HTTP, against servers that speak the real OpenAI and Anthropic wire formats."""

from __future__ import annotations

import json
import socket
import threading
import time
from typing import Any

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from tests.conftest import IBAN, running

requests: list[tuple[str, dict[str, Any], dict[str, str]]] = []
server_app = FastAPI()


def _event(data: Any, name: str | None = None) -> str:
    return (f"event: {name}\n" if name else "") + f"data: {json.dumps(data)}\n\n"


@server_app.post("/v1/chat/completions")
async def openai_chat(request: Request) -> Any:
    body = await request.json()
    requests.append(("openai", body, dict(request.headers)))
    last = body["messages"][-1]

    def chunk(delta: dict[str, Any], finish: str | None = None) -> str:
        return _event(
            {
                "id": "c",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "m",
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }
        )

    def reply() -> Any:
        yield chunk({"role": "assistant", "content": ""})
        if last["role"] == "tool":
            for piece in ("Your number ", "<IB", "AN_1> ", "is ready"):
                yield chunk({"content": piece})
            yield chunk({}, "stop")
        else:
            call = {
                "index": 0,
                "id": "call_1",
                "type": "function",
                "function": {"name": "hello_world", "arguments": ""},
            }
            yield chunk({"tool_calls": [call]})
            for piece in ('{"na', 'me": "Ada"}'):
                yield chunk({"tool_calls": [{"index": 0, "function": {"arguments": piece}}]})
            yield chunk({}, "tool_calls")
        yield _event(
            {
                "id": "c",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "m",
                "choices": [],
                "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
            }
        )
        yield "data: [DONE]\n\n"

    return StreamingResponse(reply(), media_type="text/event-stream")


@server_app.post("/v1/responses")
async def openai_responses(request: Request) -> Any:
    body = await request.json()
    requests.append(("responses", body, dict(request.headers)))
    done = any(x.get("type") == "function_call_output" for x in body["input"])
    ids = {"id": "resp_1", "object": "response", "created_at": 1, "model": "gpt", "parallel_tool_calls": True}
    rest = {"tool_choice": "auto", "tools": [], "error": None, "incomplete_details": None, "metadata": {}}
    message = {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed", "content": []}
    call = {
        "type": "function_call",
        "id": "fc_1",
        "call_id": "call_1",
        "name": "hello_world",
        "status": "completed",
    }
    text, arguments = "Your number <IBAN_1> is ready", '{"name": "Ada"}'
    part = {"type": "output_text", "text": text, "annotations": []}
    item = {**message, "content": [part]} if done else {**call, "arguments": arguments}
    at = {"item_id": item["id"], "output_index": 0}

    def reply() -> Any:
        number = 0

        def event(name: str, /, **data: Any) -> str:
            nonlocal number
            number += 1
            return _event({"type": name, "sequence_number": number, **data}, name)

        yield event("response.created", response={**ids, **rest, "status": "in_progress", "output": []})
        if done:
            place = {**at, "content_index": 0}
            yield event(
                "response.output_item.added", output_index=0, item={**message, "status": "in_progress"}
            )
            yield event("response.content_part.added", **place, part={**part, "text": ""})
            for piece in ("Your number ", "<IB", "AN_1> ", "is ready"):
                yield event("response.output_text.delta", **place, delta=piece, logprobs=[])
            yield event("response.output_text.done", **place, text=text, logprobs=[])
            yield event("response.content_part.done", **place, part=part)
        else:
            yield event("response.output_item.added", output_index=0, item={**call, "arguments": ""})
            for piece in ('{"na', 'me": "Ada"}'):
                yield event("response.function_call_arguments.delta", **at, delta=piece)
            yield event(
                "response.function_call_arguments.done", **at, name="hello_world", arguments=arguments
            )
        yield event("response.output_item.done", output_index=0, item=item)
        used = {"input_tokens": 7, "output_tokens": 3, "total_tokens": 10}
        details = {
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0},
        }
        final = {**ids, **rest, "status": "completed", "output": [item], "usage": {**used, **details}}
        yield event("response.completed", response=final)

    return StreamingResponse(reply(), media_type="text/event-stream")


@server_app.post("/v1/messages")
async def anthropic_messages(request: Request) -> Any:
    body = await request.json()
    requests.append(("anthropic", body, dict(request.headers)))
    done = any(
        b.get("type") == "tool_result"
        for m in body["messages"]
        if isinstance(m["content"], list)
        for b in m["content"]
    )

    def reply() -> Any:
        usage = {"input_tokens": 7, "output_tokens": 1}
        yield _event(
            {
                "type": "message_start",
                "message": {
                    "id": "m",
                    "type": "message",
                    "role": "assistant",
                    "model": "c",
                    "content": [],
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": usage,
                },
            },
            "message_start",
        )
        block = (
            {"type": "text", "text": ""}
            if done
            else {"type": "tool_use", "id": "toolu_1", "name": "hello_world", "input": {}}
        )
        yield _event(
            {"type": "content_block_start", "index": 0, "content_block": block}, "content_block_start"
        )
        for piece in ("Number <IBA", "N_1> is ready") if done else ('{"name"', ': "Ada"}'):
            delta = (
                {"type": "text_delta", "text": piece}
                if done
                else {"type": "input_json_delta", "partial_json": piece}
            )
            yield _event({"type": "content_block_delta", "index": 0, "delta": delta}, "content_block_delta")
        yield _event({"type": "content_block_stop", "index": 0}, "content_block_stop")
        yield _event(
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn" if done else "tool_use", "stop_sequence": None},
                "usage": {"input_tokens": 7, "output_tokens": 3},
            },
            "message_delta",
        )
        yield _event({"type": "message_stop"}, "message_stop")

    return StreamingResponse(reply(), media_type="text/event-stream")


@server_app.post("/broken/v1/chat/completions")
async def broken() -> Any:
    return JSONResponse({"error": {"message": "overloaded"}}, 503)


@server_app.post("/v1/embeddings")
async def embeddings(request: Request) -> Any:
    body = await request.json()
    requests.append(("embeddings", body, {}))
    return {
        "object": "list",
        "model": "e",
        "data": [
            {"object": "embedding", "index": i, "embedding": [0.1, 0.2]} for i in range(len(body["input"]))
        ],
        "usage": {"prompt_tokens": 1, "total_tokens": 1},
    }


@pytest.fixture(scope="module")
def llm_url() -> Any:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(server_app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(10)


def models(url: str) -> dict[str, Any]:
    v1, key = {"base_url": f"{url}/v1"}, "secret-key"
    return {
        "default": {"provider": "openai", "model": "gpt", "api_key": key, **v1},
        "vllm": {"provider": "vllm", "model": "qwen", **v1},
        "litellm": {"provider": "litellm", "model": "any", "api_key": key, **v1},
        "compatible": {"provider": "openai_compatible", "model": "any", "external": False, **v1},
        "anthropic": {"provider": "anthropic", "model": "claude-sonnet-5-6", "api_key": key, "base_url": url},
        "broken": {
            "provider": "vllm",
            "model": "x",
            "base_url": f"{url}/broken/v1",
            "max_retries": 0,
            "external": True,
        },
    }


async def ask(settings: Any, user: str, **config: Any) -> dict[str, Any]:
    async with running(settings, worker=False) as api:
        body = {
            "slug": f"m-{user}",
            "name": "m",
            "config": {"system_prompt": "S", "tools": ["hello_world"], **config},
        }
        assert (await api.http.post("/v1/agents", headers=api.admin, json=body)).status_code == 201
        return await api.ask(api.as_(user), f"{IBAN} please", body["slug"])


async def test_names_do_not_reach_an_external_model(
    make_settings: Any, llm_url: str, user: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wallet_assistant.adapters.presidio import NameFinder

    async def looked(self: Any, text: str) -> list[tuple[str, str]]:
        return [("PERSON", "Ada")] if "Ada" in text else []

    monkeypatch.setattr(NameFinder, "_ask", looked)
    requests.clear()
    settings = make_settings(llm={"models": models(llm_url)}, names={"url": "http://names"})
    run = await ask(settings, user, model="litellm", system_prompt="You work for Ada.")
    assert run["status"] == "succeeded", run["error"]
    sent = [json.dumps(r[1]) for r in requests]
    assert (
        len(sent) == 2
        and not any("Ada" in s for s in sent)
        and "PERSON_1" in sent[0]
        and "Hello, <PERSON_1>!" in sent[1]
    )
    assert IBAN in run["output"]


@pytest.mark.parametrize("alias", ["default", "vllm", "litellm", "compatible", "anthropic"])
async def test_provider_round_trip(make_settings: Any, llm_url: str, user: str, alias: str) -> None:
    requests.clear()
    run = await ask(make_settings(llm={"models": models(llm_url)}), user, model=alias)
    assert run["status"] == "succeeded", run["error"]
    external = alias not in ("vllm", "compatible")
    assert (IBAN in run["output"]) is external  # only a masked conversation has a token to restore
    first, second = requests[0], requests[1]
    assert first[0] == {"anthropic": "anthropic", "default": "responses"}.get(alias, "openai")
    if alias == "default":
        assert first[1]["store"] is False  # OpenAI keeps nothing
    assert (IBAN in json.dumps(first[1])) is not external and (IBAN in json.dumps(second[1])) is not external
    assert "Hello, Ada!" in json.dumps(
        second[1], ensure_ascii=False
    )  # the tool result went back to the model
    assert first[1]["max_tokens" if alias != "default" else "max_output_tokens"] == 2048
    names = [t.get("name") or t["function"]["name"] for t in first[1]["tools"]]
    assert "hello_world" in names and not {"run_command", "write_file", "edit_file", "task"} & set(names)
    if alias in ("default", "litellm"):
        assert first[2]["authorization"] == "Bearer secret-key"
    if alias == "anthropic":
        assert "secret-key" in (first[2].get("x-api-key") or first[2].get("authorization", ""))
    assert run["usage"]["model_calls"] == 2 and run["usage"]["input_tokens"] == 14


@pytest.mark.parametrize("alias", ["default", "vllm", "anthropic"])
async def test_the_thinking_level_is_sent(make_settings: Any, llm_url: str, user: str, alias: str) -> None:
    requests.clear()
    run = await ask(make_settings(llm={"models": models(llm_url)}), user, model=alias, thinking="low")
    assert run["status"] == "succeeded", run["error"]
    for _, body, _ in requests:  # also after the tool call
        where = {"anthropic": body.get("output_config"), "default": body.get("reasoning")}.get(alias)
        assert (where["effort"] if where else body["reasoning_effort"]) == "low"


async def test_fallback_to_another_provider(make_settings: Any, llm_url: str, user: str) -> None:
    requests.clear()
    run = await ask(
        make_settings(llm={"models": models(llm_url)}),
        user,
        model="broken",
        fallback_models=["anthropic"],
    )
    assert run["status"] == "succeeded" and {r[0] for r in requests} == {"anthropic"}


@pytest.mark.parametrize("alias", ["default", "vllm", "anthropic"])
async def test_an_image_is_sent_as_the_provider_wants_it(
    make_settings: Any, llm_url: str, user: str, alias: str
) -> None:
    requests.clear()
    settings = make_settings(
        llm={"models": models(llm_url)}, features={"images": True}, images={"unmasked": True}
    )
    async with running(settings, worker=False) as api:
        agent = {
            "slug": f"i-{user}",
            "name": "i",
            "config": {"system_prompt": "S", "tools": ["hello_world"], "model": alias},
        }
        await api.http.post("/v1/agents", headers=api.admin, json=agent)
        body = {"input": [{"content": f"{IBAN} please", "images": ["data:image/png;base64,iVBORw0KGgoA"]}]}
        run = (
            await api.http.post(f"/v1/agents/{agent['slug']}/invoke", headers=api.as_(user), json=body)
        ).json()
    assert run["status"] == "succeeded", run["error"]
    said = [
        m for m in requests[0][1]["input" if alias == "default" else "messages"] if m.get("role") == "user"
    ][-1]["content"]
    [image] = [part for part in said if "image" in part["type"]]
    assert image["type"] == {"default": "input_image", "vllm": "image_url", "anthropic": "image"}[alias]
    assert "iVBORw0KGgoA" in json.dumps(image) and (IBAN in json.dumps(said)) is (alias == "vllm")


@pytest.mark.parametrize("provider", ["openai_compatible", "ollama", "voyageai"])
async def test_embeddings_leave_without_personal_data(llm_url: str, provider: str) -> None:
    from wallet_assistant.adapters.registry import load
    from wallet_assistant.config.settings import EmbeddingSettings

    requests.clear()
    settings = EmbeddingSettings(provider=provider, model="bge", base_url=f"{llm_url}/v1", dimensions=2)
    e = load("embedding", provider)(settings)
    assert await e.embed([f"{IBAN} nedir", "b"]) == [[0.1, 0.2]] * 2
    assert requests[0][1]["input"] == ["[IBAN] nedir", "b"]


@pytest.mark.parametrize("asked", [None, True, False])
async def test_the_length_and_the_prefixes_of_embeddings(llm_url: str, asked: bool | None) -> None:
    from wallet_assistant.adapters.registry import load
    from wallet_assistant.config.settings import EmbeddingSettings

    requests.clear()
    more = {"query_prefix": "query: ", "document_prefix": "passage: ", "send_dimensions": asked}
    settings = EmbeddingSettings(
        provider="openai_compatible", model="e5", base_url=f"{llm_url}/v1", dimensions=2, **more
    )
    e = load("embedding", "openai_compatible")(settings)
    await e.embed(["a"], query=True)
    await e.embed(["a"])
    assert [r[1]["input"] for r in requests] == [["query: a"], ["passage: a"]]
    assert all((r[1].get("dimensions") == 2) is (asked is True) for r in requests)
