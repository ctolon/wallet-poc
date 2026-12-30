# Add an endpoint

The example continues [add-a-table.md](add-a-table.md): users keep and list bookmarks.

```mermaid
flowchart LR
  http[Request] --> router[Router<br/>shape and scope] --> service[Use case<br/>rules, transaction] --> port[UnitOfWork] --> db[(Database)]
```

The router knows HTTP and nothing else. The rules are in the use case, where a tool, a job or another protocol can use them too.

## 1. The use case

```python
# src/wallet_assistant/application/bookmarks.py
"""Answers that a user wants to find again."""

from __future__ import annotations

from typing import Any

from wallet_assistant.application.ports import UowFactory
from wallet_assistant.application.runs import user_of
from wallet_assistant.domain.errors import NotFound
from wallet_assistant.domain.models import Bookmark, Principal


class BookmarkService:
    def __init__(self, uow: UowFactory) -> None:
        self._uow = uow

    async def add(self, principal: Principal, run_id: str, label: str) -> Bookmark:
        user = user_of(principal)
        async with self._uow() as uow:
            if not await uow.runs.get(run_id, user_id=user):
                raise NotFound("run not found")  # also for the run of somebody else
            bookmark = await uow.bookmarks.add(Bookmark(user, run_id, label))
            await uow.commit()
        return bookmark

    async def list(self, principal: Principal, limit: int, after: Any = None) -> list[Bookmark]:
        async with self._uow() as uow:
            return await uow.bookmarks.find(limit=limit, after=after, user_id=user_of(principal))
```

Errors of `domain/errors.py` become the right status by themselves. Every query filters by the user.

## 2. The router

```python
# src/wallet_assistant/api/routers/bookmarks.py
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from wallet_assistant.api.deps import C, IdempotentRoute, Paged, require
from wallet_assistant.api.schemas import Page
from wallet_assistant.domain.models import Bookmark, Principal, Scope

router = APIRouter(prefix="/v1/bookmarks", tags=["bookmarks"], route_class=IdempotentRoute)
Chat = Annotated[Principal, require(Scope.CHAT)]


class BookmarkCreate(BaseModel):
    run_id: str
    label: str = Field(min_length=1, max_length=200)


class BookmarkOut(BaseModel):
    id: str
    run_id: str
    label: str
    created_at: datetime


def view(b: Bookmark) -> dict[str, Any]:
    return {f: getattr(b, f) for f in BookmarkOut.model_fields}


@router.post("", response_model=BookmarkOut, status_code=201)
async def create(body: BookmarkCreate, c: C, p: Chat) -> dict[str, Any]:
    return view(await c.bookmarks.add(p, body.run_id, body.label))


@router.get("", response_model=Page[BookmarkOut])
async def list_bookmarks(c: C, p: Chat, page: Paged) -> dict[str, Any]:
    return page.wrap(await c.bookmarks.list(p, page.limit, page.after), view)
```

`require` signs the caller in and checks the scope, `Paged` brings the cursor, and `IdempotentRoute` answers a repeated request with the same `Idempotency-Key` from before.

## 3. Connect both

```python
# src/wallet_assistant/bootstrap.py: the import, a field of Container above those with a default, and its value where Container is made
from wallet_assistant.application.bookmarks import BookmarkService

    bookmarks: BookmarkService

            bookmarks=BookmarkService(uow),
```

```python
# src/wallet_assistant/api/main.py: the import, and a line in `offered`
from wallet_assistant.api.routers import bookmarks

        "bookmarks": (True, [bookmarks.router]),
```

```python
# src/wallet_assistant/config/settings.py, in Surface, so that api.serve can name it
    "bookmarks",
```

## 4. Test it

```python
# tests/integration/test_bookmarks.py
from __future__ import annotations

from tests.conftest import Client


async def test_bookmarks_belong_to_their_user(api: Client, user: str) -> None:
    mine, other = api.as_(user), api.as_(f"{user}-2")
    run = (await api.http.post("/v1/agents/assistant/invoke", headers=mine, json={"input": "hi"})).json()
    body = {"run_id": run["id"], "label": "the greeting"}
    assert (await api.http.post("/v1/bookmarks", headers=other, json=body)).status_code == 404
    assert (await api.http.post("/v1/bookmarks", headers=mine, json=body)).status_code == 201
    assert (await api.http.post("/v1/bookmarks", headers=mine, json=body)).status_code == 409  # once for each run
    listed = (await api.http.get("/v1/bookmarks", headers=mine)).json()["data"]
    assert [b["label"] for b in listed] == ["the greeting"]
```

`python docs/tables.py` writes the new value of `api.serve` into the documentation. For the web application run `make openapi`, and allow the path in `web/src/lib/routes.ts`.
