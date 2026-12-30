"""HTTP spans reach an OTLP collector and carry no message content."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import httpx
from fastapi import FastAPI

from wallet_assistant.adapters.telemetry.telemetry import instrument


async def test_http_spans_are_exported_without_content() -> None:
    received: list[tuple[str, bytes]] = []
    arrived = threading.Event()

    class Collector(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            received.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()
            arrived.set()

        def log_message(self, *args: Any) -> None: ...

    server = HTTPServer(("127.0.0.1", 0), Collector)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    app = FastAPI()

    @app.post("/v1/things/{id}")
    async def thing(id: str) -> str:
        return id

    try:
        instrument(app, f"http://127.0.0.1:{server.server_port}")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://t") as http:
            r = await http.post(
                "/v1/things/1", json={"input": "secret-text"}, headers={"X-API-Key": "secret-key"}
            )
        assert r.status_code == 200
        assert arrived.wait(15)
    finally:
        server.shutdown()
    path, body = received[0]
    assert path == "/v1/traces" and b"/v1/things/{id}" in body and b"api" in body
    assert b"secret" not in body
