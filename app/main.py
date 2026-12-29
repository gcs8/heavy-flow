"""Heavy Flow's read-only flow API and optional managed sign-in."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager, suppress
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, Response

from app.clickhouse import TICKET, ClickHouse, Ticket
from app.config import Settings, load_settings
from app.errors import QueryFailed, Refused
from app.hosts import load_host_file, plain_name
from app.metrics import DEVICES, MAX_FELT_MS, PAGE_VIEWS, Metrics, MetricsServer, refresh_loop
from app.query import BREAKDOWNS, DIRECTIONS, MAX_ITEMS, SOURCES, UNITS, Question, parse_exporters, parse_items, parse_protocols, parse_services, parse_span
from app.status import Api
from app.ui import add_ui

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

Text = Annotated[str | None, Query(max_length=200)]
Texts = Annotated[list[str], Query(max_length=300)]
SLOTS = ("auto", "hour", "day")


async def _api(request: Request) -> Api:
    if hasattr(request.state, "caller"):
        TICKET.set(Ticket(request.state.caller, settings=request.app.state.api.settings))
        return request.app.state.api
    # Authentik's name for the user when it is in front. Only used to share ClickHouse fairly.
    TICKET.set(Ticket(request.headers.get("x-authentik-username") or (request.client.host if request.client else "")))
    return request.app.state.api


ApiState = Annotated[Api, Depends(_api)]


def known_parameters(request: Request) -> None:
    """A misspelt or doubled filter must not quietly change the answer."""
    allowed = {p.alias: p.field_info.annotation for p in request.scope["route"].dependant.query_params}
    for name in request.query_params:
        if name not in allowed:
            raise Refused("unknown_parameter", f"{name[:80]!r} is not a parameter here. Known: {', '.join(sorted(allowed)) or 'none'}.")
        if len(request.query_params.getlist(name)) > 1 and "list" not in str(allowed[name]):
            raise Refused("repeated_parameter", f"{name} may be given only once.")


def choice(value: str, allowed: tuple[str, ...], name: str) -> str:
    if value not in allowed:
        raise Refused("bad_parameter", f"{name} must be one of: {', '.join(allowed)}.")
    return value


class StopWhenGone:
    """Cancels the work for a request when its client goes away, and with it the queries in ClickHouse."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope.get("state", {}).get("managed_body"):
            return await self.app(scope, receive, send)
        asked, gone = False, asyncio.Event()

        async def no_body() -> dict[str, Any]:
            nonlocal asked
            if asked:
                await gone.wait()
                return {"type": "http.disconnect"}
            asked = True
            return {"type": "http.request", "body": b"", "more_body": False}

        async def listen() -> None:
            while (await receive())["type"] != "http.disconnect":
                pass  # read-only endpoints ignore the request body
            gone.set()
            work.cancel()

        work, listener = asyncio.ensure_future(self.app(scope, no_body, send)), asyncio.ensure_future(listen())
        try:
            await work
        except asyncio.CancelledError:
            if not gone.is_set():
                work.cancel()
                raise
        finally:
            listener.cancel()


def create_app(settings: Settings | None = None) -> FastAPI:
    store = None
    if "HEAVY_FLOW_STATE_DIR" in os.environ:
        from app.store import Store

        try:
            settings = settings or load_settings()
        except (ValueError, KeyError, OSError):
            raise RuntimeError("Invalid managed startup environment") from None
        store = Store(os.environ["HEAVY_FLOW_STATE_DIR"])
        with store.transaction(write=False) as conn:
            config = store.current(conn)[2]
            settings = config.apply(settings)
    else:
        settings = settings or load_settings()
    hosts = config.host_file() if store and not settings.hosts_file else load_host_file(settings.hosts_file)
    metrics = Metrics()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db = ClickHouse(settings, metrics)
        app.state.api = Api(settings, hosts, db)
        app.state.metrics = metrics
        # Keep the WAL open across short request connections.
        keeper = store.connect() if store else None
        if keeper:
            from app.accounts import Workers
            from app.oidc import Provider

            app.state.hashes = Workers("password")
            app.state.provider = Provider()
            keeper.execute("PRAGMA schema_version").fetchone()
        server = refresher = None
        try:
            if settings.metrics_port:
                server = MetricsServer(settings.metrics_port, metrics, host="127.0.0.1") if store else MetricsServer(settings.metrics_port, metrics)
                refresher = asyncio.create_task(refresh_loop(db, metrics))
            yield
        finally:
            if refresher:
                refresher.cancel()
                with suppress(asyncio.CancelledError):
                    await refresher
            if server:
                server.close()
            db.close()
            if keeper:
                app.state.hashes.pool.shutdown(wait=False, cancel_futures=True)
                app.state.provider.pool.shutdown(wait=False, cancel_futures=True)
                keeper.close()

    # The interactive docs page would load scripts from another site.
    app = FastAPI(title="Heavy Flow API", lifespan=lifespan, docs_url=None, redoc_url=None)
    known = [Depends(known_parameters)]

    def is_question(request: Request) -> bool:
        return request.url.path.startswith("/api/") and request.url.path != "/api/felt"

    async def answer(view: str, source: str, work: Awaitable[dict[str, Any]]) -> dict[str, Any]:
        began = time.monotonic()
        result = await work
        ticket = TICKET.get()
        used = result["source"]["name"] if isinstance(result.get("source"), dict) else source
        metrics.record_question(
            view, used, time.monotonic() - began,
            ticket.rows_read if ticket else 0,
            ticket.peak_memory_bytes if ticket else 0,
        )
        return result

    def problem(status: str, code: str, message: str, http_status: int) -> JSONResponse:
        headers = {"Cache-Control": "no-store"} | ({"Retry-After": "5"} if code == "busy" else {})
        return JSONResponse({"status": status, "error": {"code": code, "message": message}}, http_status, headers)

    @app.exception_handler(Refused)
    async def refused(request: Request, exc: Refused) -> JSONResponse:
        if is_question(request):
            metrics.record_failure("refused")
        return problem("refused", exc.code, exc.message, exc.status)

    @app.exception_handler(QueryFailed)
    async def query_failed(request: Request, exc: QueryFailed) -> JSONResponse:
        if is_question(request) and exc.code != "stopped":
            metrics.record_failure(exc.code)
        return problem("query_failed", exc.code, exc.message, exc.status)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        if is_question(request):
            metrics.record_failure("refused")
        first = exc.errors()[0]
        return problem("refused", "bad_parameter", f"{'.'.join(map(str, first['loc'][1:]))}: {first['msg']}"[:300], 422)

    @app.exception_handler(Exception)
    async def broken(request: Request, exc: Exception) -> JSONResponse:
        if is_question(request):
            metrics.record_failure("other")
        return problem("query_failed", "internal_error", "The API failed to answer. Its log has the error.", 500)

    # Inside no_store: BaseHTTPMiddleware streams every response, which would hide small bodies from minimum_size.
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    @app.middleware("http")
    async def no_store(request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    app.add_middleware(StopWhenGone)

    @app.get("/livez")
    async def livez() -> dict[str, str]:
        """The process runs. Does not ask ClickHouse."""
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz(api: ApiState) -> dict[str, str]:
        """ClickHouse answers and accepts the account."""
        await api.db.ping()
        return {"status": "ok"}

    @app.get("/api/status", dependencies=known)
    async def status(api: ApiState, last: Text = None, start: Annotated[Text, Query(alias="from")] = None, to: Text = None) -> dict[str, Any]:
        """Last flow of each exporter, silent hours, collector gaps and how long data is kept."""
        return await answer("status", "zone", api.status(parse_span(last, start, to, "24h")))

    @app.get("/api/overview", dependencies=known)
    async def overview(
        api: ApiState, last: Text = None, start: Annotated[Text, Query(alias="from")] = None, to: Text = None,
        slot: str = "auto", without: Texts = [], hosts: Annotated[int, Query(ge=0, le=20)] = 5, hosts_of: Texts = [],
    ) -> dict[str, Any]:
        """One track per network, its busiest hosts, and the total against the weeks before."""
        if len(without) > MAX_ITEMS or not all(map(plain_name, without)):
            raise Refused("bad_item", "without must be a network name.")
        if len(hosts_of) > MAX_ITEMS:
            raise Refused("too_many_items", f"At most {MAX_ITEMS} networks fit in hosts_of.")
        selected: tuple[str, ...] | None = None
        if hosts_of:
            if not hosts:
                raise Refused("bad_parameter", "hosts_of needs hosts > 0.")
            if hosts_of == ["none"]:
                selected = ()
            else:
                names = [t.removeprefix("network:") for t in hosts_of if t.startswith("network:") and plain_name(t.removeprefix("network:"))]
                if len(names) != len(hosts_of):
                    raise Refused("bad_item", "hosts_of must be network:NAME or none.")
                selected = tuple(dict.fromkeys(names))
        return await answer("overview", "zone", api.overview(
            parse_span(last, start, to, "24h"), hosts, choice(slot, SLOTS, "slot"), tuple(dict.fromkeys(without)), selected,
        ))

    @app.get("/api/year", dependencies=known)
    async def year(
        api: ApiState, last: Text = None, start: Annotated[Text, Query(alias="from")] = None, to: Text = None, without: Texts = [],
    ) -> dict[str, Any]:
        """The same tracks per day, for a year or up to five."""
        if len(without) > MAX_ITEMS or not all(map(plain_name, without)):
            raise Refused("bad_item", "without must be a network name.")
        return await answer("year", "zone", api.overview(parse_span(last, start, to, "365d"), 0, "day", tuple(dict.fromkeys(without))))

    @app.get("/api/hosts/{host}", dependencies=known)
    async def host(
        api: ApiState, host: str, last: Text = None, start: Annotated[Text, Query(alias="from")] = None, to: Text = None,
        slot: str = "auto", limit: Annotated[int, Query(ge=1, le=100)] = 10,
    ) -> dict[str, Any]:
        """One host, by name or address: a track for each host and service it talks to."""
        return await answer("host", "hourly", api.host(host, parse_span(last, start, to, "24h"), limit, choice(slot, SLOTS, "slot")))

    @app.get("/api/explore", dependencies=known)
    async def explore(
        api: ApiState, a: Texts = [], b: Texts = [], direction: str = "both", service: Texts = [], protocol: Texts = [], exporter: Texts = [],
        last: Text = None, start: Annotated[Text, Query(alias="from")] = None, to: Text = None,
        by: str = "service", unit: str = "bytes", source: str = "auto", slot: str = "auto", limit: Annotated[int, Query(ge=1, le=100)] = 10,
    ) -> dict[str, Any]:
        """Traffic between two sides, split by one thing."""
        question = Question(
            parse_span(last, start, to, "24h"), parse_items(a, api.hosts), parse_items(b, api.hosts), choice(direction, DIRECTIONS, "direction"),
            parse_services(service), parse_protocols(protocol), parse_exporters(exporter),
            choice(by, BREAKDOWNS, "by"), choice(unit, UNITS, "unit"), limit, choice(source, SOURCES, "source"),
        )
        return await answer("explore", "hourly", api.explore(question, choice(slot, SLOTS, "slot")))

    @app.get("/api/suggest", dependencies=known)
    async def suggest(api: ApiState, q: Annotated[str, Query(max_length=100)] = "", box: str = "side", limit: Annotated[int, Query(ge=1, le=100)] = 10) -> dict[str, Any]:
        """Hosts, networks, providers and services that match the text."""
        if q and not q.isprintable():
            raise Refused("bad_parameter", "q must be plain text.")
        return await answer("suggest", "hourly", api.suggest(q, choice(box, ("side", "service", "any"), "box"), limit))

    @app.get("/api/talkers", dependencies=known)
    async def talkers(
        api: ApiState, of: Texts = [], service: Texts = [], protocol: Texts = [], exporter: Texts = [],
        last: Text = None, start: Annotated[Text, Query(alias="from")] = None, to: Text = None, limit: Annotated[int, Query(ge=1, le=500)] = 20,
    ) -> dict[str, Any]:
        """The busiest hosts of a network or host set."""
        return await answer("talkers", "hourly", api.talkers(Question(
            parse_span(last, start, to, "24h"), a=parse_items(of, api.hosts), services=parse_services(service),
            protocols=parse_protocols(protocol), exporters=parse_exporters(exporter), by="a", limit=limit, source="hourly",
        )))

    @app.get("/api/edges", dependencies=known)
    async def edges(
        api: ApiState, a: Texts = [], b: Texts = [], service: Texts = [], protocol: Texts = [], exporter: Texts = [],
        last: Text = None, start: Annotated[Text, Query(alias="from")] = None, to: Text = None, limit: Annotated[int, Query(ge=1, le=5000)] = 500,
    ) -> dict[str, Any]:
        """Client, server and service of every conversation in a period."""
        return await answer("edges", "hourly", api.edges(Question(
            parse_span(last, start, to, "24h"), parse_items(a, api.hosts), parse_items(b, api.hosts), services=parse_services(service),
            protocols=parse_protocols(protocol), exporters=parse_exporters(exporter), by="pair", limit=limit, source="hourly",
        )))

    @app.get("/api/felt", dependencies=known, status_code=204)
    async def felt(view: str, device: str, ms: Annotated[int, Query(ge=0, le=MAX_FELT_MS)]) -> Response:
        """Page time as felt by the browser after first drawing a view."""
        metrics.record_page(choice(view, PAGE_VIEWS, "view"), choice(device, DEVICES, "device"), ms)
        return Response(status_code=204)

    add_ui(app, managed=store is not None)
    if store:
        from app.admin import install

        install(app, store)
    return app
