from __future__ import annotations

from datetime import UTC
from typing import Any

from pymongo import MongoClient, ReadPreference
from pymongo.errors import DuplicateKeyError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from wallet_assistant.application.ports import StoredKey
from wallet_assistant.config.settings import Settings


class MongoKeys:
    """A collection in MongoDB, apart from the data that the keys open. The number of a key is its `_id`."""

    def __init__(self, s: Settings) -> None:
        k = s.security.keys
        if not k.url:
            raise RuntimeError("security.keys.store is mongodb, which needs security.keys.url")
        self._client: Any = MongoClient(
            k.url.get_secret_value(), serverSelectionTimeoutMS=10_000, tz_aware=True, tzinfo=UTC
        )
        # A key that a failover forgets would take the data with it.
        self._keys = self._client.get_default_database("wallet_assistant").get_collection(
            k.collection,
            read_preference=ReadPreference.PRIMARY,
            read_concern=ReadConcern("majority"),
            write_concern=WriteConcern("majority", j=True, wtimeout=10_000),
        )

    def all(self) -> list[StoredKey]:
        return [
            StoredKey(d["name"], d["_id"], d["wrapped"], d["wrapped_by"], d["active_from"])
            for d in self._keys.find().sort("_id")
        ]

    def add(self, key: StoredKey) -> bool:
        try:
            self._keys.insert_one(
                {
                    "_id": key.number,
                    "name": key.name,
                    "wrapped": key.wrapped,
                    "wrapped_by": key.wrapped_by,
                    "active_from": key.active_from,
                }
            )
        except DuplicateKeyError:
            return False
        return True

    def replace(self, key: StoredKey, wrapped: str, wrapped_by: str) -> bool:
        change = {"$set": {"wrapped": wrapped, "wrapped_by": wrapped_by}}
        return self._keys.update_one({"_id": key.number, "wrapped": key.wrapped}, change).matched_count == 1

    def close(self) -> None:
        self._client.close()
