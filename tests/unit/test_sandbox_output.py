"""A machine must not send this process more than it can hold."""

import shlex
import subprocess

import pytest

from wallet_assistant.agent_runtime.sandbox.shell import capped

MOST = 2 * 2**20


@pytest.mark.parametrize(
    ("script", "code", "out", "err"),
    [
        ("echo a; echo bc >&2; exit 3", 3, 2, 3),
        ("yes | head -c 100000000; echo e >&2; exit 7", 7, MOST, 2),
        ("printf '%s\\n' \"it's\"", 0, 5, 0),
    ],
)
def test_output_is_cut_inside_of_the_machine(script: str, code: int, out: int, err: int) -> None:
    done = subprocess.run(shlex.split(capped(script, MOST)), capture_output=True, timeout=30, check=False)
    assert (done.returncode, len(done.stdout), len(done.stderr)) == (code, out, err)
