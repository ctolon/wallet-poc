"""Which calls wait for the user: hitl.policy, the rules in `hitl`, and what an agent asks for itself."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from contextvars import ContextVar
from fnmatch import fnmatchcase
from posixpath import normpath
from typing import Any

from wallet_assistant.agent_runtime import commands
from wallet_assistant.agent_runtime.forwarding import current_run
from wallet_assistant.agent_runtime.outside import outside
from wallet_assistant.agent_runtime.tools.base import Registry
from wallet_assistant.config.settings import HitlSettings, HitlTool
from wallet_assistant.domain.models import ASK_USER, CLIENT

SHELL = "run_command"  # the tool that runs commands in the sandbox
CHANGES = frozenset(
    {SHELL, "write_file", "edit_file", "create_directory"}
)  # tools of the harness that change something

LASTING = frozenset(
    {"save_memory", "save_episode", "save_procedure", "propose_skill"}
)  # changes nothing outside, but later conversations read it
AUTHORING = frozenset(
    {"author_capability", "author_output_schema"}
)  # write code that this process runs, so nothing can switch the question off


of_client: ContextVar[Collection[str]] = ContextVar(
    "of_client", default=()
)  # tools that the current request described itself


def _kept(tool: str, args: Mapping[str, Any]) -> bool:
    """Whether the call changes a file that later conversations read."""
    path = str(args.get("file_path") or args.get("path") or "")
    return tool in CHANGES and f"{normpath('/' + path.lstrip('/'))}/".startswith("/memories/")


def _find[T](rules: Mapping[str, T], names: list[str]) -> T | None:
    """The rule with exactly this name, else the first one whose pattern fits."""
    for name in names:
        if name in rules:
            return rules[name]
    return next(
        (rule for pattern, rule in rules.items() if any(fnmatchcase(n, pattern) for n in names)), None
    )


class Approvals:
    def __init__(self, on: bool, settings: HitlSettings, tools: Registry) -> None:
        self._on, self._s, self._tools = on, settings, tools

    def _names(self, tool: str) -> list[str]:
        """`send_message`, and `mcp:github/create_issue` or `a2a:billing/ask_billing` for tools from elsewhere."""
        source = (
            self._tools[tool].source if tool in self._tools else CLIENT if tool in of_client.get() else ""
        )
        return [f"{source}/{tool}", tool] if source else [tool]

    def rule(self, tool: str) -> HitlTool | None:
        return _find(self._s.tools, self._names(tool))

    def reach(self, names: Iterable[str]) -> set[str]:
        return self._tools.reach(names)

    def waits(self, tool: str) -> bool:
        """Whether the result comes from outside: from the user, or from the client that runs the tool."""
        return (
            tool == ASK_USER
            or tool in of_client.get()
            or (tool in self._tools and self._tools[tool].source == CLIENT)
        )

    def terms(self, tool: str) -> tuple[list[str], int]:
        """How the user may decide, and for how many seconds."""
        if self.waits(tool):
            return ["answer", "reject"], self._s.question_expires_in_seconds
        rule = self.rule(tool) or HitlTool()
        return [*rule.decisions], rule.expires_in_seconds

    def asks(
        self,
        tool: str,
        args: Mapping[str, Any] | None = None,
        own: Mapping[str, str] | None = None,
        *,
        writes: bool | None = None,
        exposed: bool = False,
    ) -> bool:
        """Whether this call has to wait; without `args`, whether one could.

        `own` is `approvals` of the agent, `exposed` whether the conversation has read text of strangers.
        """
        if self.waits(tool) or tool in AUTHORING:
            return True
        if not self._on:
            return False
        names, rule = self._names(tool), self.rule(tool)
        known = self._tools[tool].writes if tool in self._tools else False
        if rule:
            asks = rule.required
        elif self._s.policy == "all":
            asks = tool in self._tools or tool in CHANGES
        else:
            asks = self._s.policy == "writes" and (known if writes is None else writes)
        wish = _find(own or {}, names)
        if wish == "ask":
            asks = True
        elif wish == "skip" and self._s.agents_may_skip and not (rule and rule.enforced):
            asks = False
        if (
            exposed
            and self._s.untrusted
            and (writes or known or tool == SHELL or tool in LASTING or _kept(tool, args or {}))
        ):
            return True
        return self._command(asks, args) if tool == SHELL else asks

    async def hopeless(self, calls: Iterable[tuple[str, str, dict[str, Any]]]) -> list[str]:
        """Ids of the calls, given as id, tool and arguments, that would be refused because an earlier one with the same target
        is not settled. The user is not asked about them."""
        actions = self._tools.actions
        wanted = [c for c in calls if c[1] in self._tools and self._tools[c[1]].writes]
        if not wanted or actions is None:
            return []

        async def look() -> list[str]:
            run = current_run.get()
            return [id for id, tool, args in wanted if run and await actions.blocked(run, tool, args)]

        return await outside("unresolved", list[str], look)

    def exposes(self, tool: str) -> bool:
        """Whether the result of this tool is text of strangers."""
        return any(fnmatchcase(name, pattern) for name in self._names(tool) for pattern in self._s.untrusted)

    @property
    def watched(self) -> bool:
        return self._on and bool(self._s.untrusted)

    def _command(self, asks: bool, args: Mapping[str, Any] | None) -> bool:
        rules = self._s.commands
        if args is None:
            return asks or bool(rules.ask)
        if not rules.ask and not rules.skip:
            return asks
        try:
            command = str(args.get("command", ""))
            parts = commands.parts(
                command
            )  # `skip` wants it as written: `./ls` and `PATH=/tmp ls` are not `ls`
            if any(commands.matches(p, rules.ask) for p in commands.named(command)):
                return True
        except ValueError:  # it cannot be told what would run
            return asks or bool(rules.ask)
        return asks and not (
            parts and all(commands.matches(p, rules.skip) and not any(">" in w for w in p) for p in parts)
        )

    def refused(self, own: Mapping[str, str]) -> str | None:
        """Why an agent may not have these `approvals`."""
        if any(v == "skip" for v in own.values()) and not self._s.agents_may_skip:
            return "agents may ask for more approvals, not for fewer; hitl.agents_may_skip changes that"
        return None
