"""what outlives the run of a graph flow, proposals of operators, and what an operation was aimed at"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "flows",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("thread_id", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("call", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("engine", sa.Text(), nullable=False),
        sa.Column("data", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("edits", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["thread_id"], ["threads.id"], name=op.f("fk_flows_thread_id"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_flows")),
    )
    op.create_index(op.f("ix_flows_run_id"), "flows", ["run_id"])
    op.create_index(op.f("ix_flows_status_created_at"), "flows", ["status", "created_at"])
    op.create_index(op.f("ix_flows_thread_id"), "flows", ["thread_id"])
    op.create_index(op.f("ix_flows_user_id"), "flows", ["user_id"])
    op.create_table(
        "flow_proposals",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("flow_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("data", sa.Text(), nullable=False),
        sa.Column("version", sa.Text(), nullable=False),
        sa.Column("proposed_by", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("decided_by", sa.Text(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["flow_id"], ["flows.id"], name=op.f("fk_flow_proposals_flow_id"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_flow_proposals")),
    )
    op.create_index(op.f("ix_flow_proposals_flow_id"), "flow_proposals", ["flow_id"])
    op.add_column("tool_executions", sa.Column("operation", sa.Text(), nullable=True))
    op.add_column("tool_executions", sa.Column("target_hash", sa.Text(), nullable=True))
    op.add_column("tool_executions", sa.Column("flow_id", sa.Text(), nullable=True))
    op.create_index(op.f("ix_tool_executions_flow_id"), "tool_executions", ["flow_id"])
    op.create_index(
        "ix_tool_executions_unresolved",
        "tool_executions",
        ["user_id"],
        postgresql_where=sa.text("status IN ('pending','unknown')"),
        sqlite_where=sa.text("status IN ('pending','unknown')"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_tool_executions_unresolved",
        table_name="tool_executions",
        postgresql_where=sa.text("status IN ('pending','unknown')"),
        sqlite_where=sa.text("status IN ('pending','unknown')"),
    )
    op.drop_index(op.f("ix_tool_executions_flow_id"), table_name="tool_executions")
    op.drop_column("tool_executions", "flow_id")
    op.drop_column("tool_executions", "target_hash")
    op.drop_column("tool_executions", "operation")
    op.drop_index(op.f("ix_flow_proposals_flow_id"), table_name="flow_proposals")
    op.drop_table("flow_proposals")
    op.drop_index(op.f("ix_flows_user_id"), table_name="flows")
    op.drop_index(op.f("ix_flows_thread_id"), table_name="flows")
    op.drop_index(op.f("ix_flows_status_created_at"), table_name="flows")
    op.drop_index(op.f("ix_flows_run_id"), table_name="flows")
    op.drop_table("flows")
