from alembic import context
from sqlalchemy import create_engine, text

from wallet_assistant.adapters.persistence.dialect import Moment
from wallet_assistant.adapters.persistence.tables import metadata

OURS = set(metadata.tables)


def include(obj, name, type_, reflected, compare_to):  # pgvector manages its own tables
    return not (type_ == "table" and reflected and name not in OURS)


def written(
    kind, obj, autogen
):  # as what it is in PostgreSQL, so that a migration needs nothing from this code
    return "sa.DateTime(timezone=True)" if kind == "type" and isinstance(obj, Moment) else False


url = context.config.attributes["url"].replace("postgresql://", "postgresql+psycopg://", 1)
with create_engine(url).connect() as connection:
    connection.execute(text("SELECT pg_advisory_lock(724500)"))
    connection.commit()
    context.configure(
        connection=connection, target_metadata=metadata, include_object=include, render_item=written
    )
    with context.begin_transaction():
        context.run_migrations()
    connection.commit()
    connection.execute(text("SELECT pg_advisory_unlock(724500)"))
    connection.commit()
