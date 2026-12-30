"""Headers that travel on."""

from __future__ import annotations

import pytest

from wallet_assistant.agent_runtime.forwarding import current_run, forwarded
from wallet_assistant.application.client_headers import select
from wallet_assistant.application.ports import RunContext

SENT = {
    "X-Corp-Id": "7",
    "X-Corp-Role": "x",
    "Authorization": "Bearer t",
    "Cookie": "c",
    "Host": "h",
    "Content-Length": "3",
}


@pytest.mark.parametrize(
    ("patterns", "names"),
    [([], []), (["x-corp-id"], ["x-corp-id"]), (["X-Corp-*"], ["x-corp-id", "x-corp-role"]), (["*"], ["x-corp-id", "x-corp-role"]),
     (["*", "Authorization"], ["x-corp-id", "x-corp-role", "authorization"]), (["host", "content-*"], [])],
)  # fmt: skip
def test_credentials_only_by_name(patterns: list[str], names: list[str]) -> None:
    assert list(select(SENT, patterns)) == names


def test_the_configuration_wins_over_the_client() -> None:
    assert forwarded(["*"]) == {}  # outside of a run
    token = current_run.set(
        RunContext("r", "t", "u", "a", client_headers=select(SENT, ["*", "authorization"]))
    )
    try:
        assert forwarded(["authorization", "x-corp-id"], ["Authorization"]) == {"x-corp-id": "7"}
        assert "Bearer t" not in repr(current_run.get())
    finally:
        current_run.reset(token)
