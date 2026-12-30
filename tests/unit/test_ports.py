"""Every adapter keeps the contract of its port: the same methods, which take what the port promises."""

from __future__ import annotations

import inspect
from typing import Any

import pytest

from wallet_assistant.adapters.extras import MissingPackage
from wallet_assistant.adapters.registry import ADAPTERS, load
from wallet_assistant.application import ports

PORTS: dict[str, Any] = {
    "keys": ports.KeyStore,
    "queue": ports.MessageQueue,
    "eventbus": ports.EventBus,
    "audit": ports.AuditSink,
    "vector": ports.VectorStore,
    "storage": ports.ObjectStorage,
    "embedding": ports.Embedder,
}


@pytest.mark.parametrize(("port", "name"), [(p, n) for p, names in ADAPTERS.items() for n in names])
def test_adapter_fits_its_port(port: str, name: str) -> None:
    try:
        adapter = load(port, name)
    except MissingPackage as e:
        pytest.skip(str(e))
    for method, wanted in inspect.getmembers(PORTS[port], inspect.isfunction):
        if method.startswith("_"):
            continue
        found = getattr(adapter, method, None)
        assert found, f"{adapter.__name__} has no {method}()"
        assert list(inspect.signature(found).parameters) == list(inspect.signature(wanted).parameters), method
        assert not getattr(found, "__isabstractmethod__", False), method
