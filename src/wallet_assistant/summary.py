"""What this installation consists of: for the banner at the start, `/v1/admin/harness` and `--dry-run`."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from importlib.metadata import version
from pathlib import Path
from typing import Any

from wallet_assistant.bootstrap import Container, build
from wallet_assistant.config import Settings

log = logging.getLogger(__name__)
LIBRARIES = ("pydantic-ai-slim", "pydantic-ai-harness")


def configured(s: Settings) -> dict[str, Any]:
    """What the configuration says. No secrets and no addresses."""
    f = s.features.model_dump()
    out: dict[str, Any] = {
        "environment": s.environment,
        "versions": {name: version(name) for name in LIBRARIES},
        "features": {"on": [k for k, v in f.items() if v], "off": [k for k, v in f.items() if not v]},
        "auth": s.auth.methods or "nobody signs in",
        "api": s.api.serve or "everything",
        "worker": s.worker.roles or "everything",
        "backends": {
            n: getattr(s, n).backend for n in ("queue", "eventbus", "vector", "storage") if hasattr(s, n)
        },
        "models": {
            k: f"{m.provider}/{m.model}" + (" (default)" if k == s.llm.default else "")
            for k, m in s.llm.models.items()
        },
    }
    if s.features.guardrails and s.guardrails.models:
        out["guards"] = {
            k: f"{g.type}, {g.action}, {'+'.join(g.places)}" + ("" if g.for_all else ", on request")
            for k, g in s.guardrails.models.items()
        }
    out["backends"] |= {"checkpoints": s.persistence.checkpoints, "agent_files": s.persistence.agent_files}
    out["backends"]["embedding"] = s.embedding.provider
    if s.features.rag:
        k = s.knowledge
        out["knowledge"] = {
            "search": k.search,
            "scans": "docling-serve" if k.parser.url else "not read",
            "sources": [f"{n} ({x.type})" for n, x in k.sources.items()],
        }
    out["backends"]["sandbox"] = s.sandbox.provider
    if passed := {who: patterns for who, patterns in _receivers(s).items() if patterns}:
        out["forward_headers"] = passed
    if s.features.mcp:
        out["mcp_servers"] = {
            k: {
                "tools": v.tools,
                **({"resources": v.resources} if v.resources else {}),
                **({"prompts": v.prompts} if v.prompts else {}),
                **({"may ask the user": True} if v.elicitation else {}),
                "acts for": v.auth.type
                if v.auth
                else "the client"
                if v.forward_headers
                else "the application",
            }
            for k, v in s.mcp_servers.items()
        }
    return out


def _receivers(s: Settings) -> dict[str, list[str]]:
    """Which headers of the client go where."""
    out = {"your own tools": s.agents.forward_headers}
    if s.features.mcp:
        out |= {f"MCP server {name}": server.forward_headers for name, server in s.mcp_servers.items()}
    out |= {f"agent {name}": peer.forward_headers for name, peer in s.a2a.peers.items()}
    return out


async def harness(c: Container) -> dict[str, Any]:
    """The configuration, and what was found when it was put to use."""
    out = configured(c.settings)
    out["tools"] = {
        t["name"]: "asks first" if t["requires_approval"] else "writes" if t["writes"] else "reads"
        for t in c.runtime.tools()
    }
    if c.prompts:
        out["prompts"] = c.prompts.versions
    if c.live.version:
        out["live_config"] = (
            f"version {c.live.version}, changes {', '.join(sorted(c.live.changes)) or 'nothing'}"
        )
    out["skills"] = c.skills.names
    out["agents"] = {}
    agents = await c.agents.list(51)
    if len(agents) > 50:
        out["note"] = "only the 50 newest agents are shown"
    for agent in agents[:50]:
        _, config = await c.agents.get(agent.id)
        try:
            parts = c.runtime.describe(config)
        except Exception as e:  # such as a model or a skill that was removed since; the others still work
            parts = {"problem": f"{type(e).__name__}: {e}"}
        out["agents"][agent.slug] = {"version": agent.version, **parts}
    return out


def _lines(value: Any, depth: int = 1) -> list[str]:
    space, out = "  " * depth, []
    for k, v in value.items():
        if isinstance(v, dict) and (
            (depth == 1 and k == "agents") or any(isinstance(x, (dict, list)) for x in v.values())
        ):
            out += [f"{space}{k}", *_lines(v, depth + 1)]
        else:
            text = (
                ", ".join(f"{a} {b}" for a, b in v.items())
                if isinstance(v, dict)
                else ", ".join(map(str, v))
                if isinstance(v, list)
                else str(v)
            )
            out.append(f"{space}{k:<{max(14 - 2 * depth, 1) + 2}}{text or '-'}")
    return out


def text(facts: dict[str, Any]) -> str:
    banner = (Path(__file__).parent / "banner.txt").read_text(encoding="utf-8").rstrip()
    return "\n".join([banner, "", *_lines(facts), ""])


async def announce(c: Container) -> None:
    """At the start of a process: for people outside production, as one log record in production."""
    if not c.settings.telemetry.banner:
        return
    facts = await harness(c)
    if c.settings.environment == "production":
        log.info("harness", extra={"harness": facts})
    else:
        print(text(facts), flush=True)


async def dry_run(settings: Settings, as_json: bool = False) -> bool:
    """Put everything together, look at every service, tell, and stop. Nothing is served and no job is taken."""
    facts, checks, error = configured(settings), dict[str, str](), None
    try:
        async with build(settings) as c:
            for name, ping in c.health.items():
                try:
                    async with asyncio.timeout(settings.api.health_timeout):
                        await ping()
                    checks[name] = "ok"
                except Exception as e:
                    checks[name] = f"unavailable ({type(e).__name__})"
            facts = await harness(c)
    except Exception as e:
        error = f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"
    facts["checks"] = checks | ({"start": error} if error else {})
    print(json.dumps(facts, indent=2, ensure_ascii=False) if as_json else text(facts))
    return error is None and set(checks.values()) <= {"ok"}


def dry_run_wanted() -> bool:
    return "--dry-run" in sys.argv[1:]
