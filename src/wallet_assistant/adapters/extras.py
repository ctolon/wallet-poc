"""Packages of a single adapter are extras. Nothing imports them until the adapter is used, so a project runs without
the ones it does not configure, and a missing one says how to install it."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager


class MissingPackage(RuntimeError):
    pass


@contextmanager
def needs(what: str, extra: str | None) -> Generator[None]:
    """Around the import of an optional package."""
    try:
        yield
    except (
        ImportError
    ) as e:  # not only ModuleNotFoundError: `from google.cloud import storage` raises this one
        name = e.name or str(e)
        if extra is None or name.startswith("wallet_assistant"):
            raise
        raise MissingPackage(
            f"{what} needs a package that is not installed ({name}): uv sync --extra {extra}"
        ) from e
