"""`make dev`: everything in one process, without Docker."""

from __future__ import annotations

import asyncio
import os
import re
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx

from tests.contract.containers import free_port

# What is tested here is the runner, so it goes without the wallet server and with the example tools.
SCRIPTED = {
    "LLM__MODELS__DEFAULT__PROVIDER": "fake",
    "LLM__MODELS__DEFAULT__MODEL": "scripted",
    "FEATURES__MCP": "false",
    "AGENTS__SEED": '{"tools": ["hello_world", "send_message"]}',
}


async def test_everything_runs_in_one_process(tmp_path: Path) -> None:
    port, log = free_port(), tmp_path / "log"
    with log.open("w") as out:
        process = subprocess.Popen(
            [sys.executable, "-m", "wallet_assistant.dev", "--port", str(port)],
            stdout=out,
            stderr=out,
            env=os.environ | SCRIPTED,
        )
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=20) as http:
            async with asyncio.timeout(90):
                while not log.read_text().count("Uvicorn running"):
                    assert process.poll() is None, log.read_text()
                    await asyncio.sleep(0.2)
            key = re.search(r"abk_\S+", log.read_text().split("Administrator key")[1])
            assert key
            headers = {"X-API-Key": key[0], "X-User-Id": "ada"}
            body = {"input": 'Send a message to ada@example.com: "Hi"'}
            started = await http.post("/v1/agents/assistant/runs", headers=headers, json=body)
            run = await _until(http, headers, started.json()["id"], "interrupted")
            decision = {"approval_id": run["approvals"][0]["id"], "type": "approve"}
            resumed = {"decisions": [decision], "mode": "async"}
            assert (await http.post(f"/v1/runs/{run['id']}/resume", headers=headers, json=resumed)).is_success
            assert "Reference" in (await _until(http, headers, run["id"], "succeeded"))["output"]
    finally:
        process.send_signal(signal.SIGINT)
        code = await asyncio.to_thread(process.wait, 30)
    assert code in (0, -signal.SIGINT, 130), log.read_text()
    folder = re.search(r"\S*wallet-assistant-dev-\w+", log.read_text())
    assert not folder or not Path(folder[0]).exists()


async def test_a_folder_keeps_the_conversations_of_the_terminal(tmp_path: Path) -> None:
    """The chat without a terminal: `make chat data=...` twice. The second time the database is already there."""
    chat = "import asyncio, sys, wallet_assistant.chat as x; from wallet_assistant import dev; real, asked = x.chat, sys.argv.pop(); x.chat = lambda s, **more: real(s, question=asked, **more); dev.main()"
    env = os.environ | SCRIPTED

    def ask(question: str) -> str:
        words = [sys.executable, "-c", chat, "--chat", "--data", str(tmp_path / "kept"), question]
        done = subprocess.run(words, capture_output=True, text=True, timeout=60, env=env, check=False)
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout

    assert "created agent" in await asyncio.to_thread(ask, "hello world Ada")
    key = (tmp_path / "kept/secrets/dev_admin_key").read_text()
    again = await asyncio.to_thread(ask, "hello world Bob")
    assert "already exists" in again and "Hello, Bob!" in again
    assert (tmp_path / "kept/secrets/dev_admin_key").read_text() == key


async def _until(
    http: httpx.AsyncClient, headers: dict[str, str], run_id: str, status: str
) -> dict[str, Any]:
    async with asyncio.timeout(30):
        while True:
            run = (await http.get(f"/v1/runs/{run_id}", headers=headers)).json()
            if run["status"] == status:
                return run
            assert run["status"] != "failed", run
            await asyncio.sleep(0.1)
