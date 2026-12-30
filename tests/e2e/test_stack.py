"""Against the running Compose stack: `make e2e`."""

from __future__ import annotations

import asyncio
import os
import subprocess
import time
from typing import Any

import httpx
import pytest

from tests.conftest import EMAIL, IBAN, sse
from wallet_assistant.domain.models import new_id

URL = os.environ.get("E2E_URL", "")
pytestmark = [pytest.mark.e2e, pytest.mark.skipif(not URL, reason="E2E_URL is not set")]


def compose(*args: str) -> str:
    return subprocess.run(
        ["docker", "compose", *args], capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture(scope="module")
def key() -> str:
    compose("exec", "-T", "api", "wallet-assistant-admin", "seed")
    return compose(
        "exec", "-T", "api", "wallet-assistant-admin", "create-key", "e2e", "--scope", "admin"
    ).splitlines()[-1]


@pytest.fixture
async def http(key: str) -> Any:
    async with httpx.AsyncClient(
        base_url=URL, timeout=60, headers={"X-API-Key": key, "X-User-Id": f"e2e-{new_id()}"}
    ) as c:
        yield c


async def until(http: httpx.AsyncClient, run_id: str, *statuses: str, seconds: int = 90) -> dict[str, Any]:
    async with asyncio.timeout(seconds):
        while True:
            run = (await http.get(f"/v1/runs/{run_id}")).json()
            if run["status"] in statuses:
                return run
            await asyncio.sleep(0.2)


async def waiting_message(http: httpx.AsyncClient) -> dict[str, Any]:
    r = await http.post(
        "/v1/agents/assistant/runs", json={"input": f'Send a message to {EMAIL}: "The build is ready"'}
    )
    assert r.status_code == 202, r.text
    return await until(http, r.json()["id"], "interrupted", "failed")


async def approve(http: httpx.AsyncClient, run: dict[str, Any]) -> None:
    decisions = [{"approval_id": a["id"], "type": "approve"} for a in run["approvals"]]
    assert (await http.post(f"/v1/runs/{run['id']}/resume", json={"decisions": decisions})).status_code == 202


async def test_everything_is_ready(http: httpx.AsyncClient) -> None:
    r = await http.get("/health/ready")
    assert r.status_code == 200, r.text


async def test_approval_through_the_queue_and_live_events(http: httpx.AsyncClient) -> None:
    run = await waiting_message(http)
    assert run["approvals"][0]["args"] == {"to": EMAIL, "text": "The build is ready"}, run
    await approve(http, run)
    # published by the worker, read through the API
    events = sse((await http.get(f"/v1/runs/{run['id']}/events")).text)
    assert [e[0] for e in events if e[0].startswith("run.")] == [
        "run.started",
        "run.interrupted",
        "run.started",
        "run.succeeded",
    ]
    assert "MSG" in events[-1][1]["output"]


async def test_a_killed_worker_loses_no_run(http: httpx.AsyncClient) -> None:
    ids = [
        (await http.post("/v1/agents/assistant/runs", json={"input": f"hello world to Ada{n}"})).json()["id"]
        for n in range(20)
    ]
    compose("kill", "-s", "KILL", "worker")
    while compose("ps", "-q", "--status", "running", "worker"):  # `kill` does not wait for the end
        await asyncio.sleep(0.1)
    compose("up", "-d", "--no-deps", "worker")
    runs = [await until(http, x, "succeeded", "failed") for x in ids]
    assert [r["output"] for r in runs] == [f"Hello, Ada{n}!" for n in range(20)]


async def test_commands_run_in_a_sandbox(http: httpx.AsyncClient) -> None:
    run = (
        await http.post("/v1/agents/assistant/invoke", json={"input": "run command id -u && hostname"})
    ).json()
    assert "10001" in run["output"], run


async def test_document_indexing_with_the_real_vector_store(http: httpx.AsyncClient, key: str) -> None:
    async with httpx.AsyncClient(base_url=URL, timeout=30, headers={"X-API-Key": key}) as admin:
        kb = (await admin.post("/v1/knowledge-bases", json={"name": "e2e"})).json()["id"]
        f = (
            await admin.post("/v1/files", files={"file": ("prices.md", b"# Prices\nDelivery costs 8 euros.")})
        ).json()
        d = (await admin.post(f"/v1/knowledge-bases/{kb}/documents", json={"file_id": f["id"]})).json()
        async with asyncio.timeout(40):
            while (s := (await admin.get(f"/v1/knowledge-bases/{kb}/documents/{d['id']}")).json())[
                "status"
            ] not in ("ready", "failed"):
                await asyncio.sleep(0.2)
        assert s["status"] == "ready", s
        config = {"system_prompt": "x", "tools": ["search_knowledge"], "knowledge_base_ids": [kb]}
        slug = f"kb-{new_id()}"
        await admin.post("/v1/agents", json={"slug": slug, "name": "kb", "config": config})
    assert (
        "8 euros"
        in (await http.post(f"/v1/agents/{slug}/invoke", json={"input": "What does delivery cost?"})).json()[
            "output"
        ]
    )


async def test_audit_chain_is_intact() -> None:
    assert (
        compose("exec", "-T", "api", "wallet-assistant-admin", "verify-audit")
        .splitlines()[-1]
        .startswith("intact")
    )


async def test_metrics_reach_prometheus(http: httpx.AsyncClient) -> None:
    if not (prometheus := os.environ.get("E2E_PROMETHEUS_URL")):
        pytest.skip("E2E_PROMETHEUS_URL is not set")
    assert (await http.get("/metrics")).status_code == 404  # never on the public port
    deadline = time.time() + 40
    async with httpx.AsyncClient(base_url=prometheus) as p:
        while True:
            up = (await p.get("/api/v1/query", params={"query": 'up{job="wallet_assistant"} == 1'})).json()[
                "data"
            ]["result"]
            moved = (
                await p.get(
                    "/api/v1/query", params={"query": 'agentburst_actions_total{outcome="succeeded"}'}
                )
            ).json()["data"]["result"]
            if {x["metric"]["service"] for x in up} == {"api", "worker"} and moved:
                return
            assert time.time() < deadline, (up, moved)
            await asyncio.sleep(1)


async def test_traces_reach_langfuse_without_personal_data(http: httpx.AsyncClient) -> None:
    if not (url := os.environ.get("E2E_LANGFUSE_URL")):
        pytest.skip("E2E_LANGFUSE_URL is not set")
    run = (await http.post("/v1/agents/assistant/invoke", json={"input": f"trace check {IBAN}"})).json()
    await http.post(f"/v1/runs/{run['id']}/feedback", json={"score": 1})
    from langfuse import Langfuse

    trace_id = Langfuse.create_trace_id(seed=run["id"])
    auth = (os.environ["TELEMETRY__LANGFUSE__PUBLIC_KEY"], os.environ["TELEMETRY__LANGFUSE__SECRET_KEY"])
    async with httpx.AsyncClient(base_url=url, auth=auth, timeout=20) as lf, asyncio.timeout(60):
        query = {"traceId": trace_id, "fields": "core,basic,io", "limit": 100}
        while "trace check" not in (seen := (await lf.get("/api/public/v2/observations", params=query)).text):
            await asyncio.sleep(1)
    assert "trace check [IBAN]" in seen and IBAN not in seen and http.headers["x-user-id"] not in seen
