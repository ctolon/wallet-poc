"""In its own file: another application on the same database would also try to deliver."""

from __future__ import annotations

import asyncio
from typing import Any

from tests.conftest import postgres_only, running


@postgres_only
async def test_webhooks_are_signed_and_retried(make_settings: Any, user: str) -> None:
    import hashlib
    import hmac
    import json

    received: list[tuple[dict[str, str], bytes]] = []

    def of(id: str) -> list[tuple[dict[str, str], bytes]]:
        return [r for r in received if id.encode() in r[1]]  # runs of earlier tests may still end

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode().split("\r\n")
        headers = {k.lower(): v for k, v in (x.split(": ", 1) for x in head[1:] if x)}
        received.append((headers, await reader.readexactly(int(headers["content-length"]))))
        code = b"500 Error" if len(of(json.loads(received[-1][1])["id"])) == 1 else b"200 OK"
        writer.write(b"HTTP/1.1 " + code + b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with running(make_settings(webhooks={"allow_private_networks": True})) as api:
        hook = (
            await api.http.post(
                "/v1/webhooks",
                headers=api.admin,
                json={"url": f"http://127.0.0.1:{port}/h", "events": ["run.succeeded"]},
            )
        ).json()
        run = await api.ask(api.as_(user), "greetings")
        async with asyncio.timeout(10):
            while not of(run["id"]):
                await asyncio.sleep(0.05)
        # The first answer was an error. Skip the waiting time of the retry.
        async with asyncio.timeout(10):
            while len(of(run["id"])) < 2:
                async with api.c.engine.begin() as c:
                    from sqlalchemy import text

                    await c.execute(
                        text(
                            "UPDATE webhook_deliveries SET lease_until = now() - interval '1 second' WHERE status = 'running' AND response_status = 500"
                        )
                    )
                await api.c.webhooks.recover()
                await asyncio.sleep(0.05)
        await api.http.delete(f"/v1/webhooks/{hook['id']}", headers=api.admin)
    headers, body = of(run["id"])[1]
    stamp, signature = (x.split("=", 1)[1] for x in headers["x-webhook-signature"].split(","))
    assert (
        signature
        == hmac.new(hook["secret"].encode(), f"{stamp}.".encode() + body, hashlib.sha256).hexdigest()
    )
    assert run["id"].encode() in body and b"greetings" not in body
    server.close()
