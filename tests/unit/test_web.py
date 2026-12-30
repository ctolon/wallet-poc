"""Web search and page reading, against a local server."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from wallet_assistant.adapters.web import Web, readable
from wallet_assistant.config.settings import WebSettings
from wallet_assistant.domain.errors import AgentburstError

PAGE = """<html><head><title>A &amp; B</title><style>x{}</style></head><body><nav>menu</nav><h1>Hi</h1>
<p>One <b>two</b></p><script>bad()</script><p>three</p></body></html>"""


@asynccontextmanager
async def server(replies: dict[str, tuple[str, str, bytes]]) -> Any:
    seen: list[tuple[str, dict[str, str], bytes]] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode().split("\r\n")
        headers = {k.lower(): v for k, v in (x.split(": ", 1) for x in head[1:] if x)}
        body = await reader.readexactly(int(headers.get("content-length", 0)))
        target = head[0].split()[1]
        seen.append((target, headers, body))
        status, more, content = replies[urlsplit(target).path]
        writer.write(
            f"HTTP/1.1 {status}\r\n{more}\r\nContent-Length: {len(content)}\r\nConnection: close\r\n\r\n".encode()
            + content
        )
        await writer.drain()
        writer.close()

    running = await asyncio.start_server(serve, "127.0.0.1", 0)
    async with running:
        yield f"http://127.0.0.1:{running.sockets[0].getsockname()[1]}", seen


def web(**settings: Any) -> Web:
    return Web(WebSettings.model_validate({"allow_private_networks": True, **settings}))


def test_only_the_readable_text_remains() -> None:
    assert readable(PAGE) == ("A & B", "Hi\n\nOne two\n\nthree")
    assert readable("<head><title>t</title><body><p>no closing head")[1] == "no closing head"


@pytest.mark.parametrize("provider", ["searxng", "tavily", "brave"])
async def test_search(provider: str) -> None:
    row = {
        "title": "T",
        "url": "https://example.com",
        "content": "about <b>it</b>",
        "description": "about <b>it</b>",
    }
    found = {"web": {"results": [row] * 20}} if provider == "brave" else {"results": [row] * 20}
    path = "/res/v1/web/search" if provider == "brave" else "/search"
    async with server({path: ("200 OK", "Content-Type: application/json", json.dumps(found).encode())}) as (
        url,
        seen,
    ):
        hits = await web(provider=provider, url=url, api_key="secret", results=3).search(
            "weather for ada@example.com"
        )
    assert hits == [{"title": "T", "url": "https://example.com", "text": "about it"}] * 3
    target, headers, body = seen[0]
    query = json.loads(body)["query"] if body else parse_qs(urlsplit(target).query)["q"][0]
    assert query.startswith("weather for ") and "ada@example.com" not in query
    key = {"tavily": "authorization", "brave": "x-subscription-token"}.get(provider)
    assert key is None or "secret" in headers[key]


async def test_a_failed_search_is_not_an_empty_one() -> None:
    silent = json.dumps({"results": [], "unresponsive_engines": [["bing", "timeout"]]}).encode()
    for body, failed in ((silent, True), (b'{"results": []}', False)):
        async with server({"/search": ("200 OK", "Content-Type: application/json", body)}) as (url, _):
            if failed:
                with pytest.raises(AgentburstError, match="no answer from bing"):
                    await web(provider="searxng", url=url).search("x")
            else:
                assert await web(provider="searxng", url=url).search("x") == []


async def test_pages() -> None:
    html = "Content-Type: text/html; charset=utf-8"
    replies = {
        "/page": ("200 OK", html, PAGE.encode()),
        "/moved": ("302 Found", "Location: /page", b""),
        "/loop": ("302 Found", "Location: /loop", b""),
        "/image": ("200 OK", "Content-Type: image/png", b"x"),
        "/gone": ("404 Not Found", html, b""),
        "/long": ("200 OK", "Content-Type: text/plain", b"x" * 5000),
    }
    async with server(replies) as (url, seen):
        page = await web(url=url).read(f"{url}/moved")
        assert page == {
            "url": f"{url}/page",
            "title": "A & B",
            "text": "Hi\n\nOne two\n\nthree",
            "truncated": False,
        }
        assert (await web(url=url, max_page_chars=100).read(f"{url}/long"))["truncated"]
        for bad in ("/loop", "/image", "/gone", "/page?mail=ada%40example.com"):
            with pytest.raises(AgentburstError):
                await web(url=url).read(url + bad)
        assert not any("ada" in target for target, _, _ in seen)
        with pytest.raises(AgentburstError, match="may not be read"):
            await web(url=url, allowed_hosts=["example.com"]).read(f"{url}/page")


@pytest.mark.parametrize(
    "url",
    ["http://127.0.0.1/", "http://localhost/", "http://169.254.169.254/latest/meta-data", "http://[::1]/", "http://10.0.0.1/",
     "http://[::ffff:127.0.0.1]/", "file:///etc/passwd", "ftp://example.com/", "https://user:pw@example.com/", "nonsense"],
)  # fmt: skip
async def test_internal_addresses_are_refused(url: str) -> None:
    with pytest.raises(AgentburstError):
        await Web(WebSettings.model_validate({"url": "http://x"})).read(url)
