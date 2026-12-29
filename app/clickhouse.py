"""Read-only queries over ClickHouse's HTTP interface, with bound parameters only."""

from __future__ import annotations

import asyncio
import http.client
import ipaddress
import json
import logging
import re
import socket
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode, urlsplit

from app.config import Settings
from app.errors import QueryFailed

if TYPE_CHECKING:
    from app.metrics import Metrics

logger = logging.getLogger(__name__)

MAX_ROWS = 20_000
# The largest answers are about 4 MB. Python needs several times this to read one.
MAX_RESULT_BYTES = 32_000_000
# Requests that may wait for a free slot: of one caller, of all callers, and for how long.
MAX_WAITING_EACH = 12
MAX_WAITING = 24
MAX_WAIT_SECONDS = 20
PING_SECONDS = 3
BUSY = ("busy", "Too many questions at once. Try again shortly.", 503)
TOO_LARGE = ("too_many_rows", "The answer is too large. Ask for a shorter period or a lower limit.", 504)
# ClickHouse error codes that have a plain meaning for the caller.
KNOWN_ERRORS = {
    159: ("timeout", "The question took too long and was stopped. Ask for a shorter period or fewer hosts.", 504),
    160: ("timeout", "The question would take too long. Ask for a shorter period or fewer hosts.", 504),
    241: ("too_much_memory", "The question needed too much memory and was stopped. Ask for a shorter period or fewer hosts.", 504),
    202: ("busy", "ClickHouse is busy. Try again shortly.", 503),
    396: TOO_LARGE,
    60: ("not_installed", "A Heavy Flow table is missing in ClickHouse. See docs/external.md.", 502),
    81: ("not_installed", "The Heavy Flow database is missing in ClickHouse. See docs/external.md.", 502),
    164: ("read_only", "The API may only read.", 502),
    497: ("access_denied", "The ClickHouse account may not read a table it needs. See sql/reader.sql.", 502),
    516: ("access_denied", "ClickHouse refused the account or its password.", 502),
}


def _quoted(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _text(value: Any) -> str:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    return str(value)


def encode(value: Any) -> str:
    """One parameter value. ClickHouse reads scalars as escaped text and arrays as literals."""
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(str(v) if isinstance(v, int) else _quoted(_text(v)) for v in value) + "]"
    return _text(value).replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


class Params:
    """Collects values. SQL only ever contains the placeholder returned by add()."""

    def __init__(self) -> None:
        self.values: dict[str, Any] = {}

    def add(self, value: Any, kind: str) -> str:
        if kind == "IPv6" and isinstance(value, ipaddress.IPv4Address):
            value = f"::ffff:{value}"
        name = f"p{len(self.values)}"
        self.values[name] = value
        return f"{{{name}:{kind}}}"


@dataclass(eq=False)
class Ticket:
    """One request. Its queries run one after the other, so it never takes more than one slot."""

    caller: str = ""
    turn: asyncio.Lock = field(default_factory=asyncio.Lock)
    rows_read: int = 0
    peak_memory_bytes: int = 0
    internal: bool = False
    settings: Settings | None = None


# Set for each request in app/main.py.
TICKET: ContextVar[Ticket | None] = ContextVar("ticket", default=None)


def named_zones(sql, params, names):
    # Apply the current labels before filtering or grouping, also on fast raw.
    # The built-in zones and legacy names pass through unchanged.
    ids = params.add([key for key, _ in names], "Array(String)")
    values = params.add([name for _, name in names], "Array(String)")
    columns = ", ".join(f"transform(toString({z}), {ids}, {values}, "
                        f"if(startsWith({z}, 'hf:'), 'Removed network', toString({z}))) AS {z}"
                        for z in ("src_zone", "dst_zone"))

    def source(match):
        table = match[1]
        aliases = {"flows_counted": ", counted, records", "flows_classified": ""}.get(table, ", scope")
        return f"FROM (SELECT * REPLACE ({columns}){aliases} FROM heavyflow.{table})"

    return re.sub(r"FROM heavyflow\.(endpoint_hourly|zone_hourly|flows_counted|flows_classified)\b", source, sql)


class _Call:
    """One query on its way. stop() hangs up, and ClickHouse then stops the query."""

    def __init__(self) -> None:
        self.socket: socket.socket | None = None
        ticket = TICKET.get()
        self.settings = ticket.settings if ticket else None
        self.stopped = False

    def stop(self) -> None:
        self.stopped = True
        if self.socket:
            try:
                self.socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # already closed


class ClickHouse:
    """At most `max_queries` run at once, one for each request. One caller gets all but one of the
    slots, so slow questions never block everybody else. ping() needs no slot."""

    def __init__(self, settings: Settings, metrics: Metrics | None = None) -> None:
        self._settings = settings
        self._metrics = metrics
        self._url = urlsplit(settings.clickhouse_url)
        self._slots, self._slots_each = settings.max_queries, max(1, settings.max_queries - 1)
        self._running: Counter[str] = Counter()  # per caller
        self._waiting: list[tuple[str, asyncio.Future[None]]] = []
        self._pool = ThreadPoolExecutor(settings.max_queries, thread_name_prefix="clickhouse")
        self._ping_pool = ThreadPoolExecutor(1, thread_name_prefix="ping")
        self._ping: asyncio.Future[Any] | None = None

    def reconfigure(self, settings: Settings) -> None:
        # Keep the shared admission queue. Old workers drain; new questions
        # count those workers against the new limit until they finish.
        if settings.max_queries != self._slots:
            self._slots, self._slots_each = settings.max_queries, settings.max_queries - 1
            self._pool.shutdown(wait=False)
            self._pool = ThreadPoolExecutor(self._slots, thread_name_prefix="clickhouse")
            self._start_next()
        self._settings = settings

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._ping_pool.shutdown(wait=False, cancel_futures=True)

    async def rows(self, sql: str, params: Params | None = None, within: int | None = None) -> list[dict[str, Any]]:
        """`within` is for extras: the seconds for everything, of which at most half to wait for a slot.

        Earlier queries of the same request do not count, because its answer needs them anyway.
        """
        ticket = TICKET.get() or Ticket()
        longest = (ticket.settings or self._settings).max_seconds
        async with ticket.turn:
            try:
                async with asyncio.timeout(within):
                    await self._take_slot(ticket, within / 2 if within else MAX_WAIT_SECONDS)
                    try:
                        rows, read_rows, memory_bytes = await self._ask(self._pool, sql, params or Params(), min(within or longest, longest))
                        ticket.rows_read += read_rows
                        if memory_bytes > ticket.peak_memory_bytes:
                            ticket.peak_memory_bytes = memory_bytes
                        return rows
                    finally:
                        self._return_slot(ticket.caller)
            except TimeoutError:
                raise QueryFailed("timeout", "ClickHouse did not answer in time.", 504) from None

    async def ping(self) -> None:
        """Does ClickHouse answer this account? Several callers share one check."""
        if self._ping is None or self._ping.done():
            self._ping = asyncio.ensure_future(self._ask(self._ping_pool, "SELECT 1", Params(), PING_SECONDS))
        await asyncio.shield(self._ping)

    async def _take_slot(self, ticket: Ticket, seconds: float) -> None:
        caller = ticket.caller
        self._waiting = [w for w in self._waiting if not w[1].done()]
        if len(self._waiting) >= MAX_WAITING or sum(w[0] == caller for w in self._waiting) >= MAX_WAITING_EACH:
            raise QueryFailed(*BUSY)
        free: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._waiting.append((caller, free))
        self._start_next()
        if free.done():
            return
        began = time.monotonic()
        try:
            async with asyncio.timeout(seconds):
                await free
        except BaseException as exc:
            if free.done() and not free.cancelled():
                self._return_slot(caller)
            if isinstance(exc, TimeoutError):
                raise QueryFailed(*BUSY) from None
            raise
        finally:
            if self._metrics and not ticket.internal:
                self._metrics.record_slot_wait(time.monotonic() - began)

    def _return_slot(self, caller: str) -> None:
        self._running[caller] -= 1
        if not self._running[caller]:
            del self._running[caller]
        self._start_next()

    def _start_next(self) -> None:
        while self._running.total() < self._slots:
            ready = [w for w in self._waiting if not w[1].done() and self._running[w[0]] < self._slots_each]
            if not ready:
                return
            # The caller with the fewest queries running goes first, then whoever waited longest.
            caller, free = min(ready, key=lambda w: self._running[w[0]])
            self._running[caller] += 1
            free.set_result(None)

    async def _ask(self, pool: ThreadPoolExecutor, sql: str, params: Params, seconds: int) -> tuple[list[dict[str, Any]], int, int]:
        call = _Call()
        future = asyncio.get_running_loop().run_in_executor(pool, self._run, call, sql, params, seconds)
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            call.stop()
            future.add_done_callback(lambda done: done.cancelled() or done.exception())
            raise

    def _run(self, call: _Call, sql: str, params: Params, seconds: int) -> tuple[list[dict[str, Any]], int, int]:
        settings = call.settings or self._settings
        limits = {
            "default_format": "JSONCompact",
            # 2, not 1: it refuses writes just the same, but 1 would also refuse the limits below.
            "readonly": 2,
            "max_execution_time": seconds,
            "max_memory_usage": settings.max_memory_bytes,
            "max_result_rows": MAX_ROWS,
            "max_result_bytes": MAX_RESULT_BYTES,
            "result_overflow_mode": "throw",
            "timeout_overflow_mode": "throw",
            "cancel_http_readonly_queries_on_client_close": 1,
            # Send nothing before the query is done, so a late error is still an HTTP error.
            "wait_end_of_query": 1,
        }
        if settings.network_names is not None and ("src_zone" in sql or "dst_zone" in sql):
            params_copy = Params()
            params_copy.values.update(params.values)
            params = params_copy
            sql = named_zones(sql, params, settings.network_names)
        boundary = uuid.uuid4().hex
        fields = {"query": sql} | {f"param_{name}": encode(value) for name, value in params.values.items()}
        body = "".join(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n' for name, value in fields.items()
        ) + f"--{boundary}--\r\n"
        headers = {
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "X-ClickHouse-User": settings.clickhouse_user,
            "X-ClickHouse-Key": settings.clickhouse_password,
        }
        connect = http.client.HTTPSConnection if self._url.scheme == "https" else http.client.HTTPConnection
        connection = connect(self._url.hostname, self._url.port, timeout=seconds + 5)
        try:
            connection.connect()
            call.socket = connection.sock
            if call.stopped:
                raise ConnectionAbortedError
            connection.request("POST", f"{self._url.path or '/'}?{urlencode(limits)}", body.encode(), headers)
            response = connection.getresponse()
            data = response.read(MAX_RESULT_BYTES + 1)
        except (OSError, http.client.HTTPException) as exc:
            if call.stopped:
                raise QueryFailed("stopped", "Nobody waits for this answer any more.", 503) from None
            if isinstance(exc, TimeoutError):
                raise QueryFailed("timeout", "ClickHouse did not answer in time.", 504) from exc
            logger.warning("ClickHouse is unreachable: %s", exc)
            raise QueryFailed("unreachable", "ClickHouse cannot be reached.", 503) from exc
        finally:
            connection.close()
        if response.status != 200:
            code = response.getheader("X-ClickHouse-Exception-Code", "")
            logger.warning("ClickHouse error %s: %s", code or response.status, data[:500].decode(errors="replace"))
            raise QueryFailed(*KNOWN_ERRORS.get(int(code) if code.isdigit() else 0, ("clickhouse_error", "ClickHouse could not answer. The API log has the error.", 502)))
        if len(data) > MAX_RESULT_BYTES:
            raise QueryFailed(*TOO_LARGE)
        read_rows = memory_bytes = 0
        if summary := response.getheader("X-ClickHouse-Summary"):
            try:
                info = json.loads(summary)
                read_rows = int(info.get("read_rows") or 0)
                memory_bytes = int(info.get("memory_usage") or 0)
            except (ValueError, TypeError):
                pass
        answer = json.loads(data)
        names = [column["name"] for column in answer["meta"]]
        return [dict(zip(names, row)) for row in answer["data"]], read_rows, memory_bytes
