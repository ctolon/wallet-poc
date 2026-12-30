"""Which calls wait for the user."""

from __future__ import annotations

from typing import Any

import pytest

from wallet_assistant.agent_runtime.approvals import SHELL, Approvals
from wallet_assistant.agent_runtime.tools.base import RegisteredTool, Registry
from wallet_assistant.config.settings import HitlSettings


def approvals(on: bool = True, **settings: Any) -> Approvals:
    tools: Any = Registry()
    for name, writes, source in (
        ("greet", False, ""),
        ("send_message", True, ""),
        ("create_issue", True, "mcp:github"),
        ("list_issues", False, "mcp:github"),
        ("ask_billing", True, "a2a:billing"),
    ):
        tools[name] = RegisteredTool(None, writes, source)  # type: ignore[arg-type]
    return Approvals(on, HitlSettings.model_validate(settings), tools)


ALL = ["greet", "send_message", "create_issue", "list_issues", "ask_billing", "write_file", SHELL]


def asking(a: Approvals, **more: Any) -> list[str]:
    return [t for t in ALL if a.asks(t, **more)]


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ({}, ["send_message", "create_issue", "ask_billing"]),
        ({"policy": "all"}, ALL),
        ({"policy": "none"}, []),
        ({"tools": {"mcp:github/*": {"required": False}}}, ["send_message", "ask_billing"]),
        ({"policy": "none", "tools": {"mcp:*": {}, SHELL: {}}}, ["create_issue", "list_issues", SHELL]),
        (
            {
                "policy": "all",
                "tools": {
                    "*_issues": {"required": False},
                    "list_issues": {},
                    "a2a:billing/*": {"required": False},
                },
            },
            [t for t in ALL if t != "ask_billing"],
        ),
    ],
)
def test_policy_and_rules(settings: dict[str, Any], expected: list[str]) -> None:
    assert asking(approvals(**settings)) == expected
    assert asking(approvals(False, **settings)) == [] and approvals(False).asks("ask_user")


def test_agents_can_be_stricter_and_only_with_permission_looser() -> None:
    own = {"greet": "ask", "send_*": "skip", "mcp:github/*": "skip"}
    assert asking(approvals(), own=own) == ["greet", "send_message", "create_issue", "ask_billing"]
    assert approvals().refused(own) and not approvals().refused({"greet": "ask"})
    free = approvals(agents_may_skip=True, tools={"create_issue": {"enforced": True}})
    assert asking(free, own=own) == ["greet", "create_issue", "ask_billing"] and not free.refused(own)


def test_commands() -> None:
    def ask(line: str, **settings: Any) -> bool:
        return approvals(**settings).asks(SHELL, {"command": line})

    some = {"commands": {"ask": ["rm", "git push"]}}
    assert approvals(**some).asks(SHELL)  # it could
    assert (
        ask("cd /x && /bin/rm -r y", **some)
        and ask("git push origin", **some)
        and ask("echo $(date)", **some)
    )
    assert not ask("git status; ls", **some)
    most: Any = {"policy": "all", "commands": {"skip": ["ls", "cat *.txt"]}}
    assert not ask("ls -l | cat a.txt", **most)
    assert ask("ls; python x.py", **most) and ask("ls > file", **most) and ask("", **most)


def test_after_text_of_strangers_no_rule_lets_a_change_pass() -> None:
    a = approvals(
        policy="none", untrusted=["web_*", "mcp:*"], commands={"skip": ["ls"]}, agents_may_skip=True
    )
    assert a.exposes("web_search") and a.exposes("create_issue") and not a.exposes("greet")
    assert not a.asks("send_message") and a.asks("send_message", exposed=True)
    assert a.asks("send_message", own={"*": "skip"}, exposed=True) and a.asks(
        SHELL, {"command": "ls"}, exposed=True
    )
    assert a.asks("save_memory", exposed=True) and not a.asks("greet", exposed=True)
    write = lambda path: a.asks("write_file", {"file_path": path, "path": path}, exposed=True)  # noqa: E731
    assert write("/memories/a.md") and write("/x/../memories/a.md") and not write("/draft.md")
    assert not approvals(policy="none").asks(
        "send_message", exposed=True
    )  # nothing is named, nothing changes


def test_the_terms_of_a_question() -> None:
    a = approvals(tools={"mcp:*": {"decisions": ["approve"], "expires_in_seconds": 5}})
    assert a.terms("create_issue") == (["approve"], 5) and a.terms("greet") == (["approve", "reject"], 600)
    assert a.terms("ask_user")[0] == ["answer", "reject"]
