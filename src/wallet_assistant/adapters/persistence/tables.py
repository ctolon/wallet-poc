"""Table definitions. Columns share names with the entity fields they store."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.dialects import postgresql

from wallet_assistant.adapters.persistence.dialect import Json, Moment, Texts

metadata = sa.MetaData(
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_N_name)s",
        "uq": "uq_%(table_name)s_%(column_0_N_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s",
        "pk": "pk_%(table_name)s",
    }
)
TS = Moment()


def _table(name: str, *columns: Any) -> sa.Table:
    return sa.Table(
        name,
        metadata,
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("created_at", TS, nullable=False),
        *columns,
    )


def _text(name: str, *args: Any, null: bool = False, **kw: Any) -> sa.Column[Any]:
    return sa.Column(name, sa.Text, *args, nullable=null, **kw)


def _secret(name: str, null: bool = False) -> sa.Column[Any]:
    """A column whose content is encrypted by the repository."""
    return sa.Column(name, sa.Text, nullable=null, info={"encrypted": True})


def _only(condition: Any) -> dict[str, Any]:
    """An index over the rows that meet a condition."""
    return {"postgresql_where": condition, "sqlite_where": condition}


def _lease() -> list[sa.Column[Any]]:
    return [
        sa.Column("attempt", sa.Integer, nullable=False),
        _text("lease_owner", null=True),
        sa.Column("lease_until", TS),
    ]


def _groups(name: str = "groups") -> sa.Column[Any]:
    return sa.Column(name, Texts, nullable=False)


agents = _table(
    "agents", _text("slug"), _text("name"), _text("description"), sa.Column("version", sa.Integer, nullable=False), _groups("allowed_groups"),
    sa.Column("updated_at", TS, nullable=False), sa.Column("deleted_at", TS),
)  # fmt: skip
sa.Index("uq_agents_slug_live", agents.c.slug, unique=True, **_only(agents.c.deleted_at.is_(None)))

agent_versions = _table(
    "agent_versions", _text("agent_id", sa.ForeignKey("agents.id")), sa.Column("version", sa.Integer, nullable=False),
    sa.Column("config", Json, nullable=False), _text("created_by"), sa.UniqueConstraint("agent_id", "version"),
)  # fmt: skip

threads = _table(
    "threads", _text("user_id"), _text("agent_id", sa.ForeignKey("agents.id")), _secret("title", null=True),
    sa.Column("metadata", Json, nullable=False), sa.Column("ephemeral", sa.Boolean, nullable=False), sa.Column("exposed", sa.Boolean, nullable=False), _text("branched_from", null=True, index=True),
    sa.Column("updated_at", TS, nullable=False), sa.Index(None, "user_id", "created_at"), sa.Index(None, "updated_at"),
)  # fmt: skip

runs = _table(
    "runs", _text("thread_id", sa.ForeignKey("threads.id", ondelete="CASCADE")), _text("agent_id", sa.ForeignKey("agents.id")),
    sa.Column("agent_version", sa.Integer, nullable=False), _text("user_id"), _text("status"), _secret("input"), _secret("output", null=True), _secret("client_headers", null=True), _secret("system_prompt", null=True), _secret("request", null=True), _groups(),
    sa.Column("error", Json), sa.Column("usage", Json, nullable=False), sa.Column("sources", Json, nullable=False, server_default="[]", info={"sealed": True}), sa.Column("metadata", Json, nullable=False),
    sa.Column("ephemeral", sa.Boolean, nullable=False), sa.Column("cancel_requested", sa.Boolean, nullable=False), *_lease(),
    sa.Column("started_at", TS), sa.Column("finished_at", TS), sa.Column("token_limit", sa.Integer), sa.Index(None, "user_id", "created_at"), sa.Index(None, "status", "lease_until"),
    sa.Index(None, "thread_id", "created_at"),
)  # fmt: skip
sa.Index(
    "uq_runs_one_active_per_thread",
    runs.c.thread_id,
    unique=True,
    **_only(sa.text("status IN ('queued','running','interrupted')")),
)

approvals = _table(
    "approvals", _text("run_id", sa.ForeignKey("runs.id", ondelete="CASCADE"), index=True), _text("thread_id"), _text("user_id"),
    _text("interrupt_id"), sa.Column("position", sa.Integer, nullable=False), _text("tool"), _secret("args"), _text("args_hash"), _secret("summary"),
    sa.Column("allowed_decisions", Texts, nullable=False), sa.Column("expires_at", TS, nullable=False), _text("status"),
    _secret("message", null=True), _text("decided_by", null=True), sa.Column("decided_at", TS),
    sa.Index(None, "user_id", "created_at"), sa.Index(None, "status", "expires_at"), sa.UniqueConstraint("run_id", "interrupt_id", "position"),
)  # fmt: skip

# No foreign key to runs: the ledger outlives erased conversations.
tool_executions = _table(
    "tool_executions", _text("run_id"), _text("user_id"), _text("tool"), _text("args_hash"), _text("status"),
    _secret("result", null=True), sa.Column("finished_at", TS),
    _text("operation", null=True), _text("target_hash", null=True), _text("flow_id", null=True, index=True),
    sa.Index(None, "user_id", "created_at"), sa.Index(None, "run_id"),
    sa.Index("ix_tool_executions_open", "created_at", **_only(sa.text("status IN ('pending','unknown')"))),
    sa.Index("ix_tool_executions_unresolved", "user_id", **_only(sa.text("status IN ('pending','unknown')"))),
)  # fmt: skip

flows = _table(
    "flows", _text("user_id", index=True), _text("thread_id", sa.ForeignKey("threads.id", ondelete="CASCADE"), index=True), _text("run_id", index=True), _text("call"),
    _text("name"), _text("engine"), _secret("data"), _text("status"), _text("reason", null=True), sa.Column("edits", sa.Integer, nullable=False),
    sa.Column("updated_at", TS, nullable=False), sa.Column("finished_at", TS), sa.Index(None, "status", "created_at"),
)  # fmt: skip

flow_proposals = _table(
    "flow_proposals", _text("flow_id", sa.ForeignKey("flows.id", ondelete="CASCADE"), index=True), _text("kind"), _secret("data"), _text("version"),
    _text("proposed_by"), _text("status"), _text("decided_by", null=True), sa.Column("decided_at", TS),
)  # fmt: skip

outbox = _table("outbox", _text("kind"), _text("ref_id"), sa.Index(None, "created_at"))

queue_jobs = _table(
    "queue_jobs", _text("topic"), _text("kind"), _text("ref_id"), sa.Column("deliveries", sa.Integer, nullable=False, server_default="0"),
    sa.Column("visible_at", TS, nullable=False), sa.Column("dead", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Index("ix_queue_jobs_ready", "topic", "visible_at", **_only(sa.text("NOT dead"))),
)  # fmt: skip

api_keys = _table(
    "api_keys", _text("name"), _text("prefix", unique=True), _text("key_hash"), sa.Column("scopes", Texts, nullable=False), _groups(),
    sa.Column("expires_at", TS), sa.Column("revoked_at", TS),
)  # fmt: skip

audit_logs = _table(
    "audit_logs", sa.Column("seq", sa.BigInteger, nullable=False), sa.Column("chain", sa.Integer, nullable=False, server_default="0"), _text("actor"), _text("action"), _text("resource"),
    sa.Column("detail", Json, nullable=False), _text("prev_hash"), _text("hash"), sa.UniqueConstraint("chain", "seq"),
)  # fmt: skip

audit_copied = _table(
    "audit_copied", sa.Column("seq", sa.BigInteger, nullable=False)
)  # the id is the number of a chain
memories = _table(
    "memories", _text("user_id", index=True), _secret("text"), _text("kind", server_default="fact")
)
memory_off = _table("memory_off")  # the id is that of a user who switched it off
run_vectors = _table(  # what the search by meaning compares; gone with the run
    "run_vectors", _text("run_id", sa.ForeignKey("runs.id", ondelete="CASCADE"), unique=True, index=True), _text("user_id", index=True), _text("model"), _secret("vector"),
)  # fmt: skip
spent_tokens = _table(
    "spent_tokens", _text("user_id", index=True), sa.Column("tokens", sa.BigInteger, nullable=False)
)
images = _table(
    "images", _text("user_id", index=True), _text("thread_id", sa.ForeignKey("threads.id", ondelete="CASCADE"), null=True, index=True),
    _text("content_type"), sa.Column("size", sa.Integer, nullable=False), _secret("data"),
)  # fmt: skip
conversation_messages = _table(
    "conversation_messages", _text("user_id", index=True), _text("from_thread"), _text("to_thread", sa.ForeignKey("threads.id", ondelete="CASCADE"), index=True),
    _secret("text"), sa.Column("hops", sa.Integer, nullable=False), sa.Column("delivered_at", TS), _text("run_id", null=True, index=True), _groups(),
)  # fmt: skip
encryption_keys = _table(  # the id is the name of the key
    "encryption_keys", sa.Column("number", sa.Integer, nullable=False, unique=True), _text("wrapped"), _text("wrapped_by"),
    sa.Column("active_from", TS, nullable=False),
)  # fmt: skip

live_config = _table(
    "live_config", _text("name"), sa.Column("version", sa.Integer, nullable=False), _secret("value"), _text("author"), sa.UniqueConstraint("name", "version"),
)  # fmt: skip
schedules = _table(
    "schedules", _text("user_id", index=True), _text("agent_id", sa.ForeignKey("agents.id")), _text("cron"), _text("timezone"), _secret("input"),
    sa.Column("next_run_at", TS, nullable=False), sa.Column("enabled", sa.Boolean, nullable=False), _text("last_run_id", null=True), _text("last_error", null=True), _groups(), sa.Column("confirmed_at", TS, nullable=False, server_default=sa.func.now()),
    sa.Index("ix_schedules_due", "next_run_at", **_only(sa.text("enabled"))),
)  # fmt: skip
feedback = _table(
    "feedback", _text("run_id", sa.ForeignKey("runs.id", ondelete="CASCADE")), _text("user_id"), sa.Column("score", sa.Integer, nullable=False),
    _secret("comment", null=True), sa.UniqueConstraint("run_id", "user_id"),
)  # fmt: skip
knowledge_bases = _table(
    "knowledge_bases",
    _text("name"),
    _text("description"),
    _groups("allowed_groups"),
    sa.Column("chunks", Json, nullable=False),
    sa.Column("search", Json, nullable=False),
)
artifacts = _table(
    "artifacts", _text("user_id", index=True), _text("thread_id", sa.ForeignKey("threads.id", ondelete="CASCADE")), _text("path"), _text("content_type"),
    sa.Column("size", sa.BigInteger, nullable=False), sa.Column("updated_at", TS, nullable=False), sa.UniqueConstraint("thread_id", "path"),
)  # fmt: skip
skill_proposals = _table(
    "skill_proposals", _text("user_id", index=True), _text("agent_id"), _text("name"), _secret("text"), _text("status"), _text("decided_by", null=True),
    sa.Column("decided_at", TS), sa.Index(None, "status", "created_at"),
)  # fmt: skip
run_contents = _table(  # see adapters/queue/contents.py
    "run_contents", _text("run_id", index=True), sa.Column("data", sa.LargeBinary, nullable=True), sa.Index(None, "created_at"),
)  # fmt: skip
files = _table(
    "files", _text("owner", index=True), _text("filename"), _text("content_type"), sa.Column("size", sa.BigInteger, nullable=False), _text("sha256"),
)  # fmt: skip
documents = _table(
    "documents", _text("knowledge_base_id", sa.ForeignKey("knowledge_bases.id", ondelete="CASCADE"), index=True),
    _text("file_id", sa.ForeignKey("files.id"), index=True), _text("filename"), _text("status"), _text("error", null=True),
    sa.Column("chunks", sa.Integer, nullable=False), _text("source", null=True), _text("path", null=True), _text("version", null=True),
    sa.Column("metadata", Json, nullable=False), _groups("allowed_groups"), *_lease(),
    sa.Index("uq_documents_source_path", "source", "knowledge_base_id", "path", unique=True),
)  # fmt: skip
source_states = _table(
    "source_states", _text("status"), _text("error", null=True), sa.Column("counts", Json, nullable=False), sa.Column("problems", Json, nullable=False),
    sa.Column("last_sync_at", TS), _text("knowledge_base_id", null=True), _text("lease_owner", null=True), sa.Column("lease_until", TS),
)  # fmt: skip
passages = sa.Table(  # for the search by words
    "passages", metadata, sa.Column("id", sa.BigInteger().with_variant(sa.Integer, "sqlite"), sa.Identity(), primary_key=True), _text("knowledge_base_id", index=True),
    _text("document_id", sa.ForeignKey("documents.id", ondelete="CASCADE"), index=True), sa.Column("position", sa.Integer, nullable=False), _text("source"), _text("text"),
    sa.Column("words", postgresql.TSVECTOR().with_variant(sa.Text(), "sqlite")), sa.Index("ix_passages_words", "words", postgresql_using="gin"),
)  # fmt: skip
for _statement in (  # SQLite keeps its index in a table of its own
    "CREATE VIRTUAL TABLE passage_words USING fts5(source, text, content='passages', content_rowid='id', tokenize='unicode61 remove_diacritics 2')",
    "CREATE TRIGGER passages_added AFTER INSERT ON passages BEGIN INSERT INTO passage_words(rowid, source, text) VALUES (new.id, new.source, new.text); END",
    "CREATE TRIGGER passages_deleted AFTER DELETE ON passages BEGIN "
    "INSERT INTO passage_words(passage_words, rowid, source, text) VALUES ('delete', old.id, old.source, old.text); END",
):
    event.listen(passages, "after_create", sa.DDL(_statement).execute_if(dialect="sqlite"))
run_events = sa.Table(  # of the event bus `postgres`
    "run_events", metadata, sa.Column("id", sa.BigInteger().with_variant(sa.Integer, "sqlite"), sa.Identity(), primary_key=True), _text("channel"), _text("type"), _secret("data"),
    sa.Column("created_at", TS, nullable=False), sa.Index(None, "channel", "id"), sa.Index(None, "created_at"),
)  # fmt: skip
for _change in ("UPDATE", "DELETE"):  # the migration does the same for PostgreSQL
    event.listen(
        audit_logs, "after_create",
        sa.DDL(f"CREATE TRIGGER audit_logs_no_{_change.lower()} BEFORE {_change} ON audit_logs BEGIN SELECT RAISE(ABORT, 'audit_logs is append-only'); END").execute_if(dialect="sqlite"),
    )  # fmt: skip
credentials = _table(
    "credentials", _text("user_id", index=True), _secret("value"), sa.Column("expires_at", TS, index=True)
)
skills = _table("skills", _text("sha256"), sa.Column("archive", sa.LargeBinary, nullable=False))
webhooks = _table("webhooks", _text("url"), sa.Column("events", Texts, nullable=False), _secret("secret"))
webhook_deliveries = _table(
    "webhook_deliveries", _text("webhook_id", sa.ForeignKey("webhooks.id", ondelete="CASCADE"), index=True), _text("event"), sa.Column("payload", Json, nullable=False),
    _text("status"), sa.Column("response_status", sa.Integer), *_lease(), sa.Index(None, "status", "lease_until"),
)  # fmt: skip
idempotency_keys = _table(
    "idempotency_keys", _text("request_hash"), sa.Column("status_code", sa.Integer), _secret("body", null=True), _text("run_id", null=True),
    _text("user_id", null=True, index=True), sa.Index(None, "created_at"),
)  # fmt: skip
checkpoints = _table(
    "checkpoints", sa.Column("seq", sa.BigInteger, sa.Identity(always=True), nullable=False), _text("thread_id"), _text("run_id"), _text("scope"),
    _secret("content"), sa.Index(None, "thread_id", "scope", "seq"),
)  # fmt: skip
subagent_states = _table("subagent_states", _text("thread_id", index=True), _secret("content"))
agent_files = _table(
    "agent_files", _text("owner"), _text("path"), sa.Column("size", sa.BigInteger, nullable=False), _secret("content"), sa.UniqueConstraint("owner", "path"),
)  # fmt: skip
STATE_TABLES, STATE_FILE = [checkpoints, subagent_states, agent_files], "state.db"
"""What `persistence` can move out of the database."""
