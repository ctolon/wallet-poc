"""Your graph flows. Every module in this folder is found by itself: it needs a function `register(flows)` and nothing else."""

from __future__ import annotations

from importlib import import_module
from pkgutil import iter_modules

from wallet_assistant.agent_runtime.flows import Flows


def register(flows: Flows) -> None:
    for module in sorted(iter_modules(__path__), key=lambda x: x.name):
        import_module(f"{__name__}.{module.name}").register(flows)
