"""The run lifecycle: answering, approval, cancellation, recovery and what leaves the system."""

from __future__ import annotations

import asyncio
import os
from datetime import timedelta
from typing import Any

import pytest

from tests.conftest import EMAIL, IBAN, Client, not_in_workflows, postgres_only, sse
from wallet_assistant.adapters.llm.fake import ScriptedChatModel
from wallet_assistant.domain.models import now

SEND = f'Send a message to {EMAIL}: "hi there"'


def messenger(api: Client) -> Any:
    return api.c.actions._lookups["send_message"].__self__


def sent(api: Client, user: str) -> int:
    return sum(who == user for who, _ in messenger(api).sent)


async def start_send(api: Client, user: str) -> dict[str, Any]:
    run = await api.ask(api.as_(user), SEND)
    assert run["status"] == "interrupted", run
    return run


async def resume(
    api: Client, user: str, run: dict[str, Any], kind: str = "approve", mode: str = "wait"
) -> Any:
    decisions = [{"approval_id": a["id"], "type": kind} for a in run["approvals"]]
    return await api.http.post(
        f"/v1/runs/{run['id']}/resume", headers=api.as_(user), json={"decisions": decisions, "mode": mode}
    )


async def test_invoke_answers_and_keeps_the_conversation(api: Client, user: str) -> None:
    h = api.as_(user)
    first = await api.ask(h, "hello")
    assert (first["status"], first["output"]) == ("succeeded", "Echo: hello")
    assert first["usage"]["input_tokens"] > 0
    await api.ask(h, "second", thread_id=first["thread_id"])
    messages = (await api.http.get(f"/v1/threads/{first['thread_id']}/messages", headers=h)).json()["data"]
    assert [(m["role"], m["content"]) for m in messages] == [
        ("user", "hello"), ("assistant", "Echo: hello"), ("user", "second"), ("assistant", "Echo: second"),
    ]  # fmt: skip
    state = (await api.http.get(f"/v1/threads/{first['thread_id']}/state", headers=h)).json()
    assert len(state["messages"]) == 4 and state["next"] == []
    history = (await api.http.get(f"/v1/threads/{first['thread_id']}/history", headers=h)).json()["data"]
    assert len(history) > (
        1 if os.environ.get("TEST_WORKFLOWS") else 2
    )  # there, only the end of a run is kept


async def test_stream_sends_the_answer_in_pieces(api: Client, user: str) -> None:
    said = (
        f"repeat: {IBAN} done" + " and once more" * 10
    )  # guards hold back the end of an answer, see guardrails.hold_chars
    r = await api.http.post("/v1/agents/assistant/stream", headers=api.as_(user), json={"input": said})
    events = sse(r.text)
    assert events[0][0] == "run.started" and events[-1][0] == "run.succeeded"
    deltas = [d["text"] for t, d, _ in events if t == "message.delta"]
    assert len(deltas) > 3
    assert "".join(deltas) == events[-1][1]["output"] == f"Echo: {said}"
    # Reconnecting continues after the last event the client saw.
    third = events[2][2]
    again = await api.http.get(
        f"/v1/runs/{r.headers['x-run-id']}/events", headers={**api.as_(user), "Last-Event-ID": third}
    )
    assert [e[2] for e in sse(again.text)] == [e[2] for e in events[3:]]


async def test_queued_run_with_approval_acts_exactly_once(api: Client, user: str) -> None:
    h, before = api.as_(user), sent(api, user)
    r = await api.http.post("/v1/agents/assistant/runs", headers=h, json={"input": SEND})
    assert r.status_code == 202 and r.json()["status"] == "queued"
    run = await api.until(h, r.json()["id"], "interrupted")
    assert sent(api, user) == before
    approval = run["approvals"][0]
    assert approval["tool"] == "send_message" and approval["args"] == {"to": EMAIL, "text": "hi there"}
    assert EMAIL in approval["summary"]
    assert (await resume(api, user, run, mode="async")).status_code == 202
    done = await api.until(h, run["id"], "succeeded", "failed")
    assert done["status"] == "succeeded" and "MSG" in done["output"]
    # The job arrives again and again: nothing more happens.
    for _ in range(3):
        await api.c.runs.execute(run["id"])
    assert sent(api, user) - before == 1
    assert (await resume(api, user, run)).status_code == 409
    logs = (await api.http.get("/v1/admin/audit-logs?limit=100", headers=api.admin)).json()["data"]
    actions = [x["action"] for x in logs if x["resource"] == f"run:{run['id']}"]
    assert actions == ["send_message.succeeded", "send_message.started"]
    assert EMAIL not in str(logs) and user not in str(logs)
    assert (await api.c.audit.verify(api.c.uow))[0]


async def test_rejected_operation_does_not_run(api: Client, user: str) -> None:
    before = sent(api, user)
    done = (await resume(api, user, await start_send(api, user), "reject")).json()
    assert done["status"] == "succeeded" and "MSG" not in done["output"]
    assert sent(api, user) == before


async def test_two_simultaneous_approvals_count_once(api: Client, user: str) -> None:
    before, run = sent(api, user), await start_send(api, user)
    replies = await asyncio.gather(*(resume(api, user, run) for _ in range(5)))
    assert sorted(r.status_code for r in replies) == [200, 409, 409, 409, 409]
    assert sent(api, user) - before == 1


async def test_decisions_must_match_the_pending_approvals(api: Client, user: str) -> None:
    run, h = await start_send(api, user), api.as_(user)
    url = f"/v1/runs/{run['id']}/resume"
    real = run["approvals"][0]["id"]
    for decisions in (
        [{"approval_id": "x", "type": "approve"}],
        [{"approval_id": real, "type": "approve"}] * 2,
    ):
        assert (await api.http.post(url, headers=h, json={"decisions": decisions})).status_code == 422
    assert (
        await api.http.post(url, headers=h, json={"decisions": [{"approval_id": real, "type": "edit"}]})
    ).status_code == 422


async def test_expired_approval_is_refused_and_the_run_expires(api: Client, user: str) -> None:
    before, run, h = sent(api, user), await start_send(api, user), api.as_(user)
    async with api.c.uow() as uow:
        await uow.approvals.cas(run["approvals"][0]["id"], {}, expires_at=now() - timedelta(seconds=1))
        await uow.commit()
    reply = await resume(api, user, run)
    assert reply.status_code in (409, 410)  # 409 when the periodic clean-up got there first
    await api.c.runs.recover()
    assert (await api.until(h, run["id"], "expired"))["approvals"] == []
    assert sent(api, user) == before
    # The thread is usable again.
    assert (await api.ask(h, "hello", thread_id=run["thread_id"]))["output"] == "Echo: hello"


async def test_cancel_while_waiting_for_approval(api: Client, user: str) -> None:
    run, h = await start_send(api, user), api.as_(user)
    r = await api.http.post(f"/v1/runs/{run['id']}/cancel", headers=h)
    assert r.json()["status"] == "cancelled"
    assert (await resume(api, user, run)).status_code == 409
    assert (await api.ask(h, "go on", thread_id=run["thread_id"]))["output"] == "Echo: go on"


async def test_cancel_during_a_call_keeps_its_result(
    api: Client, user: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, before, h = messenger(api), sent(api, user), api.as_(user)
    entered, real = asyncio.Event(), app.send

    async def slow(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        await asyncio.sleep(0.5)
        return await real(*args, **kwargs)

    monkeypatch.setattr(app, "send", slow)
    run = await start_send(api, user)
    await resume(api, user, run, mode="async")
    await asyncio.wait_for(entered.wait(), 10)
    await api.http.post(f"/v1/runs/{run['id']}/cancel", headers=h)
    await api.until(h, run["id"], "cancelled")
    async with api.c.uow() as uow:
        ledger = await uow.tool_executions.find(run_id=run["id"])
    assert [x.status for x in ledger] == ["succeeded"]
    assert sent(api, user) - before == 1


async def test_lost_answer_is_checked_not_repeated(
    api: Client, user: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, before, calls, real = messenger(api), sent(api, user), [], messenger(api).send

    async def applied_but_silent(*args: Any, **kwargs: Any) -> Any:
        calls.append(args[3])
        await real(*args, **kwargs)
        raise TimeoutError

    monkeypatch.setattr(app, "send", applied_but_silent)
    done = (await resume(api, user, await start_send(api, user))).json()
    assert "MSG" in done["output"] and len(calls) == 1
    assert sent(api, user) - before == 1


async def test_unknown_outcome_is_reported_as_unknown(
    api: Client, user: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def silent(*args: Any, **kwargs: Any) -> Any:
        raise TimeoutError

    monkeypatch.setattr(messenger(api), "send", silent)
    monkeypatch.setattr(messenger(api), "find", silent)
    done = (await resume(api, user, await start_send(api, user))).json()
    assert "outcome_unknown" in done["output"]
    async with api.c.uow() as uow:
        assert [x.status for x in await uow.tool_executions.find(run_id=done["id"])] == ["unknown"]


@not_in_workflows
async def test_crashed_worker_is_recovered_without_a_second_message(
    api: Client, user: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The process dies after the other system applied the call but before anything else was saved."""
    app, before, h, real = messenger(api), sent(api, user), api.as_(user), messenger(api).send
    calls, died = [], asyncio.Event()

    async def die_once(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        await real(*args, **kwargs)
        if len(calls) == 1:
            died.set()
            await asyncio.Future()  # this process never hears back
        return await real(*args, **kwargs)

    monkeypatch.setattr(app, "send", die_once)
    run = await start_send(api, user)
    runs = api.c.runs
    decisions = [{"approval_id": a["id"], "type": "approve"} for a in run["approvals"]]
    from wallet_assistant.domain.models import Principal

    await runs.resume(Principal("t", "t", frozenset({"admin"}), user), run["id"], decisions, enqueue=False)
    claimed = await runs.claim(run["id"])
    victim = asyncio.create_task(runs._work(claimed, {}))
    await asyncio.wait_for(died.wait(), 10)
    victim.cancel()  # no clean-up runs, as in a real crash
    runs._actions._inflight.clear()  # and the next process knows nothing of the call
    async with api.c.uow() as uow:
        await uow.runs.cas(run["id"], {}, lease_until=now() - timedelta(seconds=1), lease_owner="dead")
        await uow.commit()
    await runs.recover()
    done = await api.until(h, run["id"], "succeeded", "failed")
    assert done["status"] == "succeeded" and "MSG" in done["output"], done["error"]
    assert sent(api, user) - before == 1
    assert len(calls) == 1


async def test_run_fails_after_too_many_crashes(api: Client, user: str) -> None:
    from wallet_assistant.domain.models import Principal

    p = Principal("t", "t", frozenset({"admin"}), user)
    run = await api.c.runs.create(p, "assistant", [{"role": "user", "content": "x"}])
    async with api.c.uow() as uow:
        await uow.runs.cas(
            run.id,
            {},
            status="running",
            attempt=3,
            lease_owner="dead",
            lease_until=now() - timedelta(seconds=1),
        )
        await uow.commit()
    await api.c.runs.recover()
    assert (await api.until(api.as_(user), run.id, "failed"))["error"]["code"] == "worker_lost"


async def test_write_tool_refuses_without_an_approval_record(api: Client, user: str) -> None:
    from wallet_assistant.application.ports import RunContext
    from wallet_assistant.domain.errors import Forbidden
    from wallet_assistant.domain.models import Principal

    run = await api.c.runs.create(
        Principal("t", "t", frozenset({"admin"}), user), "assistant", [{"role": "user", "content": "x"}]
    )
    with pytest.raises(Forbidden):
        ctx = RunContext(run.id, run.thread_id, user, run.agent_id)
        await api.c.actions.run(ctx, "c1", "send_message", {"to": "a", "text": "b"}, None)  # type: ignore[arg-type]
    async with api.c.uow() as uow:
        assert await uow.tool_executions.find(run_id=run.id) == []


async def test_model_never_sees_personal_data(api: Client, user: str) -> None:
    ScriptedChatModel.seen.clear()
    secret = [IBAN, "10000000146", "0532 123 45 67", "ayse@example.com"]
    h = api.as_(user)
    run = await api.ask(h, "repeat: " + " ".join(secret))
    assert all(s in run["output"] for s in secret)  # the user gets the real values back
    seen = str(list(ScriptedChatModel.seen))
    assert "<IBAN_1>" in seen and not any(s in seen for s in secret)


async def test_failure_is_reported_without_internals(api: Client, user: str) -> None:
    run = await api.ask(api.as_(user), "crash the model")
    assert run["status"] == "failed" and "scripted failure" not in str(run["error"])
    assert (await api.ask(api.as_(user), "hello", thread_id=run["thread_id"]))["status"] == "succeeded"


async def test_one_active_run_per_thread(api: Client, user: str) -> None:
    run = await start_send(api, user)
    r = await api.http.post(
        "/v1/agents/assistant/runs",
        headers=api.as_(user),
        json={"input": "x", "thread_id": run["thread_id"]},
    )
    assert r.status_code == 409


@postgres_only
async def test_conversations_are_encrypted_at_rest(api: Client, user: str, database_url: str) -> None:
    import psycopg

    marker = "secretword"
    await api.ask(api.as_(user), f"{marker} {IBAN}")
    await start_send(api, user)
    with psycopg.connect(database_url) as c:
        for (table,) in c.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'").fetchall():
            for needle in (marker, IBAN, EMAIL):
                hits = c.execute(
                    f"SELECT count(*) FROM {table} t WHERE t::text LIKE %s OR t::text LIKE %s",
                    (f"%{needle}%", f"%{needle.encode().hex()}%"),
                ).fetchone()
                assert hits == (0,), f"{needle} is readable in {table}"


async def test_a_reader_gets_the_last_words_of_a_run_that_just_ended(
    api: Client, user: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, bus = await api.ask(api.as_(user), "hello"), api.c.runs._bus
    subscribe = bus.subscribe

    async def idle_first(channel: str, after: str | None = None) -> Any:
        yield None  # nothing yet; the run ends before the database is asked
        async for event in subscribe(channel, after):
            yield event

    monkeypatch.setattr(bus, "subscribe", idle_first)
    events = sse((await api.http.get(f"/v1/runs/{run['id']}/events", headers=api.as_(user))).text)
    assert "".join(d["text"] for kind, d, _ in events if kind == "message.delta") == "Echo: hello"
    assert [kind for kind, *_ in events][-1] == "run.succeeded"


async def test_a_question_can_be_asked_again_in_a_branch(api: Client, user: str) -> None:
    h = api.as_(user)

    async def before(run: Any) -> str:
        body = {"run_id": run["id"], "before": True}
        return (await api.http.post(f"/v1/threads/{run['thread_id']}/branch", headers=h, json=body)).json()[
            "id"
        ]

    async def said(thread: str) -> list[str]:
        return [
            m["content"]
            for m in (await api.http.get(f"/v1/threads/{thread}/messages", headers=h)).json()["data"]
            if m["role"] == "user"
        ]

    one = await api.ask(h, "one")
    first = await before(await api.ask(h, "two", thread_id=one["thread_id"]))
    again = await before(await api.ask(h, "three", thread_id=first))
    assert await said(first) == ["one", "three"] and await said(again) == ["one"]
    assert await said(await before(one)) == []
