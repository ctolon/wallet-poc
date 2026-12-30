"""Your context sources. Every module in this folder is found by itself: it needs a function `register(sources, box)`."""

from __future__ import annotations

from importlib import import_module
from pkgutil import iter_modules

from wallet_assistant.agent_runtime.context import Sources
from wallet_assistant.agent_runtime.tools.base import Toolbox


def register(sources: Sources, box: Toolbox) -> None:
    for module in sorted(iter_modules(__path__), key=lambda x: x.name):
        import_module(f"{__name__}.{module.name}").register(sources, box)
