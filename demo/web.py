"""Mounted only by demo.yaml, never shipped in the installed web image."""
import os

from fastapi import Request
from fastapi.responses import FileResponse, HTMLResponse, Response

from app.config import Settings
from app.main import create_app
from app.ui import HEADERS, STATIC

if any(key.startswith(("CLICKHOUSE_", "HEAVY_FLOW_STATE_DIR")) for key in os.environ):
    raise RuntimeError("The demo cannot use installation settings")

app = create_app(Settings(clickhouse_url="http://demo-db:8123", hosts_file="demo/hosts.json",
                          coverage="The switch counts. The router watches internet traffic.",
                          max_memory_bytes=240_000_000, max_queries=2))
notice = """<aside class="box"><strong>Demo: made-up data</strong> · <a href="/install">Install Heavy Flow</a>
    · Pictures: <a href="/setup.png">Setup</a> and <a href="/admin.png">Admin</a></aside>"""
page = (STATIC / "index.html").read_text(encoding="utf-8").replace("</header>", "</header>" + notice)


@app.middleware("http")
async def demo(request: Request, call_next) -> Response:
    if request.method not in ("GET", "HEAD"):
        return Response(status_code=405)
    if request.url.path == "/install":
        return FileResponse("install.md", media_type="text/plain", headers=HEADERS)
    if request.url.path in ("/setup.png", "/admin.png"):
        return FileResponse("pictures" + request.url.path, headers=HEADERS)
    if request.url.path == "/" or request.url.path.endswith(".html"):
        return HTMLResponse(page, headers=HEADERS)
    return await call_next(request)
