"""Brings changes of the template into this project, or changes one of its options: `make upgrade`.

Renders the template as it was when this project was made and as it is now, and applies the difference on a branch of
its own. What you changed stays; where both changed the same lines, git marks a conflict.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RECORD = ".template.json"
NOT_MERGED = ("uv.lock",)  # written again afterwards
COMMIT = "^{commit}"  # a tag stands for its commit
NOBODY = {f"GIT_{who}_{what}": value for who in ("AUTHOR", "COMMITTER") for what, value in (("NAME", "template"), ("EMAIL", "template@localhost"))}


def tried(*args: str, cwd: Path = ROOT, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, env={**os.environ, **(env or {})}, capture_output=True, text=True, check=False)


def git(*args: str, cwd: Path = ROOT, env: dict[str, str] | None = None, check: bool = True) -> str:
    done = tried(*args, cwd=cwd, env=env)
    if check and done.returncode:
        sys.exit(f"git {args[0]} failed: {done.stderr.strip() or done.stdout.strip()}")
    return done.stdout.strip()


def render(template: Path, commit: str, answers: dict[str, object], folder: Path) -> Path:
    git("checkout", "-q", "--detach", commit, cwd=template)
    given = [f"{k}={str(v).lower() if isinstance(v, bool) else v}" for k, v in answers.items()]
    command = ["uvx", "cookiecutter", "--no-input", "-o", str(folder), str(template), *given]
    done = subprocess.run(command, env={**os.environ, "AGENTBURST_NO_LOCK": "1"}, capture_output=True, text=True)
    if done.returncode:
        sys.exit(f"the template could not be rendered at {commit[:10]}:\n{done.stderr[-2000:]}")
    return next(folder.iterdir())


def commit_of(folder: Path, index: Path, *parents: str) -> str:
    """The files of a folder as a commit in this repository, without touching the index or a branch."""
    env = {**NOBODY, "GIT_INDEX_FILE": str(index), "GIT_WORK_TREE": str(folder), "GIT_DIR": git("rev-parse", "--absolute-git-dir")}
    for name in NOT_MERGED:
        (folder / name).unlink(missing_ok=True)
    git("add", "-A", ".", cwd=folder, env=env)
    tree = git("write-tree", cwd=folder, env=env)
    return git("commit-tree", tree, *(x for p in parents for x in ("-p", p)), "-m", "template", env=env)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--to", default="", help="branch, tag or commit of the template; its newest state when empty")
    parser.add_argument("--from", dest="since", default="", help="the state this project was made of, if it is not in the record")
    parser.add_argument("--template", default="", help="where the template is now, if it has moved")
    parser.add_argument("--set", action="append", default=[], metavar="OPTION=VALUE", help="change an answer, such as mcp=true")
    parser.add_argument("--check", action="store_true", help="only say what is new; the exit code is 1 when there is something")
    args = parser.parse_args()

    record = json.loads((ROOT / RECORD).read_text(encoding="utf-8"))
    source, since = args.template or record["template"], args.since or record["commit"]
    if not since:
        sys.exit("this project was made of a template without a commit; name the state it came from with --from")
    if Path(git("rev-parse", "--show-toplevel")).resolve() != ROOT:
        sys.exit("this project must be the root of its git repository")
    if not args.check and git("status", "--porcelain"):
        sys.exit("commit or stash your changes first")

    with tempfile.TemporaryDirectory(prefix="upgrade-") as temporary:
        work, template = Path(temporary), Path(temporary) / "template"
        git("clone", "-q", source, str(template), cwd=work)
        start = git("rev-parse", "--verify", "-q", since + COMMIT, cwd=template, check=False)
        if not start:
            sys.exit(f"the template at {source} has no commit {since}")
        found = [git("rev-parse", "--verify", "-q", x + COMMIT, cwd=template, check=False) for x in ((f"origin/{args.to}", args.to) if args.to else ("origin/HEAD",))]
        end = next((x for x in found if x), "")
        if not end:
            sys.exit(f"the template at {source} has no '{args.to}'")
        changes = git("log", "--oneline", "--no-decorate", f"{start}..{end}", cwd=template)
        print(f"changes in the template since {start[:10]}:\n{changes or '  none'}")
        if args.check:
            sys.exit(1 if changes else 0)
        old = dict(record["answers"])
        given = dict(x.partition("=")[::2] for x in args.set)
        if unknown := set(given) - set(json.loads(git("show", f"{end}:cookiecutter.json", cwd=template))):
            sys.exit(f"the template has no option {', '.join(sorted(unknown))}")
        if fixed := {"project_slug", "package_name"} & set(given):
            sys.exit(f"{', '.join(sorted(fixed))} cannot be changed here, because it renames folders with your files")
        if start == end and not given:
            return
        before = render(template, start, old, work / "old")
        shutil.copy(ROOT / RECORD, before)  # as it is here, also after --from or --template: the new one replaces it
        base = commit_of(before, work / "index-old")
        new = commit_of(render(template, end, {**old, **given}, work / "new"), work / "index-new", base)

    # Git asks before it replaces a file that it does not know, but not when .gitignore names the file.
    added = git("diff", "--name-only", "--diff-filter=A", base, new).splitlines()
    if lost := [x for x in added if (ROOT / x).exists() and not git("ls-files", x)]:
        sys.exit("nothing was changed: the template has new files where you have files that git does not know:\n  " + "\n  ".join(lost))

    branch = f"template-{end[:10]}" + "".join(f"-{k}" for k in sorted(given))
    git("switch", "-q", "-c", branch)
    # The new state has the old one as its parent, so picking it is a three-way merge with this project.
    picked = tried("-c", "merge.conflictStyle=zdiff3", "cherry-pick", "--no-commit", "--allow-empty", "--keep-redundant-commits", new)
    conflicts = git("diff", "--name-only", "--diff-filter=U").splitlines()
    if picked.returncode and not conflicts:  # nothing was merged, so there is nothing to commit
        git("reset", "-q", "--hard")
        git("switch", "-q", "-")
        git("branch", "-q", "-D", branch)
        sys.exit(f"git could not apply the changes, and nothing was changed: {picked.stderr.strip()}")
    if not (ROOT / "pyproject.toml").read_text(encoding="utf-8").count("<<<<<<<") and shutil.which("uv") and git("ls-files", "uv.lock"):
        if subprocess.run(["uv", "lock", "-q"], cwd=ROOT).returncode == 0:
            git("add", "uv.lock")
    if conflicts:
        print(f"\nOn the branch {branch}, both sides changed the same place in:\n  " + "\n  ".join(conflicts))
        print("Resolve them, then: git add -A && git commit. To give up: git reset --hard && git switch -")
        sys.exit(2)
    git("commit", "-q", "--allow-empty", "-m", f"Upgrade the template to {end[:10]}" + "".join(f", {x}" for x in args.set))
    print(f"\nCommitted on the branch {branch}. Look at it with `git show`, run `make check test`, then merge it.")


if __name__ == "__main__":
    main()
