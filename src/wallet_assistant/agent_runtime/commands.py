"""Which programs an agent may start in its sandbox.

This keeps a model on its path. It is no wall: a permitted `python` or `sh` can start anything. The walls are the sandbox and `sandbox.policy`.
"""

from __future__ import annotations

import shlex
from collections.abc import Collection
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

ENDS = set(";&|()")
BEFORE = {
    "do",
    "then",
    "else",
    "elif",
    "if",
    "while",
    "until",
    "!",
    "{",
    "time",
    "command",
    "exec",
    "nohup",
}  # a program may follow
# Here bash and this file could read a line differently, so nothing after it can be trusted.
UNCLEAR = {
    "`": "a command inside a command",
    "$(": "a command inside a command",
    "<(": "a command inside a command",
    ">(": "a command inside a command",
    "$'": "$'...'",
}


def parts(command: str) -> list[list[str]]:
    """The words of every simple command in a line, as written. Raises ValueError when that cannot be told."""
    if found := next((why for mark, why in UNCLEAR.items() if mark in command), None):
        raise ValueError(found)
    lexer = shlex.shlex(command.replace("\\\n", "").replace("\n", " ; "), posix=True, punctuation_chars=True)
    lexer.whitespace_split, lexer.commenters = True, ""
    out, words = list[list[str]](), list[str]()
    for word in [*lexer, ";"]:
        if word.startswith(("#", "<<")):
            raise ValueError("a comment or a text inside the command")
        if word and set(word) <= ENDS:
            if words:
                out.append(words)
            words = []
        else:
            words.append(word)
    return out


def _is_variable(word: str) -> bool:
    return word.partition("=")[0].isidentifier() and "=" in word


def program(words: list[str]) -> list[str]:
    """The command without what may stand before its program: `VAR=value`, `then`, `!`."""
    start = next((i for i, w in enumerate(words) if w not in BEFORE and not _is_variable(w)), None)
    if start is None:
        return []
    if "$" in words[start]:
        raise ValueError("a program in a variable")
    return words[start:]


def named(command: str) -> list[list[str]]:
    """Every simple command, starting with the bare name of its program: `rm` also for `/bin/rm`."""
    return [[PurePosixPath(p[0]).name, *p[1:]] for words in parts(command) if (p := program(words))]


def matches(words: list[str], patterns: Collection[str]) -> bool:
    """`git push` fits `git push origin main`; `*` stands for anything."""
    line = " ".join(words)
    return any(fnmatchcase(line, p) or fnmatchcase(line, f"{p} *") for p in patterns)


def refusal(command: str, allowed: Collection[str], denied: Collection[str]) -> str | None:
    """What to tell the model when a command may not run."""
    if not allowed and not denied:
        return None
    try:
        used = {p[0] for words in parts(command) if (p := program(words))}
    except ValueError as e:
        return f"Not run: write it as separate, simple commands ({e})."
    # `./ls` is another program than `ls`, but `/bin/rm` is as bad as `rm`.
    if bad := sorted(x for x in used if PurePosixPath(x).name in denied or (allowed and x not in allowed)):
        return f"Not run: {', '.join(bad)} is not permitted here." + (
            f" Permitted: {', '.join(sorted(allowed))}." if allowed else ""
        )
    return None
