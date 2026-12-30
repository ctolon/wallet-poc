"""Wallet data for the demo, read from data/users.json.

Who is asking comes only from the header `X-Wallet-User` (name.surname), which the assistant passes on. No tool takes a user
as an argument, so a model cannot ask for somebody else's wallet.
"""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_headers
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse

HEADER = "x-wallet-user"
USERS: dict[str, dict[str, Any]] = json.loads((Path(__file__).parent / "data/users.json").read_text(encoding="utf-8"))
Category = Literal["groceries", "eating_out", "transport", "shopping", "bills", "entertainment", "health", "travel", "transfer", "income", "top_up"]
Days = Annotated[int, Field(ge=1, le=365, description="How many days to look back, today included")]
READS = ToolAnnotations(readOnlyHint=True, openWorldHint=False)

mcp: FastMCP = FastMCP("wallet-mcp", instructions="The wallet of the signed-in user. All data is made up.")


def current_user() -> dict[str, Any]:
    name = get_http_headers().get(HEADER, "").strip().lower()
    if not re.fullmatch(r"[a-z]+\.[a-z]+", name):
        raise ToolError(f"The header {HEADER} must name the user as name.surname.")
    if name not in USERS:
        raise ToolError("There is no wallet for this user.")
    return USERS[name]


def today() -> date:
    return datetime.now(UTC).date()


def history(user: dict[str, Any], days: int) -> list[dict[str, Any]]:
    """The file says how many days ago something happened, so the demo never looks old."""
    out = []
    for t in user["transactions"]:
        if t["days_ago"] < days:
            rest = {k: v for k, v in t.items() if k != "days_ago"}
            out.append({"date": (today() - timedelta(days=t["days_ago"])).isoformat(), **rest})
    return sorted(out, key=lambda t: t["date"], reverse=True)


@mcp.tool(annotations=READS)
def get_profile() -> dict[str, Any]:
    """The user's name, contact details, plan, verification level, and transfer and withdrawal limits."""
    return current_user()["profile"]


@mcp.tool(annotations=READS)
def get_balances() -> list[dict[str, Any]]:
    """The user's accounts, one for each currency, with the available and the pending amount."""
    return current_user()["accounts"]


@mcp.tool(annotations=READS)
def get_cards() -> list[dict[str, Any]]:
    """The user's cards: type, last four digits, expiry, status and spending limits. Never the full number."""
    return current_user()["cards"]


@mcp.tool(annotations=READS)
def list_transactions(
    days: Days = 30,
    category: Category | None = None,
    search: Annotated[str | None, Field(description="Part of the name of a shop or person")] = None,
    status: Literal["completed", "pending", "declined"] | None = None,
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
) -> dict[str, Any]:
    """The user's transactions, newest first. Money that left the wallet is negative."""
    found = [
        t
        for t in history(current_user(), days)
        if (not category or t["category"] == category)
        and (not status or t["status"] == status)
        and (not search or search.lower() in t["counterparty"].lower())
    ]
    return {"found": len(found), "transactions": found[:limit]}


@mcp.tool(annotations=READS)
def get_spending_summary(days: Days = 30) -> dict[str, Any]:
    """What the user spent, added up by category and currency, and what came in. Use it for totals instead of adding up yourself."""
    spent: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    received: dict[str, Decimal] = defaultdict(Decimal)
    for t in history(current_user(), days):
        amount = Decimal(t["amount"])
        if t["status"] == "declined":
            continue
        if amount < 0:
            spent[t["currency"], t["category"]] -= amount
        else:
            received[t["currency"]] += amount
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for (currency, _), amount in spent.items():
        totals[currency] += amount
    return {
        "from": (today() - timedelta(days=days - 1)).isoformat(),
        "to": today().isoformat(),
        "spent": {c: str(v) for c, v in totals.items()},
        "spent_by_category": [
            {"category": k, "currency": c, "amount": str(v)} for (c, k), v in sorted(spent.items(), key=lambda x: -x[1])
        ],
        "received": {c: str(v) for c, v in received.items()},
    }


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
def freeze_card(
    last_four: Annotated[str, Field(pattern=r"^[0-9]{4}$", description="Last four digits of the card")],
    frozen: Annotated[bool, Field(description="true: block the card at once. false: use it again")] = True,
) -> dict[str, Any]:
    """Freeze one of the user's cards, or unfreeze it. Kept until this server restarts."""
    card = next((c for c in current_user()["cards"] if c["last_four"] == last_four), None)
    if not card:
        raise ToolError("The user has no card with these digits.")
    card["status"] = "frozen" if frozen else "active"
    card.pop("frozen_reason", None)
    return card


@mcp.custom_route("/health", methods=["GET"])
async def health(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


if __name__ == "__main__":
    mcp.run(transport="http", host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8100")), stateless_http=True)
