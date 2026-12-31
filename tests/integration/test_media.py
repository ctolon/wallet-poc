"""Images in messages, speech to text and text to speech."""

from __future__ import annotations

import asyncio
import base64
import socket
import threading
import time
from typing import Any
from uuid import uuid4

import pytest
import uvicorn
from fastapi import FastAPI, Request, Response

from tests.conftest import EMAIL, Client, running
from wallet_assistant.agent_runtime.images import EARLIER, GONE, HIDDEN, Images
from wallet_assistant.config.settings import ImageSettings, Settings

PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
JPEG = b"\xff\xd8\xff" + b"pixels"
URL = "data:image/png;base64," + base64.b64encode(PNG).decode()
heard: list[dict[str, Any]] = []
speech_app = FastAPI()


@speech_app.post("/v1/audio/transcriptions")
async def transcriptions(request: Request) -> Any:
    form = await request.form()
    file: Any = form["file"]
    heard.append(
        {k: v for k, v in form.items() if k != "file"}
        | {"data": await file.read(), "key": request.headers.get("authorization")}
    )
    return {"text": " hello world "} if heard[-1]["data"] != b"noise" else Response("no", 400)


@speech_app.post("/v1/audio/speech")
async def speech(request: Request) -> Response:
    heard.append(await request.json())
    return Response(b"sound", 500 if heard[-1]["input"] == "fail" else 200)


@pytest.fixture(scope="module")
def speech_url() -> Any:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(speech_app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}/v1"
    server.should_exit = True
    thread.join(10)


@pytest.fixture(scope="module")
async def media(make_settings: Any, speech_url: str) -> Any:
    surfaces = {
        "agui": True,
        "a2a": True,
    }
    settings = make_settings(
        features={"images": True, "speech": True, **surfaces},
        images={"unmasked": True, "max_mb": 0.01},
        speech={
            "transcription": {"base_url": speech_url, "model": "whisper", "api_key": "k"},
            "synthesis": {"base_url": speech_url, "model": "voice", "voice": "ada", "max_chars": 50},
        },
    )
    async with running(settings) as api:
        yield api


async def upload(api: Client, user: str, data: bytes = PNG) -> Any:
    return await api.http.post("/v1/images", headers=api.as_(user), files={"file": ("x.bin", data)})


async def say(api: Client, user: str, text: str, images: list[str], **more: Any) -> dict[str, Any]:
    body = {"input": [{"content": text, "images": images}], **more}
    r = await api.http.post("/v1/agents/assistant/invoke", headers=api.as_(user), json=body)
    assert r.status_code == 200, r.text
    return r.json()


async def test_a_message_with_images(media: Client, user: str) -> None:
    made = await upload(media, user)
    assert (
        made.status_code == 201
        and made.json()["content_type"] == "image/png"
        and made.json()["size"] == len(PNG)
    )
    run = await say(media, user, "look", [made.json()["id"], URL])
    assert run["output"] == "Echo: look [image/png] [image/png]"
    more = await say(media, user, "", [URL], thread_id=run["thread_id"])  # an image is enough
    assert more["status"] == "succeeded" and "[image/png]" in more["output"]
    shown = (
        await media.http.get(f"/v1/threads/{run['thread_id']}/messages", headers=media.as_(user))
    ).json()["data"]
    said = [m for m in shown if m["role"] == "user"]
    assert sorted(len(m["images"]) for m in said) == [1, 2] and sorted(m["content"] for m in said) == [
        "",
        "look",
    ]
    for image in [i for m in said for i in m["images"]]:
        found = await media.http.get(f"/v1/images/{image['id']}", headers=media.as_(user))
        assert found.content == PNG and found.headers["content-type"] == "image/png"
        assert (
            await media.http.get(f"/v1/images/{image['id']}", headers=media.as_("other"))
        ).status_code == 404
    # The steps of the conversation and the run hold references.
    async with media.c.uow() as uow:
        kept = await uow.runs.get(run["id"])
    assert "base64" not in str(kept.input) and base64.b64encode(PNG).decode() not in str(kept.input)
    await media.http.delete(f"/v1/threads/{run['thread_id']}", headers=media.as_(user))
    assert (
        await media.http.get(f"/v1/images/{made.json()['id']}", headers=media.as_(user))
    ).status_code == 404


async def test_a_branch_keeps_its_images(media: Client, user: str) -> None:
    h, image = media.as_(user), (await upload(media, user)).json()["id"]
    first = await say(media, user, "look at this", [image])
    second = await say(media, user, "and now", [], thread_id=first["thread_id"])
    url = f"/v1/threads/{first['thread_id']}"
    full = (await media.http.post(f"{url}/branch", headers=h, json={"run_id": second["id"]})).json()
    short = (
        await media.http.post(f"{url}/branch", headers=h, json={"run_id": second["id"], "before": True})
    ).json()
    assert (await media.http.delete(url, headers=h)).status_code == 204
    for thread, messages in ((full, 4), (short, 2)):
        said = (await media.http.get(f"/v1/threads/{thread['id']}/messages", headers=h)).json()["data"]
        assert len(said) == messages
        kept = said[0]["images"][0]["id"]
        assert (await media.http.get(f"/v1/images/{kept}", headers=h)).content == PNG
        assert (await say(media, user, "go on", [], thread_id=thread["id"]))["status"] == "succeeded"


async def test_images_reach_the_branch_of_a_branch(media: Client, user: str) -> None:
    h, image = media.as_(user), (await upload(media, user)).json()["id"]

    async def branched(run: Any) -> str:
        made = await media.http.post(
            f"/v1/threads/{run['thread_id']}/branch", headers=h, json={"run_id": run["id"]}
        )
        return made.json()["id"]

    first = await say(media, user, "look at this", [image])
    middle = await branched(first)
    last = await branched(await say(media, user, "and now", [], thread_id=middle))
    for thread in (middle, first["thread_id"]):
        assert (await media.http.delete(f"/v1/threads/{thread}", headers=h)).status_code == 204
    said = (await media.http.get(f"/v1/threads/{last}/messages", headers=h)).json()["data"]
    assert (await media.http.get(f"/v1/images/{said[0]['images'][0]['id']}", headers=h)).content == PNG


async def test_a_conversation_that_begins_with_an_image_has_a_title(media: Client, user: str) -> None:
    run = await say(media, user, "", [URL])
    thread = (await media.http.get(f"/v1/threads/{run['thread_id']}", headers=media.as_(user))).json()
    assert thread["title"] == "Image"


async def test_what_is_refused(media: Client, user: str) -> None:
    assert (await upload(media, user, b"<svg/>")).status_code == 422
    assert (await upload(media, user, PNG + b"x" * 20_000)).status_code == 413
    mine = (await upload(media, user)).json()["id"]
    await say(media, user, "a", [mine])

    async def status(who: str, images: list[str]) -> int:
        body = {"input": [{"content": "a", "images": images}]}
        return (
            await media.http.post("/v1/agents/assistant/invoke", headers=media.as_(who), json=body)
        ).status_code

    assert await status(user, [mine]) == 422  # belongs to the first conversation
    assert await status("other", [mine]) == 422
    assert await status(user, ["https://example.com/a.png"]) == 422
    assert await status(user, ["data:image/png;base64,%%"]) == 422
    empty = await media.http.post(
        "/v1/agents/assistant/invoke", headers=media.as_(user), json={"input": [{"content": ""}]}
    )
    assert empty.status_code == 422


async def test_erasing_a_user_and_unused_uploads(media: Client, user: str) -> None:
    from datetime import timedelta

    from wallet_assistant.domain.models import now

    old, fresh = [(await upload(media, user)).json()["id"] for _ in range(2)]
    async with media.c.uow() as uow:
        await uow.images.cas(old, {}, created_at=now() - timedelta(hours=25))
        await uow.commit()
    await media.c.images.cleanup()
    codes = [
        (await media.http.get(f"/v1/images/{x}", headers=media.as_(user))).status_code for x in (old, fresh)
    ]
    assert codes == [404, 200]
    assert (
        await media.http.post("/v1/privacy/erase", headers=media.as_(user), json={"confirm": True})
    ).is_success
    async with media.c.uow() as uow:
        assert not await uow.images.find(user_id=user)


async def test_off_unless_switched_on(api: Client, user: str) -> None:
    assert (await upload(api, user)).status_code == 404
    body = {"input": [{"content": "a", "images": [URL]}]}
    r = await api.http.post("/v1/agents/assistant/invoke", headers=api.as_(user), json=body)
    assert r.status_code == 400 and "features.images" in r.text
    can = (await api.http.get("/v1/capabilities", headers=api.as_(user))).json()
    assert not (can["images"] or can["transcription"] or can["speech"])


async def test_an_external_model_gets_no_image_unless_allowed(make_settings: Any, user: str) -> None:
    async with running(make_settings(features={"images": True})) as api:
        run = await say(api, user, "look", [URL])
        assert run["status"] == "failed" and "images.unmasked" in str(run["error"])
        assert (await api.ask(api.as_(user), "hello"))["status"] == "succeeded"


async def test_which_images_a_model_is_shown() -> None:
    loads: list[str] = []

    async def load(id: str) -> bytes | None:
        loads.append(id)
        return None if id == "c" else id.encode()

    settings = Settings.model_construct(images=ImageSettings(per_request=2))
    images, refs = Images(load, settings), [{"id": x, "content_type": "image/png"} for x in "abc"]
    assert await images.shown(refs, mask=False) == {"a": EARLIER, "b": b"b", "c": GONE}
    await images.shown(refs, mask=False)
    assert loads == ["b", "c"]  # once in a run
    assert set((await images.shown(refs, mask=True)).values()) == {HIDDEN}


async def test_speech(media: Client, user: str) -> None:
    heard.clear()
    h = media.as_(user)
    can = (await media.http.get("/v1/capabilities", headers=h)).json()
    assert can["images"] and can["transcription"] and can["speech"] and "image/png" in can["image_types"]
    file = {"file": ("a.webm", b"voice", "audio/webm")}
    said = await media.http.post(
        "/v1/audio/transcriptions", headers=h, files=file, data={"language": "en", "model": "ignored"}
    )
    assert said.json() == {"text": "hello world"}
    assert heard[0] == {
        "model": "whisper",
        "response_format": "json",
        "language": "en",
        "data": b"voice",
        "key": "Bearer k",
    }
    bad = await media.http.post(
        "/v1/audio/transcriptions", headers=h, files={"file": ("a.webm", b"noise", "audio/webm")}
    )
    assert bad.status_code == 422
    r = await media.http.post(
        "/v1/audio/speech", headers=h, json={"input": f"write to {EMAIL}", "response_format": "wav"}
    )
    assert r.content == b"sound" and r.headers["content-type"] == "audio/wav"
    assert (
        heard[-1]["voice"] == "ada"
        and heard[-1]["response_format"] == "wav"
        and EMAIL not in heard[-1]["input"]
    )
    assert (await media.http.post("/v1/audio/speech", headers=h, json={"input": "fail"})).status_code == 503
    assert (await media.http.post("/v1/audio/speech", headers=h, json={"input": "x" * 51})).status_code == 422


async def test_the_setting_of_each_transcription_model(speech_url: str) -> None:
    from wallet_assistant.adapters.speech import HttpSpeech
    from wallet_assistant.config.settings import SpeechSettings
    from wallet_assistant.domain.errors import Unavailable, ValidationFailed

    heard.clear()
    one = HttpSpeech(
        SpeechSettings.model_validate(
            {"transcription": {"base_url": speech_url, "model": "gpt-transcribe", "language": "tr"}}
        )
    )
    await one.transcribe("a.wav", b"voice")
    assert heard[0]["languages[]"] == "tr" and "language" not in heard[0]
    with pytest.raises(ValidationFailed, match=r"speech\.synthesis"):
        await one.speak("hello")
    await one.close()
    gone = HttpSpeech(
        SpeechSettings.model_validate({"synthesis": {"base_url": "http://127.0.0.1:9", "model": "x"}})
    )
    with pytest.raises(Unavailable):
        await gone.speak("hello")
    await gone.close()


async def test_images_and_speech_over_the_openai_api(media: Client, user: str) -> None:
    async def ask(*content: dict[str, Any]) -> Any:
        body = {"model": "assistant", "messages": [{"role": "user", "content": list(content)}]}
        return await media.http.post("/v1/chat/completions", headers=media.as_(user), json=body)

    r = await ask({"type": "text", "text": "look"}, {"type": "image_url", "image_url": {"url": URL}})
    assert r.json()["choices"][0]["message"]["content"] == "Echo: look [image/png]", r.text
    async with asyncio.timeout(5):  # a one-off conversation leaves nothing, once its answer is out
        while True:
            async with media.c.uow() as uow:
                if not await uow.images.find(user_id=user):
                    break
            await asyncio.sleep(0.05)
    audio = {"data": base64.b64encode(b"voice").decode(), "format": "wav"}
    r = await ask({"type": "input_audio", "input_audio": audio})
    assert "Ada" in r.text or "world" in r.text.lower()
    assert (await ask({"type": "file", "file": {}})).status_code == 400


async def test_images_over_ag_ui(media: Client, user: str) -> None:
    image = {
        "type": "image",
        "source": {"type": "data", "value": base64.b64encode(JPEG).decode(), "mimeType": "image/jpeg"},
    }
    body = {
        "threadId": str(uuid4()), "runId": "r", "state": {}, "tools": [], "context": [], "forwardedProps": {},
        "messages": [{"id": "m", "role": "user", "content": [{"type": "text", "text": "look"}, image]}],
    }  # fmt: skip
    r = await media.http.post("/v1/agents/assistant/agui", headers=media.as_(user), json=body)
    assert r.status_code == 200 and "image/jpeg" in r.text


async def test_images_over_a2a(media: Client, user: str) -> None:
    from a2a.types import Message, Part, Role

    from wallet_assistant.api.routers.a2a import _images

    parts = [Part(text="look"), Part(raw=JPEG, media_type="image/jpeg")]
    [url] = _images(Message(message_id="m", role=Role.ROLE_USER, parts=parts))
    run = await say(media, user, "look", [url])
    assert "image/jpeg" in run["output"]
