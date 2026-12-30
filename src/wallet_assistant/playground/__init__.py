"""`/playground`: try agents in the browser and see every step. It comes from this process and calls the same API as any client.

The page holds no data and no key, so it needs no sign-in of its own.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from jinja2 import Environment, FileSystemLoader

from wallet_assistant.config.settings import Settings

FILES = Path(__file__).parent
SERVED = {
    "playground.js": "text/javascript",
    "playground.css": "text/css",
    "icon.svg": "image/svg+xml",
    "font.woff2": "font/woff2",
    "font-ext.woff2": "font/woff2",
}
POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' blob:; media-src blob:; connect-src 'self'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


def router(settings: Settings, title: str) -> APIRouter:
    out = APIRouter(prefix="/playground", include_in_schema=False)
    pages = Environment(loader=FileSystemLoader(FILES), autoescape=True)

    @out.get("")
    async def page() -> HTMLResponse:
        html = pages.get_template("index.html").render(
            title=title, base="/playground", api="", methods=settings.auth.methods
        )
        return HTMLResponse(html, headers={"Content-Security-Policy": POLICY})

    @out.get("/static/{name}")
    async def static(name: str) -> FileResponse:
        if name not in SERVED:
            raise HTTPException(404)
        return FileResponse(FILES / name, media_type=SERVED[name], headers={"Cache-Control": "no-cache"})

    return out
