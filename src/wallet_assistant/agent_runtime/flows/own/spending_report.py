"""Writes a spending report as a file. Every number is from the wallet or computed here; the model only comments on them."""

from __future__ import annotations

import asyncio
import csv
import io
import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Any

from pydantic import BaseModel, Field
from pydantic_graph import BaseNode, End, GraphRunContext

from wallet_assistant.agent_runtime.flows import Flow, Flows, Steps

MOST = 100  # transactions that the wallet gives at once


class Period(BaseModel):
    days: int = Field(default=30, ge=1, le=180, description="How many days to look back; 30 when not said")


@dataclass
class State:
    days: int = 30
    now: dict[str, Any] = field(default_factory=dict)
    before: dict[str, str] = field(default_factory=dict)
    """Spent in the period before, by category and currency."""
    transactions: list[dict[str, Any]] = field(default_factory=list)
    found: int = 0


Ctx = GraphRunContext[State, Steps]


def _by_category(summary: dict[str, Any]) -> dict[str, Decimal]:
    return {f"{x['category']} {x['currency']}": Decimal(x["amount"]) for x in summary["spent_by_category"]}


def twice(transactions: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Payments of the same amount to the same shop within three days."""
    paid = sorted(
        (
            t
            for t in transactions
            if t["status"] != "declined" and Decimal(t["amount"]) < 0 and t["category"] != "transfer"
        ),
        key=lambda t: (t["counterparty"], t["currency"], t["amount"], t["date"]),
    )
    return [
        (a, b)
        for a, b in pairwise(paid)
        if (a["counterparty"], a["currency"], a["amount"]) == (b["counterparty"], b["currency"], b["amount"])
        and date.fromisoformat(b["date"]) - date.fromisoformat(a["date"]) <= timedelta(days=3)
    ]


def numbers(s: State) -> str:
    """The part of the report without the comment."""
    n, words = s.now, lambda name: name.replace("_", " ").capitalize()
    lines = ["| | Total |", "|---|---:|"]
    lines += [f"| Spent | {amount} {unit} |" for unit, amount in n["spent"].items()]
    lines += [f"| Received | {amount} {unit} |" for unit, amount in n["received"].items()]
    lines += ["", "## By category", "", f"| Category | Spent | The {s.days} days before | Change |", "|---|---:|---:|---:|"]  # fmt: skip
    for x in n["spent_by_category"]:
        spent, before = Decimal(x["amount"]), Decimal(s.before.get(f"{x['category']} {x['currency']}", "0"))
        lines.append(
            f"| {words(x['category'])} | {spent} {x['currency']} | {before} {x['currency']} | {spent - before:+} |"
        )
    strange = [
        f"{a['counterparty']}: {a['amount'].lstrip('-')} {a['currency']} on {a['date']} and again on {b['date']}"
        for a, b in twice(s.transactions)
    ]
    strange += [
        f"{t['counterparty']}: {t['amount'].lstrip('-')} {t['currency']} on {t['date']} was declined"
        for t in s.transactions
        if t["status"] == "declined"
    ]
    if strange:
        lines += ["", "## Worth a look", "", *(f"- {x}" for x in strange)]
    if s.found > len(s.transactions):
        lines += ["", f"The list holds the newest {len(s.transactions)} of {s.found} transactions."]
    return "\n".join(lines)


def as_csv(transactions: list[dict[str, Any]]) -> str:
    out, names = io.StringIO(), ["date", "counterparty", "category", "amount", "currency", "status", "note"]
    rows = csv.DictWriter(out, names, restval="", extrasaction="ignore")
    rows.writeheader()
    for t in transactions:
        # A spreadsheet runs a text that begins with one of these as a formula.
        safe = {k: f"'{t[k]}" if str(t.get(k, "")).startswith(("=", "+", "@", "-")) else t.get(k, "") for k in ("counterparty", "note")}  # fmt: skip
        rows.writerow({**t, **safe})
    return out.getvalue()


@dataclass
class Collect(BaseNode[State, Steps, str]):
    async def run(self, ctx: Ctx) -> Write | End[str]:
        s = ctx.state
        period: Period = await ctx.deps.ask(
            f"Which period does this ask for? A month is 30 days.\n\n{ctx.deps.request}", Period
        )
        s.days = period.days
        s.now, longer, listed = await asyncio.gather(
            ctx.deps.call("get_spending_summary", days=s.days),
            ctx.deps.call("get_spending_summary", days=2 * s.days),
            ctx.deps.call("list_transactions", days=s.days, limit=MOST),
        )
        s.transactions, s.found = listed["transactions"], listed["found"]
        if not s.found:
            return End(f"There were no transactions in the last {s.days} days, so there is no report.")
        now = _by_category(s.now)
        s.before = {k: str(v - now.get(k, Decimal())) for k, v in _by_category(longer).items()}
        return Write()


@dataclass
class Write(BaseNode[State, Steps, str]):
    async def run(self, ctx: Ctx) -> End[str]:
        s, table = ctx.state, numbers(ctx.state)
        comment = await ctx.deps.ask(
            f"These are the numbers of the user's spending report:\n\n{table}\n\nWrite the summary at its top: two or three sentences "
            "about what stands out. Use only these numbers. No advice, no heading.",
            instructions="You write short, plain summaries of spending in English.",
        )
        name = f"spending-{s.now['from']}-to-{s.now['to']}"
        report = f"# Spending from {s.now['from']} to {s.now['to']}\n\n{comment.strip()}\n\n{table}\n"
        kept = [
            await ctx.deps.call("save_result", name=f"{name}.md", content=report),
            await ctx.deps.call("save_result", name=f"{name}.csv", content=as_csv(s.transactions)),
        ]
        return End(json.dumps({"files": kept, "report": report}, ensure_ascii=False))


def register(flows: Flows) -> None:
    flows.add(
        Flow(
            "spending_report",
            "Write a report about the user's spending as files they can download: totals, categories compared with the period before, "
            "double and declined payments. `request` says for which period. Afterwards say in a few sentences what is in it.",
            start=Collect,
            steps=[Collect, Write],
            state=State,
            uses=("get_spending_summary", "list_transactions", "save_result"),
        )
    )
