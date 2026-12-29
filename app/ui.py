"""Serves the stats UI: one page and its static files. All data comes from /api."""

from __future__ import annotations

from html import escape
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

STATIC = Path(__file__).parent / "static"
# Nothing from other sites, no inline script or style, and no HTML built from strings.
POLICY = "; ".join((
    "default-src 'none'", "script-src 'self'", "style-src 'self'", "font-src 'self'", "img-src 'self'", "connect-src 'self'",
    "base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'", "require-trusted-types-for 'script'", "trusted-types 'none'",
))
# no-cache: a browser keeps the files but asks each time whether they changed.
HEADERS = {"Content-Security-Policy": POLICY, "Referrer-Policy": "no-referrer", "Cache-Control": "no-cache"}


class Files(StaticFiles):
    def file_response(self, *args: Any, **kwargs: Any) -> Any:
        response = super().file_response(*args, **kwargs)
        response.headers.update(HEADERS)
        return response


def managed_page(request: Request, name: str) -> str:
    """A page that knows of sign-in and Admin, and in which time zone the site lives."""
    zone = escape(request.app.state.api.settings.timezone)
    return (STATIC / name).read_text(encoding="utf-8").replace('<html lang="en">', f'<html lang="en" data-managed data-zone="{zone}">')


def add_ui(app: FastAPI, managed: bool = False) -> None:
    @app.get("/", include_in_schema=False)
    async def page(request: Request) -> Response:
        if managed:
            return HTMLResponse(managed_page(request, "index.html"), headers=HEADERS)
        return FileResponse(STATIC / "index.html", headers=HEADERS)

    app.mount("/static", Files(directory=STATIC), name="static")
