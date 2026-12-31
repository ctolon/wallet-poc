"""Lost outcomes, broken-off runs, races, and limits on what callers can consume."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from tests.conftest import (
    EMAIL,
    IBAN,
    KEY,
    Client,
    not_in_workflows,
    postgres_only,
    running,
    sse,
    steps_engine,
)
from tests.integration.test_runs import messenger, resume, sent, start_send
from wallet_assistant.adapters.llm.fake import ScriptedChatModel
from wallet_assistant.application import actions
from wallet_assistant.application.ports import RunContext
from wallet_assistant.domain.errors import OutcomeUnknown, QuotaExceeded, Unavailable
from wallet_assistant.domain.models import (
    Principal,
    Run,
    RunStatus,
    Scope,
    ToolExecution,
    args_hash,
    new_id,
    now,
)

ARGS = {"to": "a", "text": "b"}


async def ledger(api: Client, run_id: str) -> list[ToolExecution]:
    async with api.c.uow() as uow:
        return await uow.tool_executions.find(run_id=run_id)


async def test_model_learns_how_a_cancelled_call_ended(
    api: Client, user: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, app, before = api.as_(user), messenger(api), sent(api, user)
    run = await start_send(api, user)
    original = app.send

    async def slow(*args: Any, **kwargs: Any) -> Any:
        result = await original(*args, **kwargs)
        await asyncio.sleep(0.5)
        return result

    monkeypatch.setattr(app, "send", slow)
    assert (await resume(api, user, run, mode="async")).status_code == 202
    async with asyncio.timeout(10):
        while not await ledger(api, run["id"]):
            await asyncio.sleep(0.02)
    await api.http.post(f"/v1/runs/{run['id']}/cancel", headers=h)
    done = await api.until(h, run["id"], "cancelled", "succeeded")
    assert done["status"] == "cancelled" and done["usage"]["input_tokens"] >= run["usage"]["input_tokens"]
    assert sent(api, user) - before == 1
    ScriptedChatModel.seen.clear()
    await api.ask(h, "what happened?", thread_id=run["thread_id"])
    seen = str(list(ScriptedChatModel.seen))
    assert "MSG" in seen and "no result was recorded" not in seen


async def test_unreachable_system_during_recovery_is_reported_as_unknown(api: Client, user: str) -> None:
    app, act = messenger(api), api.c.actions
    run_id = new_id()
    key = f"{run_id}:call-1"
    await app.send(user, "a", "b", key)
    async with api.c.uow() as uow:
        await uow.tool_executions.add(
            ToolExecution(key, run_id, user, "send_message", args_hash("send_message", ARGS), created_at=now() - timedelta(minutes=5))
        )  # fmt: skip
        await uow.commit()

    async def down(*_: Any) -> Any:
        raise Unavailable("the system cannot be reached")

    async def never(key: str) -> Any:
        raise AssertionError("sent again")

    ctx = RunContext(run_id, "t", user, "a", attempt=2)
    with pytest.MonkeyPatch.context() as m:
        # The lookup is bound when the tool is registered.
        m.setitem(act._lookups, "send_message", down)
        with pytest.raises(OutcomeUnknown):
            await act.run(ctx, "call-1", "send_message", ARGS, never)
        assert (await ledger(api, run_id))[0].status == "unknown"
        assert await act.reconcile() >= 1
    # The system answers again: the entry settles itself.
    await act.reconcile()
    entry = (await ledger(api, run_id))[0]
    assert entry.status == "succeeded" and "MSG" in str(entry.result)


async def test_abandoned_call_becomes_visible(api: Client, user: str) -> None:
    run_id = new_id()
    async with api.c.uow() as uow:
        await uow.tool_executions.add(
            ToolExecution(f"{run_id}:c", run_id, user, "send_message", "x", created_at=now() - timedelta(minutes=5))
        )  # fmt: skip
        await uow.commit()
    assert await api.c.actions.reconcile() >= 1
    assert (await ledger(api, run_id))[0].status == "unknown"


async def test_result_survives_a_short_database_failure(
    api: Client, user: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await start_send(api, user)
    original, failures = actions.ActionService._record, []

    async def flaky(self: Any, *args: Any) -> Any:
        if len(failures) < 2:
            failures.append(1)
            raise ConnectionError("database")
        return await original(self, *args)

    monkeypatch.setattr(actions.ActionService, "_record", flaky)
    done = (await resume(api, user, run)).json()
    assert done["status"] == "succeeded" and "MSG" in done["output"] and len(failures) == 2
    assert (await ledger(api, run["id"]))[0].status == "succeeded"


async def test_slow_system_does_not_hold_database_connections(
    make_settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running(make_settings(database={"pool_size": 2}), worker=False) as api:
        app, original = messenger(api), messenger(api).send
        runs = [(c, await start_send(api, c)) for c in (f"slow-{new_id()}" for _ in range(8))]
        waiting, release = [], asyncio.Event()

        async def slow(*args: Any, **kwargs: Any) -> Any:
            waiting.append(1)
            await release.wait()
            return await original(*args, **kwargs)

        monkeypatch.setattr(app, "send", slow)
        tasks = [asyncio.create_task(resume(api, c, r)) for c, r in runs]
        async with asyncio.timeout(20):
            while len(waiting) < 8:  # more calls than the pool has connections
                await asyncio.sleep(0.02)
        release.set()
        assert {(await t).json()["status"] for t in tasks} == {"succeeded"}


async def test_second_approval_is_shown_to_a_late_listener(api: Client, user: str) -> None:
    from wallet_assistant.application.ports import RunEvent
    from wallet_assistant.domain.models import Approval

    run = await start_send(api, user)
    async with api.c.uow() as uow:  # the first question was answered; the run now waits for another one
        first = run["approvals"][0]["id"]
        await uow.approvals.cas(first, {}, status="consumed")
        second = await uow.approvals.add(
            Approval(run["id"], run["thread_id"], user, "i2", 0, "send_message", {"to": "1"}, "h", "s", ["approve"], now() + timedelta(minutes=5))
        )  # fmt: skip
        await uow.commit()
    await api.c.bus.publish(run["id"], RunEvent("run.interrupted", {"approvals": [{"id": second.id}]}))
    r = await api.http.get(f"/v1/runs/{run['id']}/events", headers=api.as_(user))
    asked = [d["approvals"][0]["id"] for t, d, _ in sse(r.text) if t == "run.interrupted"]
    assert asked == [first, second.id]


async def test_resumed_stream_starts_after_the_decision(api: Client, user: str) -> None:
    run = await start_send(api, user)
    events = [e[0] for e in sse((await resume(api, user, run, mode="stream")).text)]
    assert events[0] == "run.started" and events[-1] == "run.succeeded" and "run.interrupted" not in events


async def test_lost_worker_run_is_closed_completely(api: Client, user: str) -> None:
    first = await api.ask(api.as_(user), "hello")
    async with api.c.uow() as uow:
        lost = Run(
            first["thread_id"], first["agent_id"], 1, user, [{"role": "user", "content": "x"}], status=RunStatus.RUNNING, attempt=99,
            lease_until=now() - timedelta(seconds=1),
        )  # fmt: skip
        await uow.runs.add(lost)
        await uow.commit()
    await api.c.runs.recover()
    done = await api.until(api.as_(user), lost.id, "failed")
    assert done["error"]["code"] == "worker_lost"
    events = sse((await api.http.get(f"/v1/runs/{lost.id}/events", headers=api.as_(user))).text)
    assert events[-1][0] == "run.failed"


async def test_large_bodies_are_refused_before_authentication(api: Client) -> None:
    big = b"x" * (2 * 2**20)

    async def chunks() -> Any:
        for _ in range(4):
            yield big[: 2**19]

    for content in (big, chunks()):
        r = await api.http.post("/v1/threads", content=content)
        assert r.status_code == 413 and r.headers["x-frame-options"] == "DENY"
    ok = await api.http.get("/health/live")
    assert ok.headers["x-content-type-options"] == "nosniff"


async def test_open_streams_are_limited(make_settings: Any, user: str) -> None:
    from wallet_assistant.api import views

    settings = make_settings(features={"rate_limit": True}, rate_limit={"concurrent_streams": 1})
    async with running(settings, worker=False) as api:
        h = api.as_(user)
        run = await api.ask(h, "hello")
        principal = None

        original = views.check_streams

        def spy(c: Any, p: Any) -> None:
            nonlocal principal
            principal = p
            original(c, p)

        with pytest.MonkeyPatch.context() as m:
            m.setattr("wallet_assistant.api.routers.conversations.check_streams", spy)
            assert (await api.http.get(f"/v1/runs/{run['id']}/events", headers=h)).status_code == 200
        who = (principal.subject, principal.user_id)  # type: ignore[union-attr]
        assert who not in views._open_streams  # closed streams are given back
        views._open_streams[who] = 1
        try:
            assert (await api.http.get(f"/v1/runs/{run['id']}/events", headers=h)).status_code == 429
        finally:
            del views._open_streams[who]


async def test_retention_removes_only_old_conversations(api: Client, user: str) -> None:
    h = api.as_(user)
    old, new = await api.ask(h, "old"), await api.ask(h, "new")
    async with api.c.uow() as uow:
        await uow.threads.cas(old["thread_id"], {}, updated_at=now() - timedelta(days=40))
        await uow.commit()
    assert await api.c.threads.purge(now() - timedelta(days=30)) >= 1
    left = [t["id"] for t in (await api.http.get("/v1/threads", headers=h)).json()["data"]]
    assert left == [new["thread_id"]]


async def test_conversation_gets_a_title_and_messages_name_their_run(api: Client, user: str) -> None:
    h = api.as_(user)
    run = await api.ask(h, "Hello,\n tell me " + "more " * 40)
    title = (await api.http.get(f"/v1/threads/{run['thread_id']}", headers=h)).json()["title"]
    assert title.startswith("Hello, tell me more") and len(title) <= 60
    messages = (await api.http.get(f"/v1/threads/{run['thread_id']}/messages", headers=h)).json()["data"]
    assert [m["run_id"] for m in messages] == [run["id"]] * 2


async def test_feedback_is_listed_without_personal_data(api: Client, user: str) -> None:
    run = await api.ask(api.as_(user), "hello")
    body = {"score": -1, "comment": f"wrong {IBAN}"}
    await api.http.post(f"/v1/runs/{run['id']}/feedback", headers=api.as_(user), json=body)
    r = await api.http.get("/v1/admin/feedback?score=-1", headers=api.admin)
    entry = next(x for x in r.json()["data"] if x["run_id"] == run["id"])
    assert entry["comment"] == "wrong [IBAN]" and user not in r.text
    assert (await api.http.get("/v1/admin/feedback", headers=api.as_(user))).status_code == 403


async def test_null_resets_an_agent_setting(api: Client) -> None:
    config = {"system_prompt": "x", "temperature": 0.3, "max_model_calls": 7}
    body = {"slug": f"reset-{new_id()}", "name": "r", "config": config}
    made = (await api.http.post("/v1/agents", headers=api.admin, json=body)).json()
    patch = {"config": {"temperature": None, "max_model_calls": None}}
    r = await api.http.patch(f"/v1/agents/{made['id']}", headers=api.admin, json=patch)
    assert r.status_code == 200, r.text
    assert (r.json()["config"]["temperature"], r.json()["config"]["max_model_calls"]) == (None, 25)
    missing = {"config": {"system_prompt": None}}
    assert (
        await api.http.patch(f"/v1/agents/{made['id']}", headers=api.admin, json=missing)
    ).status_code == 422


async def test_deployment_key_is_registered_once(api: Client) -> None:
    plain = f"abk_{new_id().replace('-', '')[-12:]}_{'s' * 40}"
    assert await api.c.api_keys.ensure("cli", "web", ["chat", "act_as"], plain)
    assert not await api.c.api_keys.ensure("cli", "web", ["admin"], plain)
    found = await api.c.api_keys.authenticate(plain)
    assert found and found.scopes == ["chat", "act_as"]


@postgres_only
async def test_retention_keeps_a_conversation_used_meanwhile(
    api: Client, user: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = api.as_(user)
    a, b = await api.ask(h, "one"), await api.ask(h, "two")
    async with api.c.uow() as u:
        await u.threads.cas(a["thread_id"], {}, updated_at=now() - timedelta(days=50))
        await u.threads.cas(b["thread_id"], {}, updated_at=now() - timedelta(days=40))
        await u.commit()
    orig, n = api.c.runtime.delete_thread, []

    async def dt(tid):
        if not n:
            n.append(1)
            assert (await api.ask(h, "new message", thread_id=b["thread_id"]))["status"] == "succeeded"
        await orig(tid)

    monkeypatch.setattr(api.c.runtime, "delete_thread", dt)
    await api.c.threads.purge(now() - timedelta(days=30))
    r = await api.http.get(f"/v1/threads/{b['thread_id']}", headers=h)
    assert r.status_code == 200, "conversation written in a moment ago was deleted"


async def test_refused_erase_changes_nothing(api: Client, user: str) -> None:
    h = api.as_(user)
    await start_send(api, user)
    done = await api.ask(h, "keep me")  # newest, removed first
    r = await api.http.post("/v1/privacy/erase", headers=h)
    assert r.status_code == 409
    ms = (await api.http.get(f"/v1/threads/{done['thread_id']}/messages", headers=h)).json()["data"]
    assert ms, "409 but messages are gone"


async def test_a_receipt_is_only_reported_for_its_own_request(
    api: Client, user: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, app = api.as_(user), messenger(api)
    run = await start_send(api, user)
    tid = run["thread_id"]
    orig = app.send

    async def slow(*a, **k):
        r = await orig(*a, **k)
        await asyncio.sleep(0.5)
        return r

    monkeypatch.setattr(app, "send", slow)
    await resume(api, user, run, mode="async")
    while not await ledger(api, run["id"]):
        await asyncio.sleep(0.02)
    await api.http.post(f"/v1/runs/{run['id']}/cancel", headers=h)
    await api.until(h, run["id"], "cancelled")
    monkeypatch.setattr(app, "send", orig)
    await api.ask(h, "what happened", thread_id=tid)
    r3 = await api.ask(h, f'Send a message to {EMAIL}: "another"', thread_id=tid)
    assert r3["status"] == "interrupted"
    await api.http.post(f"/v1/runs/{r3['id']}/cancel", headers=h)
    await api.ask(h, "hello", thread_id=tid)
    st = (await api.http.get(f"/v1/threads/{tid}/state", headers=h)).json()["messages"]
    tools = [m for m in st if m["role"] == "tool"]
    assert not (len(tools) == 2 and "MSG" in tools[1]["content"]), (
        "a message that was never sent is reported with a receipt"
    )


async def test_run_cannot_start_while_its_thread_is_erased(
    api: Client, user: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = api.as_(user)
    tid = (await api.ask(h, "one"))["thread_id"]
    late, original = [], api.c.bus.forget

    async def forget(channels):
        late.append(
            asyncio.create_task(
                api.http.post(
                    "/v1/agents/assistant/invoke", headers=h, json={"input": "secret", "thread_id": tid}
                )
            )
        )
        await asyncio.sleep(0.3)
        await original(channels)

    monkeypatch.setattr(api.c.bus, "forget", forget)
    assert (await api.http.post("/v1/privacy/erase", headers=h)).status_code == 200
    assert (await late[0]).status_code == 404
    async with steps_engine(api.c) as engine, engine.connect() as c:
        query = sa.text("select count(*) from checkpoints where thread_id=:t")
        assert (await c.execute(query, {"t": tid})).scalar() == 0


async def test_worker_that_lost_its_run_cannot_act(api: Client, user: str) -> None:
    from wallet_assistant.application.ports import RunContext
    from wallet_assistant.domain.errors import Forbidden

    run = await start_send(api, user)
    args = run["approvals"][0]["args"]
    async with api.c.uow() as u:
        await u.approvals.cas(run["approvals"][0]["id"], {}, status="approved")
        await u.runs.cas(run["id"], {}, status="failed")
        await u.commit()
    with pytest.raises(Forbidden):
        ctx = RunContext(run["id"], run["thread_id"], user, "a", attempt=1)
        await api.c.actions.run(ctx, "late", "send_message", args, None)
    assert not await ledger(api, run["id"])


async def test_operator_settles_an_unknown_outcome(api: Client, user: str) -> None:
    from wallet_assistant.domain.errors import Conflict

    key = f"{new_id()}:c"
    async with api.c.uow() as u:
        await u.tool_executions.add(ToolExecution(key, key[:-2], user, "send_message", "x", status="unknown"))
        await u.commit()
    await api.c.actions.settle(key, "failed", "they say no")
    assert (await ledger(api, key[:-2]))[0].result["note"] == "they say no"
    with pytest.raises(Conflict):
        await api.c.actions.settle(key, "succeeded", "again")


async def test_reconcile_reaches_every_entry(api: Client, user: str) -> None:
    run_id = new_id()
    key = f"{run_id}:c"
    await messenger(api).send(user, "a", "b", key)
    async with api.c.uow() as uow:
        for _ in range(200):  # older entries nobody can answer for
            old = now() - timedelta(days=9)
            await uow.tool_executions.add(
                ToolExecution(
                    f"{new_id()}:c", new_id(), user, "other_tool", "x", status="unknown", created_at=old
                )
            )
        await uow.tool_executions.add(
            ToolExecution(key, run_id, user, "send_message", "x", created_at=now() - timedelta(minutes=9))
        )
        await uow.commit()
    await api.c.actions.reconcile()
    status = (await ledger(api, run_id))[0].status
    async with api.c.uow() as uow:
        await uow.tool_executions.delete(tool="other_tool", user_id=user)
        await uow.commit()
    assert status == "succeeded"


@postgres_only
async def test_operator_commands_work_in_production(
    make_settings: Any, database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.unit.test_domain import make
    from wallet_assistant import cli

    settings = make(database={"url": database_url}, security={"encryption_key": KEY})
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    await cli.create_key("x", ["chat"])


async def test_daily_token_quota(make_settings: Any, user: str) -> None:
    async with running(make_settings(quota={"tokens_per_day": 5}), worker=False) as api:
        assert (await api.ask(api.as_(user), "hello, this costs a few tokens"))["status"] == "succeeded"
        r = await api.http.post("/v1/agents/assistant/invoke", headers=api.as_(user), json={"input": "x"})
        assert r.status_code == 429 and "quota" in r.json()["detail"]
        assert (await api.ask(api.as_("other-" + user), "hello"))["status"] == "succeeded"
        for thread in (await api.http.get("/v1/threads", headers=api.as_(user))).json()["data"]:
            assert (
                await api.http.delete(f"/v1/threads/{thread['id']}", headers=api.as_(user))
            ).status_code == 204
        r = await api.http.post("/v1/agents/assistant/invoke", headers=api.as_(user), json={"input": "x"})
        assert r.status_code == 429  # deleting the conversation gives nothing back


async def test_runs_at_the_same_time_cannot_pass_the_quota_together(make_settings: Any, user: str) -> None:
    async with running(
        make_settings(quota={"tokens_per_day": 1000, "tokens_per_run": 400}), worker=False
    ) as api:
        who = Principal(user, "user", frozenset({Scope.CHAT}), user)

        async def start() -> Run | None:
            try:
                return await api.c.runs.create(who, "assistant", [{"role": "user", "content": "hello"}])
            except QuotaExceeded:
                return None

        made = [r for r in await asyncio.gather(*(start() for _ in range(6))) if r]
        assert sorted(r.token_limit or 0 for r in made) == [
            200,
            400,
            400,
        ]  # together the day, and not a token more
        await api.c.runs.cancel(who, made[0].id)  # what was not used is free again
        assert await start()


async def test_a_run_ends_at_its_token_limit(make_settings: Any, user: str) -> None:
    async with running(make_settings(quota={"tokens_per_run": 1}), worker=False) as api:
        run = await api.ask(api.as_(user), "hello")
        assert run["status"] == "failed" and run["error"]["code"] == "quota_exceeded"


@not_in_workflows
async def test_a_death_between_the_answer_and_its_checkpoint_loses_nothing(
    api: Client, user: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await api.ask(api.as_(user), "hello")
    async with api.c.uow() as uow:
        run = await uow.runs.get(first["id"])
        config = (await uow.agent_versions.find(limit=1, agent_id=run.agent_id))[0].config
    run = replace(run, id=new_id(), input=[{"role": "user", "content": "hello world to Ada"}])
    ctx = RunContext(run.id, run.thread_id, user, run.agent_id, attempt=1)
    store, saves = api.c.runtime._store, []
    save = store.save

    async def dies(*args: Any, **kwargs: Any) -> None:
        if saves:
            raise ConnectionError("the process is gone")
        saves.append(1)
        await save(*args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(store, "save", dies)
        with pytest.raises(ConnectionError):
            async for _ in api.c.runtime.execute(run, config, ctx, None, resume=False):
                pass
    probe = await api.c.runtime.probe(run, config)
    assert probe.started and not probe.finished
    async for _ in api.c.runtime.execute(run, config, ctx, None, resume=True):
        pass
    probe = await api.c.runtime.probe(run, config)
    assert probe.finished and probe.output == "Hello, Ada!"
