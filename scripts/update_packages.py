"""Moves the packages the harness is built on to their newest releases, in pyproject.toml and uv.lock.

    uv run --no-project scripts/update_packages.py --summary update.md

An exact pin (==) follows the newest stable release. A range stays as it is: uv.lock takes the newest release inside it, and
the summary names one outside of it. The file `update.md` is only written when something changed.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import tomllib
import urllib.request
from collections.abc import Callable
from pathlib import Path

HARNESS = [
    "pydantic-ai-slim",
    "pydantic-ai-harness",
]
Versions = dict[str, str]


def newest(package: str) -> str:
    """The newest release that is neither withdrawn nor a pre-release, unless there are only those."""
    with urllib.request.urlopen(f"https://pypi.org/pypi/{package}/json", timeout=30) as answer:
        return json.load(answer)["info"]["version"]


def requirement(package: str) -> re.Pattern[str]:
    return re.compile(rf'("{re.escape(package)}(?:\[[^\]"]*\])?)((?:==|>=)[^"]*)"')


def bump(pyproject: str, package: str, version: str) -> str:
    """pyproject.toml with the exact pin of the package moved. Ranges are left alone."""
    return requirement(package).sub(lambda m: f'{m[1]}=={version}"' if m[2].startswith("==") else m[0], pyproject)


def locked(lock: str) -> Versions:
    return {p["name"]: p["version"] for p in tomllib.loads(lock)["package"] if "version" in p}


def summary(old: Versions, new: Versions, latest: Versions, refused: dict[str, str]) -> str:
    """Markdown for the pull request."""
    changed = [n for n in sorted(old.keys() | new.keys()) if old.get(n) != new.get(n)]
    main, others = [n for n in changed if n in HARNESS], [n for n in changed if n not in HARNESS]

    def table(names: list[str]) -> str:
        rows = [f"| {n} | {old.get(n, 'new')} | {new.get(n, 'removed')} |" for n in names]
        return "\n".join(["| Package | Before | After |", "|---|---|---|", *rows])

    parts = [table(main)] if main else ["No main package changed."]
    if held := [f"- {n} {v} is out, the project has {new[n]}" for n, v in latest.items() if n in new and new[n] != v and n not in refused]:
        parts.append("Newer releases that the ranges in `pyproject.toml` do not allow:\n\n" + "\n".join(held))
    if refused:
        parts.append("Could not be moved, because the packages do not fit together:\n\n" + "\n".join(f"- {n} {v}" for n, v in refused.items()))
    if others:
        parts.append(f"<details><summary>Other packages: {len(others)}</summary>\n\n{table(others)}\n\n</details>")
    return "\n\n".join(parts) + "\n"


def update(root: Path, lock: Callable[[list[str]], bool], find: Callable[[str], str] = newest) -> str | None:
    """Changes the two files. `lock` brings uv.lock up to date and says whether that was possible. Returns the summary."""
    project, lock_file = root / "pyproject.toml", root / "uv.lock"
    before = locked(lock_file.read_text())
    names = [n for n in HARNESS if requirement(n).search(project.read_text())]
    latest, refused = {n: find(n) for n in names}, dict[str, str]()

    def move(some: list[str]) -> bool:
        kept = project.read_text(), lock_file.read_text()
        text = kept[0]
        for name in some:
            text = bump(text, name, latest[name])
        project.write_text(text)
        if lock(some):
            return True
        project.write_text(kept[0])
        lock_file.write_text(kept[1])
        return False

    if not move(names):  # one of them does not fit: move those that do
        refused = {n: latest[n] for n in names if not move([n])}
    after = locked(lock_file.read_text())
    return summary(before, after, latest, refused) if after != before else None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--summary", type=Path, help="write what changed to this file, as Markdown")
    given = parser.parse_args()
    root = Path(__file__).resolve().parent.parent

    def lock(names: list[str]) -> bool:
        return subprocess.run(["uv", "lock", *(f"--upgrade-package={n}" for n in names)], cwd=root, check=False).returncode == 0

    text = update(root, lock)
    print(text or "Everything is up to date.")
    if text and given.summary:
        given.summary.write_text(text)


if __name__ == "__main__":
    main()
