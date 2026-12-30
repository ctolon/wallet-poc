# Add a table

The example lets users keep answers they want to find again: a bookmark belongs to a user and points to a run. [add-an-endpoint.md](add-an-endpoint.md) goes on with it.

```mermaid
flowchart LR
  entity[1. Entity<br/>domain/models.py] --> table[2. Table<br/>tables.py] --> repo[3. Repository<br/>port and uow.py] --> migration[4. Migration] --> use[Use case, endpoint]
```

## 1. The entity

```python
# src/wallet_assistant/domain/models.py
@dataclass
class Bookmark:
    user_id: str
    run_id: str
    label: str
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)
```

## 2. The table

Columns have the names of the fields. `_secret` encrypts what a user wrote.

```python
# src/wallet_assistant/adapters/persistence/tables.py
bookmarks = _table(
    "bookmarks", _text("user_id", index=True), _text("run_id", sa.ForeignKey("runs.id", ondelete="CASCADE")),
    _secret("label"), sa.UniqueConstraint("user_id", "run_id"),
)  # fmt: skip
```

## 3. The repository

One line in the port, one in the class that keeps it:

```python
# src/wallet_assistant/application/ports/__init__.py, in UnitOfWork
    bookmarks: Repository[m.Bookmark]
```

```python
# src/wallet_assistant/adapters/persistence/uow.py, in SqlUnitOfWork.__init__
        self.bookmarks = repo(t.bookmarks, m.Bookmark)
```

That gives `add`, `get`, `find`, `cas` and `delete` with filters. A query of its own is a method of the port and of `SqlUnitOfWork`, such as `tokens_since`.

## 4. The migration

It is written by comparing the tables in the code with a database that has the current schema. An empty one is enough:

```sh
docker run -d --rm --name schema -e POSTGRES_PASSWORD=schema -p 5433:5432 postgres:18
export DATABASE__URL=postgresql://postgres:schema@localhost:5433/postgres
uv run wallet-assistant-admin migrate                       # the schema before your change
uv run wallet-assistant-admin new-migration "bookmarks"     # a file in src/wallet_assistant/migrations/versions
uv run ruff format src                                # in the style of the project
uv run wallet-assistant-admin migrate                       # and try it
docker stop schema
```

The files are numbered. 0001 to 0003 belong to the template, so your first one is `0004_…`. Read the file before you commit it. A renamed column looks like one that was dropped and one that was added, and that loses its content.

- **Never change a migration that has run somewhere.** Write another one.
- **Only add** in a release: a new column with a default or `NULL`, a new table. Old processes still run while the new ones start. Remove a column one release later.
- SQLite, for development, has no migrations: start with a new file.

Describe the table and its columns in `ABOUT` in `docs/database.py`; `id` and `created_at` can be left out. Then write [database.md](../database.md) again, or `tests/unit/test_database_docs.py` fails:

```sh
uv run python docs/database.py
```

## 5. Data of a user

A table with a `user_id` belongs into `export` and `erase` in `src/wallet_assistant/application/threads.py`, or a request for deletion leaves something behind. In `export`:

```python
            out["bookmarks"] = [
                {"run_id": b.run_id, "label": b.label, "created_at": b.created_at} for b in await _all(uow.bookmarks, user_id=user)
            ]
```

In `erase`. Here rows go with their run, but one more line keeps that visible:

```python
            await uow.bookmarks.delete(user_id=user)
```
