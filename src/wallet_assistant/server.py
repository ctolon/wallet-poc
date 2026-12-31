"""Starts the HTTP server the way `server` in the settings says."""

from __future__ import annotations

import asyncio
import os
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from wallet_assistant.adapters.extras import needs
from wallet_assistant.config.settings import ServerSettings, Settings


def loop_factory(s: ServerSettings) -> Callable[[], asyncio.AbstractEventLoop] | None:
    """For asyncio.run in the worker; the servers take the name."""
    if s.loop == "asyncio":
        return None
    try:
        import uvloop
    except ImportError:
        if s.loop == "uvloop":
            raise
        return None
    return uvloop.new_event_loop


def set_threads(s: ServerSettings) -> None:
    """Blocking code runs in two pools: the one of asyncio.to_thread and the one of AnyIO, which FastAPI uses."""
    if s.threads:
        from anyio.to_thread import current_default_thread_limiter

        asyncio.get_running_loop().set_default_executor(
            ThreadPoolExecutor(s.threads, thread_name_prefix="blocking")
        )
        current_default_thread_limiter().total_tokens = s.threads


def share_metrics(settings: Settings) -> None:
    """Several processes cannot each open the metrics port: they write to a folder, and this process serves the sum."""
    from prometheus_client import CollectorRegistry, start_http_server, values
    from prometheus_client.multiprocess import MultiProcessCollector

    folder = tempfile.mkdtemp(prefix="metrics-")
    os.environ["PROMETHEUS_MULTIPROC_DIR"] = folder  # the children read it when they start
    values.ValueClass = values.MutexValue  # this process counts nothing
    if settings.telemetry.metrics_port:
        registry = CollectorRegistry()
        MultiProcessCollector(registry, folder)
        start_http_server(settings.telemetry.metrics_port, registry=registry)


def serve(app: str, settings: Settings) -> None:
    """`app` is the import path of a function that returns the application; every process calls it for itself."""
    s, api, grace = settings.server, settings.api, settings.runs.shutdown_seconds
    if s.implementation == "granian":
        with needs("server.implementation 'granian'", "granian"):
            from granian import Granian
            from granian.constants import Interfaces, Loops

        limits: dict[str, Any] = {"backpressure": s.max_connections} if s.max_connections else {}
        Granian(
            app, address=api.host, port=api.port, interface=Interfaces.ASGI, workers=s.processes, loop=Loops(s.loop), backlog=s.backlog,
            factory=True, log_enabled=False, workers_kill_timeout=grace, respawn_failed_workers=True, websockets=False, **limits,
        ).serve()  # fmt: skip
        return
    import uvicorn

    uvicorn.run(
        app, factory=True, host=api.host, port=api.port, workers=s.processes, loop=s.loop, backlog=s.backlog, timeout_keep_alive=s.keep_alive_seconds,
        limit_concurrency=s.max_connections, log_config=None, timeout_graceful_shutdown=grace,
        proxy_headers="gateway" not in settings.auth.methods,  # api/gateway.py does it then, after it has seen the real address
    )  # fmt: skip
