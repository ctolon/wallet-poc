"""Writes the tables in database.md from the schema: `uv run python docs/database.py`; with --check it only compares.

Types, keys and indexes come from `adapters/persistence/tables.py`, the meaning of each column from ABOUT below.
"""

from __future__ import annotations

import sys
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from wallet_assistant.adapters.persistence.tables import metadata

FILE = Path(__file__).with_name("database.md")
START, END = "<!-- tables: written by docs/database.py -->", "<!-- end of tables -->"

USER = "Whose it is, as the sign-in or the client names the user"
LEASE = {
    "attempt": "How often it was started",
    "lease_owner": "Process that works on it",
    "lease_until": "Until when that process counts as alive. Later than this, another one takes over",
}
EVERYWHERE = {"id": "Time-ordered UUID (version 7), so new rows are at the end of the index", "created_at": "When the row was written"}

# Section: table: (what it is, column: meaning). `id` and `created_at` may be left out where EVERYWHERE says enough.
ABOUT: dict[str, dict[str, tuple[str, dict[str, str]]]] = {
    "Agents": {
        "agents": (
            "One row for each agent. What it does is in its versions.",
            {
                "slug": "Short name in addresses and as `model`. Unique among agents that are not deleted",
                "name": "Name for people",
                "description": "What it is for, also shown to the model of an agent that has it as a helper",
                "version": "The version new conversations use, a number from `agent_versions`",
                "allowed_groups": "Groups that may use it. Empty: everybody",
                "updated_at": "Last change",
                "deleted_at": "Set instead of deleting the row, because conversations still name it",
            },
        ),
        "agent_versions": (
            "Every definition an agent ever had. Rows are never changed; a rollback writes a new one.",
            {
                "agent_id": "The agent",
                "version": "1, 2, 3 and so on for each agent",
                "config": "The definition: prompt, model, tools and the other fields of [agents.md](agents.md)",
                "created_by": "Who saved it",
            },
        ),
    },
    "Conversations": {
        "threads": (
            "A conversation.",
            {
                "user_id": USER,
                "agent_id": "The agent it was started with",
                "title": "Title for lists",
                "metadata": "What the client wants to keep with it",
                "ephemeral": "One-off: deleted after the answer",
                "exposed": "It has read text of strangers, so `hitl.untrusted` applies",
                "branched_from": "The conversation it is a copy of, a row of `threads`",
                "updated_at": "Last message; `retention.conversation_days` counts from here",
            },
        ),
        "runs": (
            "One answer: from the message of the user to the end of the agent's work. At most one run of a conversation is active, which a partial unique index enforces.",
            {
                "thread_id": "The conversation",
                "agent_id": "The agent that answers",
                "agent_version": "Its version when the run started; with `agent_id` a row of `agent_versions`",
                "user_id": USER + ". The same as in the conversation, kept here for lists and quotas",
                "status": "`queued`, `running`, `interrupted` (waits for the user), `succeeded`, `failed`, `cancelled` or `expired`",
                "input": "The messages of the user, as JSON",
                "output": "The answer",
                "client_headers": "Headers that tools may pass on. Emptied when the run ends",
                "system_prompt": "Replaces the agent's own prompt for this answer",
                "request": "What the request asked for besides: a schema for the answer, tools of the client, and what the response repeats",
                "groups": "Groups of the user when the run started",
                "error": "`code` and `message` of a failed run",
                "usage": "Tokens and requests, by name",
                "sources": "Passages the answer is based on. Encrypted with `knowledge.encrypt_passages`",
                "metadata": "What the client wants to keep with it",
                "ephemeral": "Belongs to a one-off conversation",
                "cancel_requested": "Somebody asked to stop it; the process that runs it looks at this",
                **LEASE,
                "started_at": "First start",
                "finished_at": "End, whatever the status",
                "token_limit": "Tokens set aside for it, with `quota.tokens_per_run`",
            },
        ),
        "approvals": (
            "A call that waits or waited for the user: an approval, a question of the agent, or a tool that the client runs.",
            {
                "run_id": "The run that waits",
                "thread_id": "Its conversation, a row of `threads`",
                "user_id": USER,
                "interrupt_id": "The stop this call belongs to. Several calls can wait at one stop",
                "position": "Place among the calls of that stop",
                "tool": "Name of the tool",
                "args": "Its arguments, as JSON",
                "args_hash": "Fingerprint of tool and arguments: only exactly this call may run",
                "summary": "One line for the user, made from the arguments and not by the model",
                "allowed_decisions": "Such as `approve`, `reject` or `answer`",
                "expires_at": "Until when it can be decided",
                "status": "`pending`, `approved`, `rejected`, `consumed` (the call has run), `expired` or `cancelled`",
                "message": "What the user wrote: a reason, an answer or the result of a tool of the client",
                "decided_by": "Who decided",
                "decided_at": "When",
            },
        ),
        "tool_executions": (
            "The ledger of actions: one row for each call that changes something, written before it leaves. It has no foreign keys, so it outlives the conversation.",
            {
                "id": "Idempotency key that the other system gets, made from the run and the call",
                "run_id": "The run, which may be deleted by now",
                "user_id": USER,
                "tool": "Name of the tool",
                "args_hash": "Fingerprint of tool and arguments",
                "operation": "What the call does. Tools that do the same in different ways share it",
                "target_hash": "Fingerprint of whom or what it is aimed at. While a call is `pending` or `unknown`, no other one of this user with the same operation and target is sent. Empty: no other call of the operation at all",
                "flow_id": "The graph flow whose step made the call, a row of `flows`",
                "status": "`pending`, `succeeded`, `failed`, `unknown` when the other system did not confirm, or `waiting` when an MCP server asked the user something before it did anything",
                "result": "What the other system said",
                "finished_at": "When the outcome was known",
            },
        ),
        "flows": (
            "A graph flow from its start to its end, which may be in another run than the one it began in. See [graph-flows.md](graph-flows.md).",
            {
                "id": "Fingerprint of the run and the call that started it, or of the conversation and the flow with `keeps=\"conversation\"`",
                "user_id": USER,
                "thread_id": "The conversation",
                "run_id": "The newest run that worked on it",
                "call": "The tool call in that run",
                "name": "Name of the flow",
                "engine": "`pydantic_graph` or `langgraph`",
                "data": "The request, what the user decided, what the model answered, and what it waits for, as JSON. With pydantic-graph also the step and the state",
                "status": "`running`, `waiting` for the user, `held` for an operator, `completed`, `failed` or `cancelled`",
                "reason": "Why it is held: `outcome_unknown`, `arguments_changed`, `action_unresolved` or `run_failed`",
                "edits": "How often an operator has changed its state",
                "updated_at": "Last change",
                "finished_at": "When it ended; `retention.flow_state_days` counts from here",
            },
        ),
        "flow_proposals": (
            "What an operator wants to do with a held flow, where the settings ask for a second person.",
            {
                "flow_id": "The flow",
                "kind": "`edit` or `resume`",
                "data": "The new values and the reason, as JSON",
                "version": "Fingerprint of the flow at that moment. After any change to the flow the proposal is void",
                "proposed_by": "Who proposed it, and so may not approve it",
                "status": "`pending`, `approved` or `rejected`",
                "decided_by": "Who decided",
                "decided_at": "When",
            },
        ),
        "feedback": (
            "What a user thought of an answer. One row for each run and user.",
            {"run_id": "The answer", "user_id": "Who rated it", "score": "1 for good, 0, or -1 for bad", "comment": "Free text"},
        ),
        "images": (
            "Pictures in messages.",
            {
                "user_id": "Who sent it",
                "thread_id": "The conversation; empty until a message names the picture, and then deleted with it",
                "content_type": "Such as `image/png`",
                "size": "Bytes of the picture",
                "data": "The picture, in Base64",
            },
        ),
        "conversation_messages": (
            "What one conversation of a user wrote to another, with `features.conversation_messages`.",
            {
                "user_id": "Whose conversations they are",
                "from_thread": "The conversation that wrote, a row of `threads`",
                "to_thread": "The conversation that gets it",
                "text": "The message",
                "hops": "How many messages led to this one, itself included",
                "delivered_at": "When it was handed over; empty while it waits",
                "run_id": "The run that got it, a row of `runs`",
                "groups": "Groups of the user when it was written",
            },
        ),
        "schedules": (
            "Runs that start by the clock.",
            {
                "user_id": USER,
                "agent_id": "The agent that is asked",
                "cron": "When, as a cron expression",
                "timezone": "The zone of that expression, such as `Europe/Berlin`",
                "input": "The message",
                "next_run_at": "When it is due next",
                "enabled": "Whether it runs",
                "last_run_id": "Its newest run, a row of `runs`",
                "last_error": "Why the last start failed",
                "groups": "Groups of the user when it was made or confirmed",
                "confirmed_at": "When the user made it or switched it on again; `agents.schedule_days` counts from here",
            },
        ),
    },
    "State of agents": {
        "checkpoints": (
            "The conversation after every step of the agent, to go on after a crash or an approval. The newest run keeps all its steps until the next one ends; of older runs only the last step is kept. Can be moved out with `persistence.checkpoints`.",
            {
                "seq": "Order of the steps, given by the database",
                "thread_id": "The conversation, a row of `threads`. No foreign key, because this table can be in another place",
                "run_id": "The run, a row of `runs`",
                "scope": "Empty for the agent itself; for a subagent the call that started it",
                "content": "All messages so far and the calls that wait, as JSON",
            },
        ),
        "subagent_states": (
            "Subagents that wait for an approval. Deleted when the run ends.",
            {"id": "The call that started the subagent", "thread_id": "The conversation, a row of `threads`", "content": "Its messages and waiting calls"},
        ),
        "agent_files": (
            "Files that agents write, and their plans. Can be moved out with `persistence.agent_files`.",
            {
                "owner": "`thread/<id>` for the files of a conversation, `plan/<id>` for its plan, `user/<hash of the user>` for `/memories/` and other lasting files",
                "path": "The path the agent sees. Not encrypted",
                "size": "Bytes",
                "content": "The file, in Base64",
                "created_at": "Last change",
            },
        ),
    },
    "Memory": {
        "memories": (
            "Notes about a user, from `save_memory`, `save_episode` and `save_procedure`.",
            {"user_id": USER, "text": "The note", "kind": "`fact`, `episode` or `procedure`"},
        ),
        "memory_off": ("Users who switched their memory off. A row means off.", {"id": "The user"}),
        "run_vectors": (
            "The meaning of a question and its answer, for the search in earlier conversations with `features.semantic_recall`. The database only stores it; the comparison happens in the application.",
            {
                "run_id": "The answer",
                "user_id": USER,
                "model": "Embedding model that made it. Vectors of another model are not compared",
                "vector": "The numbers, as 32-bit floats in Base64",
            },
        ),
    },
    "Knowledge": {
        "knowledge_bases": (
            "A collection of documents.",
            {
                "name": "Name for people, and for `knowledge.sources`",
                "description": "What is in it",
                "allowed_groups": "Groups that may read it. Empty: everybody who may use an agent that has it",
                "chunks": "How its documents are cut, where that differs from `knowledge.chunks`",
                "search": "How it is searched, where that differs from `knowledge`",
            },
        ),
        "files": (
            "An uploaded file. The content is in the file storage under `files/<id>`.",
            {
                "owner": "Who uploaded it",
                "filename": "Its name",
                "content_type": "Such as `application/pdf`",
                "size": "Bytes",
                "sha256": "Fingerprint of the content",
            },
        ),
        "artifacts": (
            "A file that an agent made as a result. The content is in the file storage.",
            {
                "user_id": USER,
                "thread_id": "The conversation it was made in",
                "path": "Its path under `/artifacts`",
                "content_type": "Such as `text/csv`",
                "size": "Bytes",
                "updated_at": "Last change",
            },
        ),
        "documents": (
            "A file in a knowledge base, and how far its indexing is. Its passages are in `passages` and in the vector store.",
            {
                "knowledge_base_id": "The knowledge base",
                "file_id": "The file",
                "filename": "Name shown as the source of an answer",
                "status": "`queued`, `running`, `ready` or `failed`",
                "error": "Why it failed",
                "chunks": "How many passages it has",
                "source": "The document source that brought it, a name in `knowledge.sources`. Empty for uploads",
                "path": "Where it is in that source",
                "version": "Its version there, to see whether it has changed",
                "metadata": "What a search can filter by",
                "allowed_groups": "Groups that may find it. Empty: everybody who may read the knowledge base",
                **LEASE,
            },
        ),
        "passages": (
            "The text of documents in pieces, for the search by words. Empty for knowledge bases that are only searched by meaning.",
            {
                "id": "Number",
                "knowledge_base_id": "The knowledge base, a row of `knowledge_bases`",
                "document_id": "The document",
                "position": "Place in the document",
                "source": "File name, page and headings, for people",
                "text": "The passage",
                "words": "Its words, prepared for the search in the language of `knowledge.language`",
            },
        ),
        "source_states": (
            "What was last seen in a document source.",
            {
                "id": "Name in `knowledge.sources`",
                "status": "`new`, `queued`, `running`, `ready` or `failed`",
                "error": "Why the last sync failed",
                "counts": "Added, changed and removed documents of the last sync",
                "problems": "Files that were left out, and why",
                "last_sync_at": "End of the last sync",
                "knowledge_base_id": "The knowledge base it fills, a row of `knowledge_bases`",
                "lease_owner": LEASE["lease_owner"],
                "lease_until": LEASE["lease_until"],
            },
        ),
    },
    "Access": {
        "api_keys": (
            "Keys for programs. The key itself is shown once and not stored.",
            {
                "name": "What it is for",
                "prefix": "The first part, which finds the row",
                "key_hash": "HMAC of the key with `auth.api_key_pepper`",
                "scopes": "What it may do, such as `chat`, `act_as` or `admin`",
                "groups": "Groups its callers count as members of",
                "expires_at": "End; empty is never",
                "revoked_at": "When somebody withdrew it",
            },
        ),
        "credentials": (
            "What users connected to MCP servers: tokens, keys, and sign-ins that are under way.",
            {
                "id": "Names the user and the server, as hashes, and the kind of secret",
                "user_id": "Whose it is; empty for what belongs to the application",
                "value": "The secret, as JSON",
                "expires_at": "When it is deleted",
            },
        ),
        "encryption_keys": (
            "Keys that encrypt the columns marked below, with `security.keys.store: database`. They are locked themselves.",
            {
                "id": "Name of the key, which every encrypted value begins with",
                "number": "1, 2, 3 and so on",
                "wrapped": "The locked key",
                "wrapped_by": "What locked it: `config`, or the address of a key in a KMS",
                "active_from": "From then on it encrypts, until a later one does",
            },
        ),
        "spent_tokens": (
            "What deleted conversations had used, so that deleting does not refill `quota.tokens_per_day`. Kept for a day.",
            {"user_id": USER, "tokens": "How many", "created_at": "When they were used"},
        ),
    },
    "Audit trail": {
        "audit_logs": (
            "Who changed what. The database refuses to change or delete a row. See [operations.md](operations.md#audit-trail).",
            {
                "seq": "Number in its chain, without gaps",
                "chain": "Which chain, see `audit.chains`",
                "actor": "Who: the subject of the sign-in, or a pseudonym of a user",
                "action": "What, such as `agent.updated`",
                "resource": "On which thing, such as `agent:<id>`",
                "detail": "More about it, without personal data",
                "prev_hash": "`hash` of the row before in the same chain",
                "hash": "SHA-256 of this row and `prev_hash`",
            },
        ),
        "audit_copied": (
            "How much of a chain has a copy in `audit.copy_to`.",
            {"id": "Number of the chain", "seq": "Last entry that was copied", "created_at": "First copy"},
        ),
    },
    "Jobs and delivery": {
        "outbox": (
            "Jobs that were decided in a transaction and still have to reach the queue. Usually empty.",
            {"kind": "What to do, such as `run.execute`", "ref_id": "On which row: a run, a delivery, a document or a source"},
        ),
        "queue_jobs": (
            "The queue, with `queue.backend: postgres`.",
            {
                "topic": "Which queue: one for each role of the worker",
                "kind": "As in `outbox`",
                "ref_id": "As in `outbox`",
                "deliveries": "How often a worker got it",
                "visible_at": "From when on a worker may take it; moved ahead while one works on it",
                "dead": "Put aside after `queue.max_deliveries`",
            },
        ),
        "run_events": (
            "Live events, with `eventbus.backend: postgres`. Deleted after `eventbus.ttl_seconds`.",
            {"id": "Number, in the order of the events", "channel": "The run, or another channel", "type": "Kind of event", "data": "Its content"},
        ),
        "webhooks": (
            "Addresses that are told about events.",
            {"url": "The address", "events": "Which events, such as `run.succeeded`", "secret": "Signs the deliveries"},
        ),
        "webhook_deliveries": (
            "One message to one address.",
            {
                "webhook_id": "The address",
                "event": "The event",
                "payload": "Ids and a status, never text of the conversation",
                "status": "`queued`, `running`, `delivered` or `failed`",
                "response_status": "HTTP status of the last attempt",
                **LEASE,
            },
        ),
        "idempotency_keys": (
            "Answers to requests with `Idempotency-Key`, so that a repeated one is not done twice. Kept for a day.",
            {
                "id": "Hash of the caller, the path and the key",
                "request_hash": "Fingerprint of the request; the same key with another request is refused",
                "status_code": "Status of the answer; empty while the first request is under way",
                "body": "The answer",
                "run_id": "The run it started, a row of `runs`",
                "user_id": USER,
            },
        ),
    },
    "Settings and skills": {
        "run_contents": (
            "Large pieces of conversations that Temporal only has a reference to. Used with `queue.temporal_mode: workflow`, see temporal.md.",
            {
                "run_id": "The run whose workflow uses it.",
                "data": "Encrypted. Empty when `queue.contents` is `storage`: then the piece is in the file storage under `runs/<id>`.",
            },
        ),
        "skill_proposals": (
            "Skills that agents proposed with `propose_skill`.",
            {
                "user_id": "The user in whose conversation it was written",
                "agent_id": "The agent that wrote it",
                "name": "Name of the skill",
                "text": "The whole SKILL.md",
                "status": "`pending`, `approved` or `rejected`",
                "decided_by": "The administrator",
                "decided_at": "When they decided",
            },
        ),
        "live_config": (
            "Every version of what was changed while the application ran.",
            {
                "name": "`settings`, or `skill:<name>`",
                "version": "1, 2, 3 and so on for each name",
                "value": "The changes, as JSON",
                "author": "Who made them",
            },
        ),
        "skills": (
            "Skills of a source of type `postgres`.",
            {"id": "Name of the skill", "sha256": "Fingerprint of the archive", "archive": "The folder of the skill, as a zip file", "created_at": "When it was put there"},
        ),
    },
}


def tables() -> dict[str, tuple[str, dict[str, str]]]:
    return {name: about for section in ABOUT.values() for name, about in section.items()}


def missing() -> list[str]:
    """Columns that nobody described, and descriptions of columns that are gone."""
    real = {f"{t.name}.{c.name}" for t in metadata.tables.values() for c in t.columns}
    said = {f"{t}.{c}" for t, (_, columns) in tables().items() for c in columns}
    usual = {f"{t}.{c}" for t in tables() for c in EVERYWHERE}
    return sorted((real - said - usual) | (said - real))


def _type(column: sa.Column[object]) -> str:
    return column.type.compile(dialect=postgresql.dialect()).lower()


def _references(column: sa.Column[object]) -> str:
    for key in column.foreign_keys:
        return f" → `{key.target_fullname}`" + (", deleted with it" if key.ondelete == "CASCADE" else "")
    return ""


def _index(i: sa.Index) -> str:
    only = i.dialect_options["postgresql"]["where"]
    names = ", ".join(f"`{c.name}`" for c in i.columns)
    return f"{names}{f' where `{only}`' if only is not None else ''}"


def _table(name: str, about: str, columns: dict[str, str]) -> str:
    table = metadata.tables[name]
    out = [f"#### {name}", "", about, "", "| Column | Type | Empty | Meaning |", "|---|---|---|---|"]
    for c in table.columns:
        locked = " **Encrypted.**" if c.info.get("encrypted") else ""
        meaning = columns.get(c.name) or EVERYWHERE[c.name]
        out.append(f"| `{c.name}` | {_type(c)} | {'yes' if c.nullable else 'no'} | {meaning}{_references(c)}.{locked} |")
    unique = [", ".join(f"`{c.name}`" for c in u.columns) for u in table.constraints if isinstance(u, sa.UniqueConstraint)]
    unique += [_index(i) for i in table.indexes if i.unique]
    indexes = [_index(i) for i in table.indexes if not i.unique]
    for title, found in (("Unique", unique), ("Indexes", indexes)):
        if found:
            out += ["", f"{title}: " + "; ".join(sorted(found)) + "."]
    return "\n".join(out)


def _picture(names: list[str]) -> str:
    """The foreign keys that start in these tables."""
    lines = [
        " ".join(["  " + key.column.table.name, ("|o" if c.nullable else "||") + "--o{", name, ":", c.name])
        for name in names for c in metadata.tables[name].columns for key in c.foreign_keys
    ]  # fmt: skip
    return "\n".join(["```mermaid", "erDiagram", *lines, "```", ""]) if lines else ""


def written(text: str) -> str:
    out = []
    for section, inside in ABOUT.items():
        out += [f"### {section}", *filter(None, [_picture(list(inside))]), *(_table(n, a, c) for n, (a, c) in inside.items())]
    before, _, rest = text.partition(START)
    return f"{before}{START}\n\n" + "\n\n".join(x.strip("\n") for x in out) + f"\n\n{END}{rest.partition(END)[2]}"


if __name__ == "__main__":
    if gone := missing():
        sys.exit(f"docs/database.py: describe these columns in ABOUT, or remove what is gone: {', '.join(gone)}")
    old = FILE.read_text(encoding="utf-8")
    new = written(old)
    if "--check" in sys.argv and new != old:
        sys.exit("docs/database.md is not up to date: uv run python docs/database.py")
    if new != old:
        FILE.write_text(new, encoding="utf-8")
