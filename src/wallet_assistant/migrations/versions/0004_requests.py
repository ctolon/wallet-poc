"""what a request asked for beyond its messages, branches of conversations, files made by agents, and skills they propose"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("runs", sa.Column("request", sa.Text(), nullable=True))
    op.add_column("threads", sa.Column("branched_from", sa.Text(), nullable=True))
    op.create_index(op.f("ix_threads_branched_from"), "threads", ["branched_from"])
    op.create_table(
        "artifacts",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("thread_id", sa.Text(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("content_type", sa.Text(), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["thread_id"], ["threads.id"], name=op.f("fk_artifacts_thread_id_threads"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_artifacts")),
        sa.UniqueConstraint("thread_id", "path", name=op.f("uq_artifacts_thread_id_path")),
    )
    op.create_index(op.f("ix_artifacts_user_id"), "artifacts", ["user_id"])
    op.create_table(
        "skill_proposals",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("agent_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("decided_by", sa.Text(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_skill_proposals")),
    )
    op.create_index(op.f("ix_skill_proposals_user_id"), "skill_proposals", ["user_id"])
    op.create_index(op.f("ix_skill_proposals_status_created_at"), "skill_proposals", ["status", "created_at"])
    op.create_table(
        "run_contents",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_run_contents")),
    )
    op.create_index(op.f("ix_run_contents_run_id"), "run_contents", ["run_id"])
    op.create_index(op.f("ix_run_contents_created_at"), "run_contents", ["created_at"])


def downgrade() -> None:
    op.drop_table("run_contents")
    op.drop_table("skill_proposals")
    op.drop_table("artifacts")
    op.drop_index(op.f("ix_threads_branched_from"), "threads")
    op.drop_column("threads", "branched_from")
    op.drop_column("runs", "request")
