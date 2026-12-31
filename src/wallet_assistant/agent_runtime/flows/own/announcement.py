"""An example: the model writes, code decides what follows, the user approves, and it is sent once. Copy this file, then delete it."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel, Field
from pydantic_graph import BaseNode, End, GraphRunContext

from wallet_assistant.agent_runtime.flows import Flow, Flows, Rejected, Steps


class Message(BaseModel):
    to: str = Field(description="E-mail address of the person")
    text: str = Field(description="What they should read")


@dataclass
class State:
    message: Message | None = None


Ctx = GraphRunContext[State, Steps]


@dataclass
class Write(BaseNode[State, Steps, str]):
    async def run(self, ctx: Ctx) -> Send | Refuse:
        message: Message = await ctx.deps.ask(
            f"Write the message this request asks for: {ctx.deps.request}", Message
        )
        ctx.state.message = message
        return Send() if len(message.text) <= 1000 else Refuse("The message would be too long.")


@dataclass
class Send(BaseNode[State, Steps, str]):
    async def run(self, ctx: Ctx) -> End[str] | Refuse:
        message = ctx.state.message
        if message is None:
            return Refuse("There is no message.")
        try:
            sent = await ctx.deps.call("send_message", to=message.to, text=message.text)
        except Rejected:
            return Refuse("You did not approve it.")
        return End(f"Sent to {message.to}. Reference: {sent['reference']}")


@dataclass
class Refuse(BaseNode[State, Steps, str]):
    why: str

    async def run(self, ctx: Ctx) -> End[str]:
        return End(f"Nothing was sent. {self.why}")


def register(flows: Flows) -> None:
    flows.add(
        Flow(
            "announce", "Write a message to somebody and send it once the user has approved it. `request` says to whom and about what.",
            start=Write, steps=[Write, Send, Refuse], state=State, uses=("send_message",),
        )
    )  # fmt: skip
