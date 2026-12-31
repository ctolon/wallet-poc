"""What a conversation can do in its sandbox, and what it cannot. Against docker, or what SANDBOX_TEST describes."""

from __future__ import annotations

import contextlib
import json
import os
from typing import Any

import pytest
from pydantic_ai.workspaces import Workspace, WorkspaceTimeoutError

from tests.conftest import running
from tests.integration.test_api import make_agent
from tests.integration.test_runs import resume
from wallet_assistant.adapters.llm.fake import ScriptedChatModel
from wallet_assistant.adapters.skills.library import OWN as SKILLS
from wallet_assistant.agent_runtime.sandbox import base
from wallet_assistant.config.settings import SandboxSettings
from wallet_assistant.domain.models import new_id

GIVEN = json.loads(os.environ.get("SANDBOX_TEST") or '{"provider": "docker"}')
KIND = GIVEN["provider"]
HOME = "/sandbox" if KIND == "openshell" else GIVEN.get("work_dir", "/workspace")
SKILLS_AT = SandboxSettings.model_validate(GIVEN).skills_at
USER = {"openshell": "1000", "microvm": "0", "microsandbox": "0"}.get(KIND, "10001")

pytestmark = [
    pytest.mark.contract,
    pytest.mark.timeout(300),
    pytest.mark.skipif(
        KIND not in base.PROVIDERS, reason="SANDBOX_TEST does not name a provider of this project"
    ),
]


@pytest.fixture
async def sandbox(monkeypatch: pytest.MonkeyPatch) -> Any:
    limits = {"lifetime_seconds": 300, "command_seconds": 20, "memory_mb": 256}
    settings = SandboxSettings.model_validate({**limits, **GIVEN})
    using, machines = base.provider(settings), []
    start = using.open

    async def remember(name: str) -> Any:
        machines.append(await start(name))
        return machines[-1]

    monkeypatch.setattr(using, "open", remember)
    yield base.ThreadSandbox(settings, using)
    for machine in machines:
        with contextlib.suppress(Exception):  # the same one may be here twice
            await using.close(machine)


async def test_commands_and_files(sandbox: Any) -> None:
    machine = await sandbox.open(new_id())
    done = await machine.run("echo hi; echo oops >&2\nexit 3", shell=True)
    assert (done.exit_code, done.stdout, done.stderr) == (3, "hi\n", "oops\n")
    assert (await machine.run(["echo", "a b", "$HOME"])).stdout == "a b $HOME\n"
    files, big = Workspace(machine), bytes(range(256)) * 1000
    await files.write_bytes(f"{HOME}/a b/x.bin", big)
    assert await files.read_bytes(f"{HOME}/a b/x.bin") == big
    assert "a b" in [x.name for x in await files.list_dir(HOME)]
    with pytest.raises(FileNotFoundError):
        await files.read_bytes(f"{HOME}/none")


async def test_it_is_locked_down(sandbox: Any) -> None:
    machine = await sandbox.open(new_id())

    async def run(command: str, **options: Any) -> Any:
        return await machine.run(command, shell=True, **{"timeout": 20, **options})

    assert (await run("id -u; pwd")).stdout.split() == [USER, HOME]
    connect = "python3 -c \"import socket; socket.create_connection(('1.1.1.1', 443), 2)\""
    for command in ("ls /var/run/docker.sock", connect):
        assert (await run(command)).exit_code != 0, command
    if KIND not in ("microvm", "microsandbox"):  # there the commands are root, of a machine of their own
        assert (await run("touch /usr/bin/x")).exit_code != 0
        assert (await run("grep CapEff /proc/self/status")).stdout.split()[1] == "0" * 16
        with pytest.raises(OSError):
            await Workspace(machine).write_bytes("/etc/x", b"x")
    with pytest.raises(WorkspaceTimeoutError):
        await run("sleep 77", timeout=1)
    assert "sleep\x0077" not in (await run("cat /proc/[0-9]*/cmdline 2>/dev/null; true")).stdout
    assert (await run("python3 -c 'x = bytearray(700 * 2**20)'")).exit_code != 0
    assert (await run("echo still here")).exit_code == 0


async def test_conversations_are_separate_and_survive_another_process(sandbox: Any) -> None:
    first, second = new_id(), new_id()
    await (await sandbox.open(first)).run(f"echo secret > {HOME}/s", shell=True)
    assert (await (await sandbox.open(second)).run(f"cat {HOME}/s", shell=True)).exit_code != 0
    if KIND != "microvm":
        sandbox._open.clear()  # as in another worker process
    assert (await (await sandbox.open(first)).run(f"cat {HOME}/s", shell=True)).stdout == "secret\n"


async def test_scripts_of_skills_run(sandbox: Any) -> None:
    machine = await sandbox.open(new_id(), [SKILLS / "example-report"])
    script = f"python3 {SKILLS_AT}/example-report/scripts/check_report.py"
    done = await machine.run(f"printf '# Done\\n- a\\n' > r.md && {script} r.md", shell=True)
    assert (done.exit_code, done.stdout.strip()) == (0, "ok"), done.stderr
    other = await sandbox.open(new_id())
    assert (await other.run(f"ls {SKILLS_AT}", shell=True)).exit_code != 0  # an agent without the skill


@pytest.mark.skipif(KIND not in base.KEEPING, reason="this provider keeps nothing")
async def test_files_outlive_the_machine_only_when_persistent(sandbox: Any) -> None:
    async def content(thread: str) -> str:
        return (
            await (await sandbox.open(thread)).run(f"cat {HOME}/s 2>/dev/null; true", shell=True)
        ).stdout.strip()

    for keep, left in (("conversation", ""), ("persistent", "secret")):
        sandbox._s.keep, thread = keep, new_id()
        await (await sandbox.open(thread)).run(f"echo secret > {HOME}/s", shell=True)
        await sandbox._provider.close(sandbox._open.pop(sandbox.name(thread))[0])  # its time is over
        assert await content(thread) == left
        await sandbox.forget(thread)  # the conversation is deleted
        assert await content(thread) == ""
        await sandbox.forget(thread)


async def test_commands_know_the_headers_that_are_passed_on(make_settings: Any, user: str) -> None:
    async with running(
        make_settings(sandbox={**GIVEN, "headers_as_env": {"x-tenant-id": "TENANT_ID"}}), worker=False
    ) as api:
        agent, h = (
            await make_agent(api, sandbox=True),
            {**api.as_(user), "X-Tenant-Id": "acme's", "X-Other": "no"},
        )
        run = await api.ask(h, "run command echo tenant=$TENANT_ID other=$X_OTHER.", agent["slug"])
        assert "tenant=acme's other=." in run["output"], run
        await api.http.delete(f"/v1/threads/{run['thread_id']}", headers=api.as_(user))


async def test_an_agent_uses_it_with_approval(make_settings: Any, user: str) -> None:
    rules = {"tools": {"run_command": {"required": True}}}
    async with running(make_settings(sandbox=GIVEN, hitl=rules), worker=False) as api:
        agent = await make_agent(api, sandbox=True)
        run = await api.ask(api.as_(user), "run command echo $((6*7))", agent["slug"])
        assert run["status"] == "interrupted" and run["approvals"][0]["tool"] == "run_command"
        assert "42" in (await resume(api, user, run)).json()["output"]
        free = await make_agent(api, sandbox=True, tools=[])
        made = await api.ask(api.as_(user), f"write file {HOME}/n.txt", free["slug"])
        assert made["status"] == "succeeded", made
        again = await api.ask(
            api.as_(user), f"read file {HOME}/n.txt", free["slug"], thread_id=made["thread_id"]
        )
        assert "write file" in again["output"]
        await api.http.delete(f"/v1/threads/{made['thread_id']}", headers=api.as_(user))
        await api.http.delete(f"/v1/threads/{run['thread_id']}", headers=api.as_(user))
        if KIND == "docker":
            import docker

            mine = {"name": f"wallet-assistant-sandbox-{base.ThreadSandbox.name(run['thread_id'])}"}
            assert not docker.from_env().containers.list(filters=mine)


async def test_work_on_files_has_to_be_checked(make_settings: Any, user: str) -> None:
    async with running(make_settings(sandbox=GIVEN), worker=False) as api:
        agent = await make_agent(
            api, sandbox=True, verify_commands=["python3 -m unittest*"], smart_search=True
        )
        ScriptedChatModel.offered.clear()
        run = await api.ask(api.as_(user), f"write file {HOME}/n.txt", agent["slug"])
        assert run["status"] == "succeeded", run
        assert any("search" in name for name in ScriptedChatModel.offered[-1])
        plain = await make_agent(api, sandbox=True)
        other = await api.ask(api.as_(user), f"write file {HOME}/n.txt", plain["slug"])
        assert (
            run["usage"]["model_calls"] > other["usage"]["model_calls"]
        )  # it was sent back to run the check
        for thread in (run["thread_id"], other["thread_id"]):
            await api.http.delete(f"/v1/threads/{thread}", headers=api.as_(user))
