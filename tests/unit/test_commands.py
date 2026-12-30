from __future__ import annotations

import pytest

from wallet_assistant.agent_runtime.commands import matches, named, parts, refusal


@pytest.mark.parametrize(
    ("command", "used"),
    [
        ("ls -la", {"ls"}),
        ("cd /tmp && python3 x.py | head -3; rm -rf y", {"cd", "python3", "head", "rm"}),
        ("A=1 /usr/bin/curl x &\nwget y", {"curl", "wget"}),
        ("echo 'a; rm b' \"c | d\"", {"echo"}),
        ("(git status)", {"git"}),
        ("ls;rm x", {"ls", "rm"}),
        ("for f in *; do rm $f; done", {"for", "rm", "done"}),
        ("if true; then rm x; fi", {"true", "rm", "fi"}),
        ("{ rm x; }", {"rm", "}"}),
        ("! time rm x", {"rm"}),
        ("r\\\nm x", {"rm"}),
    ],
)
def test_programs(command: str, used: set[str]) -> None:
    assert {words[0] for words in named(command)} == used


def test_rules() -> None:
    assert refusal("anything $(at all", [], []) is None
    assert refusal("ls; rm x", [], ["rm"]) and not refusal("ls 'rm'", [], ["rm"])
    assert refusal("/bin/rm x", [], ["rm"]) and refusal("./ls", ["ls"], [])
    assert refusal("ls | sh", ["ls"], []) and not refusal("ls -l", ["ls"], [])
    for hidden in ("ls $(rm x)", "ls `rm x`", "ls 'open", "echo a >(rm x)", "X=rm; $X y"):
        assert "separate" in (refusal(hidden, ["ls"], []) or "")


@pytest.mark.parametrize(
    "line", ["ls # it's here\nrm x # it's done", "ls $'\\'' ; rm x #'", "cat <<EOF\nit's\nEOF\nrm x # '"]
)
def test_what_bash_reads_differently_is_refused(line: str) -> None:
    with pytest.raises(ValueError, match=r"command|\.\.\."):
        parts(line)


def test_only_the_program_itself_skips_the_question() -> None:
    assert all(matches(p, ["ls"]) for p in parts("ls -la; ls"))
    for other in ("./ls", "/tmp/x/ls", "PATH=/tmp/x ls", "do ls"):
        assert not matches(parts(other)[0], ["ls"])
