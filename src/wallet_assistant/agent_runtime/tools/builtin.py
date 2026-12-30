"""Tools of the platform itself."""

from __future__ import annotations

from collections.abc import Collection
from datetime import date
from typing import Any

from wallet_assistant.adapters.web import Web
from wallet_assistant.agent_runtime.notes import refusal
from wallet_assistant.agent_runtime.tools.base import Context, Registry, to_json
from wallet_assistant.application.knowledge import KnowledgeService
from wallet_assistant.application.messages import ConversationMessages
from wallet_assistant.application.ports import UowFactory
from wallet_assistant.application.recall import RecallService
from wallet_assistant.domain.models import Memory


def register_knowledge(tools: Registry, knowledge: KnowledgeService) -> None:
    @tools.add()
    async def search_knowledge(
        ctx: Context, query: str, knowledge_base: str | None = None, filter: dict[str, Any] | None = None
    ) -> str:
        """Search the organisation's documents. Name the source in the answer.

        Every knowledge base is searched unless `knowledge_base` names one; a result says which it is from.
        `filter` works with the fields named beside the knowledge bases, such as {"year": {"gte": 2025}, "kind": ["price", "offer"]}.
        A field takes a value, a list of which one is enough, or gt, gte, lt, lte, not and prefix.
        """
        run = ctx.deps.run
        names = await knowledge.named(list(run.knowledge_base_ids), run.groups)
        chosen = [id for id, name in names.items() if knowledge_base is None or knowledge_base in (id, name)]
        if knowledge_base is not None and not chosen:
            return to_json(
                {"message": "there is no such knowledge base", "available": sorted(names.values())}
            )
        how = dict(run.knowledge)
        always, fields = how.pop("filter", None) or {}, how.pop("filter_fields", None) or []
        if unknown := sorted(set(filter or {}) - set(fields)):
            return to_json({"message": f"it cannot be filtered by {', '.join(unknown)}", "possible": fields})
        hits = await knowledge.search(
            chosen, query, choice=how, filters=[always, filter or {}], groups=run.groups
        )
        return to_json(
            [
                {
                    "source": h.source,
                    "knowledge_base": names[h.knowledge_base_id],
                    "document_id": h.document_id,
                    "text": h.text,
                    **({"metadata": h.metadata} if h.metadata else {}),
                }
                for h in hits
            ]
            or {"message": "nothing was found"}
        )


def register_memory(
    tools: Registry, uow_factory: UowFactory, most: int, recall: RecallService, refused: Collection[str]
) -> None:
    @tools.add()
    async def save_memory(ctx: Context, text: str, replaces: str = "") -> str:
        """Remember a lasting preference the user asked you to keep, as one sentence. Never store passwords, codes, numbers of
        cards or accounts, or amounts of money.

        When it changes a note you were given, name that note word for word in `replaces`, so that the two do not contradict.
        """
        user_id, text = ctx.deps.run.user_id, text.strip()[:500]
        if why := refusal(text, refused):
            return why
        async with uow_factory() as uow:
            saved = await uow.memories.find(limit=most, user_id=user_id)
            old = [x.id for x in saved if replaces.strip() and x.text.strip() == replaces.strip()]
            if replaces.strip() and not old:
                return "Not saved: there is no such note to replace. Copy it word for word, or leave `replaces` empty."
            if len(saved) - len(old) >= most:
                return "The memory is full; the user can delete entries."
            if old:
                await uow.memories.delete(id=old)
            if all(x.text != text for x in saved if x.id not in old):
                await uow.memories.add(Memory(user_id, text))
            await uow.commit()
        return "Saved."

    @tools.add()
    async def forget_memory(ctx: Context, text: str) -> str:
        """Remove a note you were given, when the user asks you to forget it. `text` is the note, word for word."""
        async with uow_factory() as uow:
            saved = await uow.memories.find(limit=most, user_id=ctx.deps.run.user_id)
            gone = [x.id for x in saved if x.text.strip() == text.strip()]
            if not gone:
                return "There is no such note."
            await uow.memories.delete(id=gone)
            await uow.commit()
        return "Forgotten."

    @tools.add()
    async def search_conversations(
        ctx: Context, query: str = "", after: date | None = None, before: date | None = None
    ) -> str:
        """Search the user's earlier conversations with you, when they refer to one or an earlier answer would help.

        `query` is what it was about. Leave it empty for the newest exchanges, newest first, such as when the user asks what
        they asked last. `after` and `before` are days (YYYY-MM-DD), both included: for "yesterday" give the same day twice.
        This conversation is not among them: you see it already.
        """
        run = ctx.deps.run
        found = await recall.search(run.user_id, query, run.thread_id, after=after, before=before)
        return to_json(found or {"message": "nothing was found"})

    @tools.add()
    async def read_conversation(ctx: Context, conversation_id: str) -> str:
        """Read an earlier conversation that search_conversations found."""
        return to_json(
            await recall.read(ctx.deps.run.user_id, conversation_id) or {"message": "nothing was found"}
        )


def register_messages(tools: Registry, messages: ConversationMessages) -> None:
    @tools.add()
    async def list_conversations(ctx: Context) -> str:
        """List the user's other conversations that you can write to, with their status."""
        return to_json(await messages.others(ctx.deps.run) or {"message": "there are no others"})

    @tools.add()
    async def send_to_conversation(ctx: Context, conversation_id: str, text: str) -> str:
        """Write to the agent of another conversation of the same user, to pass on a result or ask for one. It does not
        see this conversation, so say everything it needs. An answer arrives here as a new message, not as a result."""
        return await messages.send(ctx.deps.run, ctx.tool_call_id or "", conversation_id, text)


def register_questions(tools: Registry) -> None:
    @tools.add()
    async def ask_user(ctx: Context, question: str, options: list[str] | None = None) -> str:
        """Ask the user something you need to know to go on, one question at a time.

        Offer `options` when there are a few likely answers. The user may always answer in their own words.
        """
        return str(ctx.tool_call_metadata["answer"])  # the run paused before; runtime.py passes the answer on


def register_web(tools: Registry, web: Web) -> None:
    @tools.add()
    async def web_search(query: str) -> str:
        """Search the web. Returns titles, addresses and short extracts; open the best ones with fetch_page."""
        return to_json(await web.search(query, 8) or {"message": "nothing was found"})

    @tools.add()
    async def fetch_page(url: str) -> str:
        """Read the text of a public web page. Name the address as the source when you use it."""
        return to_json(await web.read(url))
