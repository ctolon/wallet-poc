"""RFC 9457 problem details, or OpenAI's error shape on the OpenAI-compatible endpoints."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from wallet_assistant.domain.errors import AgentburstError

log = logging.getLogger(__name__)
OPENAI_PATHS = ("/v1/chat/", "/v1/responses", "/v1/models")


def problem(
    request: Request, status: int, code: str, message: str, extra: dict[str, Any] | None = None
) -> JSONResponse:
    extra = dict(extra or {})
    headers = extra.pop("headers", None) or {}
    if status == 401:
        headers.setdefault("WWW-Authenticate", "Bearer")
    if request.url.path.startswith(OPENAI_PATHS):
        kind = "invalid_request_error" if status < 500 else "server_error"
        return JSONResponse(
            {"error": {"message": message, "type": kind, "param": None, "code": code}}, status, headers
        )
    body = {
        "type": "about:blank",
        "title": code,
        "status": status,
        "detail": message,
        "request_id": getattr(request.state, "request_id", None),
        **extra,
    }
    return JSONResponse(body, status, headers, media_type="application/problem+json")


def install(app: FastAPI) -> None:
    @app.exception_handler(AgentburstError)
    async def expected(request: Request, e: AgentburstError) -> JSONResponse:
        return problem(request, e.status, e.code, e.message, e.extra)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, e: RequestValidationError) -> JSONResponse:
        # The rejected input is left out: it may hold personal data.
        errors = [
            {"field": ".".join(str(x) for x in err["loc"]), "message": err["msg"]} for err in e.errors()
        ]
        message = "; ".join(f"{x['field']}: {x['message']}" for x in errors)
        return problem(request, 422, "validation_failed", message, {"errors": errors})

    @app.exception_handler(HTTPException)
    async def http(request: Request, e: HTTPException) -> JSONResponse:
        code = {404: "not_found", 405: "method_not_allowed"}.get(e.status_code, "http_error")
        return problem(request, e.status_code, code, str(e.detail), {"headers": dict(e.headers or {})})

    @app.exception_handler(Exception)
    async def unexpected(request: Request, e: Exception) -> JSONResponse:
        log.error("unhandled error", exc_info=e)
        return problem(request, 500, "internal_error", "something went wrong")
