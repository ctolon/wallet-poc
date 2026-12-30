"""Talks to the agents over the HTTP API. Standard library only."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any


def call(path: str, body: dict[str, Any] | None = None) -> Any:
    base, key = os.environ.get("AGENTBURST_URL", "http://localhost:8000"), os.environ.get("AGENTBURST_KEY")
    if not base.startswith(("http://", "https://")):
        sys.exit("AGENTBURST_URL must start with http:// or https://")
    if not key:
        sys.exit("AGENTBURST_KEY is not set")
    headers = {"X-API-Key": key, "Content-Type": "application/json"}
    if user := os.environ.get("AGENTBURST_USER"):
        headers["X-User-Id"] = user
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(f"{base.rstrip('/')}/v1/{path}", data, headers)  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=900) as reply:  # noqa: S310
            return json.load(reply)
    except urllib.error.HTTPError as e:
        sys.exit(f"{e.code}: {e.read().decode(errors='replace')}")
    except urllib.error.URLError as e:
        sys.exit(f"{base} cannot be reached: {e.reason}")


def show(run: dict[str, Any]) -> None:
    if run["status"] == "succeeded":
        print(run["output"])
    elif run["status"] == "interrupted":
        for a in run["approvals"]:
            if a["tool"] == "ask_user":
                print(f"The agent asks: {a['args'].get('question')}")
                for option in a["args"].get("options") or []:
                    print(f"  - {option}")
            else:
                print(f"Waits for the user's approval in the application: {a['summary']}")
        print(f"\nrun: {run['id']}")
    else:
        sys.exit(f"{run['status']}: {(run.get('error') or {}).get('message', '')}")
    print(f"\nconversation: {run['thread_id']}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("agents")
    ask = commands.add_parser("ask")
    ask.add_argument("agent")
    ask.add_argument("message")
    ask.add_argument("--conversation")
    answer = commands.add_parser("answer")
    answer.add_argument("run")
    answer.add_argument("text")
    a = parser.parse_args()
    if a.command == "agents":
        for agent in call("agents?limit=100")["data"]:
            print(f"{agent['slug']}: {agent['description'] or agent['name']}")
    elif a.command == "ask":
        show(call(f"agents/{a.agent}/invoke", {"input": a.message, "thread_id": a.conversation}))
    else:
        waiting = call(f"runs/{a.run}")["approvals"]
        if any(x["tool"] != "ask_user" for x in waiting):
            sys.exit("this run waits for an approval, which only the user can give in the application")
        decisions = [{"approval_id": x["id"], "type": "answer", "message": a.text} for x in waiting]
        show(call(f"runs/{a.run}/resume", {"decisions": decisions, "mode": "wait"}))


if __name__ == "__main__":
    main()
