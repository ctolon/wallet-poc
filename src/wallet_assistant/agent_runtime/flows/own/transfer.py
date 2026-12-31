"""Sends money: the model reads the request, code checks contact, balance and limits, the user approves, and it is sent once.

Written with LangGraph, so the state after every step is kept: when nobody knows whether a transfer went through, an operator
sees where it stopped and lets it go on. See docs/how-to/resume-a-held-flow.md.
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict

from langgraph.graph import START, StateGraph
from pydantic import BaseModel, Field

from wallet_assistant.agent_runtime.flows.base import Flows, Rejected
from wallet_assistant.agent_runtime.flows.langgraph import Flow, steps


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


class State(TypedDict, total=False):
    request: str
    answer: str
    to: str | None
    amount: str | None
    currency: str | None
    note: str


async def read(state: State) -> dict[str, Any]:
    order: Order = await steps().ask(
        f"What does this request for a transfer say?\n\n{state.get('request')}",
        Order,
        "You read requests for transfers. Take over only what is there and never guess a name or an amount.",
    )
    missing = [what for what, said in (("to whom", order.to), ("how much", order.amount)) if not said]
    if missing:
        return {
            "answer": f"Nothing was sent. The request does not say {' and '.join(missing)}. Ask the user."
        }
    return order.model_dump()


async def check(state: State) -> dict[str, Any]:
    found = await steps().call(
        "check_transfer", to=state.get("to"), amount=state.get("amount"), currency=state.get("currency")
    )
    if found["possible"]:
        return {k: found[k] for k in ("to", "amount", "currency")}
    more = "".join(
        f" {name}: {value if isinstance(value, str) else ', '.join(value)}."
        for name, value in (
            ("Possible at most", found.get("at_most")),
            ("Contacts", found.get("contacts")),
        )
        if value
    )
    return {"answer": f"Nothing was sent. {found['reason']}{more}"}


async def send(state: State) -> dict[str, Any]:
    try:
        # The reference is not chosen here: `mcp_servers.wallet.actions` puts the idempotency key there.
        sent = await steps().call(
            "send_money",
            to=state.get("to"),
            amount=state.get("amount"),
            currency=state.get("currency"),
            note=state.get("note", "")[:140],
        )
    except Rejected:
        return {"answer": "Nothing was sent. The user did not approve it."}
    # An operator who settled the transfer may have recorded less than the wallet says.
    left = (
        f" Left in the account: {sent['available']} {sent['currency']}."
        if {"available", "currency"} <= sent.keys()
        else ""
    )
    reference = f" Reference: {sent['reference']}" if "reference" in sent else ""
    return {
        "answer": f"Sent {state.get('amount')} {state.get('currency')} to {state.get('to')}.{left}{reference}"
    }


def after_read(state: State) -> Literal["check", "__end__"]:
    return "__end__" if state.get("answer") else "check"


def after_check(state: State) -> Literal["send", "__end__"]:
    return "__end__" if state.get("answer") else "send"


def register(flows: Flows) -> None:
    graph = StateGraph(State)
    graph.add_node("read", read)
    graph.add_node("check", check)
    graph.add_node("send", send)
    graph.add_edge(START, "read")
    graph.add_conditional_edges("read", after_read)
    graph.add_conditional_edges("check", after_check)
    graph.set_finish_point("send")
    flows.add(
        Flow(
            "transfer_money",
            "Send money from the user's wallet to one of their contacts. `request` says to whom, how much, and what for. "
            "It checks the balance and the limits, and shows the user what they approve, so do not ask for a confirmation in the chat.",
            graph,
            uses=("check_transfer", "send_money"),
            editable=("note",),
        )
    )
