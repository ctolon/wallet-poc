"""tokens set aside for a run, when a schedule was confirmed, kinds of notes, who wants none, and several audit chains"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("runs", sa.Column("token_limit", sa.Integer(), nullable=True))
    # SQLite adds no column whose default is an expression, so the value comes in a second step.
    with op.batch_alter_table("schedules") as table:
        table.add_column(sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE schedules SET confirmed_at = created_at")
    with op.batch_alter_table("schedules") as table:
        table.alter_column("confirmed_at", nullable=False, server_default=sa.func.now())
    op.add_column("memories", sa.Column("kind", sa.Text(), nullable=False, server_default="fact"))
    op.create_table(
        "memory_off",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memory_off")),
    )
    op.add_column("audit_logs", sa.Column("chain", sa.Integer(), nullable=False, server_default="0"))
    op.drop_constraint("uq_audit_logs_seq", "audit_logs", type_="unique")
    op.create_unique_constraint(op.f("uq_audit_logs_chain_seq"), "audit_logs", ["chain", "seq"])
    op.create_table(
        "audit_copied",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_copied")),
    )


def downgrade() -> None:
    op.drop_table("audit_copied")
    op.drop_constraint("uq_audit_logs_chain_seq", "audit_logs", type_="unique")
    op.create_unique_constraint(
        "uq_audit_logs_seq", "audit_logs", ["seq"]
    )  # fails when several chains were in use
    op.drop_column("audit_logs", "chain")
    op.drop_table("memory_off")
    op.drop_column("memories", "kind")
    with op.batch_alter_table("schedules") as table:
        table.drop_column("confirmed_at")
    op.drop_column("runs", "token_limit")
