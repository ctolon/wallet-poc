"""Sends money: the model reads the request, code checks contact, balance and limits, the user approves, and it is sent once."""

from __future__ import annotations

from dataclasses import dataclass, field

from pydantic import BaseModel, Field
from pydantic_graph import BaseNode, End, GraphRunContext

from wallet_assistant.agent_runtime.flows import Flow, Flows, Rejected, Steps
from wallet_assistant.domain.models import new_id


class Order(BaseModel):
    to: str | None = Field(
        description="Name of the person who gets the money; null when the request does not say"
    )
    amount: str | None = Field(
        description="Only digits and a point, such as 1250.50; null when the request does not say"
    )
    currency: str | None = Field(
        default=None, description="Three letters; null when the request does not say"
    )
    note: str = Field(default="", description="What it is for, in the user's words; empty when not said")


@dataclass
class State:
    order: Order = field(default_factory=lambda: Order(to=None, amount=None))
    reference: str = ""


Ctx = GraphRunContext[State, Steps]


@dataclass
class Read(BaseNode[State, Steps, str]):
    async def run(self, ctx: Ctx) -> Check | End[str]:
        order: Order = await ctx.deps.ask(
            f"What does this request for a transfer say?\n\n{ctx.deps.request}",
            Order,
            "You read requests for transfers. Take over only what is there and never guess a name or an amount.",
        )
        missing = [what for what, said in (("to whom", order.to), ("how much", order.amount)) if not said]
        if missing:
            return End(f"Nothing was sent. The request does not say {' and '.join(missing)}. Ask the user.")
        ctx.state.order = order
        return Check()


@dataclass
class Check(BaseNode[State, Steps, str]):
    async def run(self, ctx: Ctx) -> Send | End[str]:
        order = ctx.state.order
        found = await ctx.deps.call(
            "check_transfer", to=order.to, amount=order.amount, currency=order.currency
        )
        if not found["possible"]:
            more = "".join(
                f" {name}: {value if isinstance(value, str) else ', '.join(value)}."
                for name, value in (
                    ("Possible at most", found.get("at_most")),
                    ("Contacts", found.get("contacts")),
                )
                if value
            )
            return End(f"Nothing was sent. {found['reason']}{more}")
        order.to, order.amount, order.currency = found["to"], found["amount"], found["currency"]
        ctx.state.reference = (
            f"tr-{new_id()}"  # kept with the state, so a repetition of Send is the same transfer
        )
        return Send()


@dataclass
class Send(BaseNode[State, Steps, str]):
    async def run(self, ctx: Ctx) -> End[str]:
        order = ctx.state.order
        try:
            sent = await ctx.deps.call(
                "send_money",
                to=order.to,
                amount=order.amount,
                currency=order.currency,
                note=order.note[:140],
                reference=ctx.state.reference,
            )
        except Rejected:
            return End("Nothing was sent. The user did not approve it.")
        return End(
            f"Sent {sent['amount']} {sent['currency']} to {sent['to']}. "
            f"Left in the account: {sent['available']} {sent['currency']}. Reference: {sent['reference']}"
        )


def register(flows: Flows) -> None:
    flows.add(
        Flow(
            "transfer_money",
            "Send money from the user's wallet to one of their contacts. `request` says to whom, how much, and what for. "
            "It checks the balance and the limits, and shows the user what they approve, so do not ask for a confirmation in the chat.",
            start=Read,
            steps=[Read, Check, Send],
            state=State,
            uses=("check_transfer", "send_money"),
        )
    )
