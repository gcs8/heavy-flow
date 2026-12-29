"""Prometheus metrics, served on a separate plain port.

Labels are fixed words, table names or the build commit: never addresses, host names or questions.
"""

from __future__ import annotations

import asyncio
import http.server
import logging
import os
import re
import threading
import time
from collections import deque
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from app.clickhouse import ClickHouse

logger = logging.getLogger(__name__)

PROMETHEUS_TYPE = "text/plain; version=0.0.4; charset=utf-8"
QUESTION_BUCKETS = (0.1, 0.25, 0.5, 1.0, 2.0, 3.0, 5.0, 10.0, 20.0, 30.0, 60.0)
PAGE_BUCKETS = (0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0)
FAILURE_CODES = ("timeout", "busy", "too_much_memory", "too_many_rows", "unreachable", "refused", "other")
VIEWS = ("overview", "year", "host", "explore", "suggest", "status", "talkers", "edges")
SOURCES = ("raw", "hourly", "zone")
PAGE_VIEWS = ("mix", "explore", "host", "year")
DEVICES = ("phone", "wide")
# Shown as 0 from the start: Prometheus sees no increase when a series begins at 1, and this site has few visits.
ASKED = (("overview", "zone"), ("year", "zone"), ("status", "zone"), ("host", "hourly"), ("suggest", "hourly"), ("talkers", "hourly"), ("edges", "hourly"),
         ("explore", "raw"), ("explore", "hourly"), ("explore", "zone"))
MAX_FELT_MS = 300_000
WINDOW_SECONDS = 600
REFRESH_SECONDS = 60
REFRESH_TIMEOUT_SECONDS = 5

REFRESH_SQL = """SELECT database || '.' || name AS table,
    coalesce(total_rows, 0) AS rows,
    coalesce(total_bytes, 0) AS bytes,
    coalesce(active_parts, 0) AS parts,
    (SELECT toUnixTimestamp(maxOrNull(last_flow)) FROM heavyflow.exporter_hourly) AS newest
FROM system.tables
WHERE (database = 'default' AND name = 'flows')
   OR (database = 'heavyflow' AND engine LIKE '%MergeTree%')
ORDER BY table"""


def _fmt(value: float) -> str:
    if value == 0:
        return "0"
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def _label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _clean_commit(value: str) -> str:
    value = value.strip()
    return value if re.fullmatch(r"[0-9A-Za-z._-]{1,64}", value) else "unknown"


class _Histogram:
    """Cumulative Prometheus histogram for one label set."""

    def __init__(self, buckets: tuple[float, ...]) -> None:
        self.buckets = buckets
        self.counts = [0] * (len(buckets) + 1)
        self.total = 0.0

    def observe(self, value: float) -> None:
        value = max(0.0, value)
        for i, bound in enumerate(self.buckets):
            if value <= bound:
                self.counts[i] += 1
        self.counts[-1] += 1
        self.total += value


class _WindowMax:
    """Highest value in the last WINDOW_SECONDS, kept in 10-second buckets."""

    def __init__(self) -> None:
        self._buckets: deque[tuple[int, float, float]] = deque()

    def add(self, value: float, now: float) -> None:
        value = max(0.0, value)
        slot = int(now // 10)
        self._prune(now)
        if self._buckets and self._buckets[-1][0] == slot:
            if value >= self._buckets[-1][1]:
                self._buckets[-1] = (slot, value, now)
        else:
            self._buckets.append((slot, value, now))

    def value(self, now: float) -> float:
        self._prune(now)
        return max((v for _, v, _ in self._buckets), default=0.0)

    def _prune(self, now: float) -> None:
        cutoff = now - WINDOW_SECONDS
        while self._buckets and self._buckets[0][2] < cutoff:
            self._buckets.popleft()


class Metrics:
    """In-memory counters, gauges and histograms. Thread-safe; render() never queries ClickHouse."""

    def __init__(self, commit: str | None = None) -> None:
        self._lock = threading.Lock()
        self._commit = _clean_commit(os.environ.get("HEAVY_FLOW_COMMIT", "unknown") if commit is None else commit)
        self._questions = {key: _Histogram(QUESTION_BUCKETS) for key in ASKED}
        self._slowest: dict[tuple[str, str], _WindowMax] = {}
        self._rows_read = dict.fromkeys(ASKED, 0)
        self._memory_max: dict[str, _WindowMax] = {}
        self._failures: dict[str, int] = {code: 0 for code in FAILURE_CODES}
        self._slot_wait_seconds = 0.0
        self._slot_wait_count = 0
        self._pages = {(view, device): _Histogram(PAGE_BUCKETS) for view in PAGE_VIEWS for device in DEVICES}
        self._tables: dict[str, tuple[int, int, int]] = {}
        self._newest_flow: int | None = None
        self._refresh_timestamp = 0
        self._refresh_ok = 0

    def record_question(self, view: str, source: str, seconds: float, rows_read: int, peak_memory_bytes: int) -> None:
        if view not in VIEWS or source not in SOURCES:
            return
        now = time.monotonic()
        key = (view, source)
        with self._lock:
            hist = self._questions.get(key)
            if hist is None:
                hist = self._questions[key] = _Histogram(QUESTION_BUCKETS)
            hist.observe(seconds)
            slow = self._slowest.get(key)
            if slow is None:
                slow = self._slowest[key] = _WindowMax()
            slow.add(seconds, now)
            self._rows_read[key] = self._rows_read.get(key, 0) + max(0, rows_read)
            mem = self._memory_max.get(source)
            if mem is None:
                mem = self._memory_max[source] = _WindowMax()
            mem.add(float(max(0, peak_memory_bytes)), now)

    def record_failure(self, code: str) -> None:
        bucket = code if code in self._failures else "other"
        with self._lock:
            self._failures[bucket] += 1

    def record_slot_wait(self, seconds: float) -> None:
        with self._lock:
            self._slot_wait_seconds += max(0.0, seconds)
            self._slot_wait_count += 1

    def record_page(self, view: str, device: str, milliseconds: int) -> None:
        if view not in PAGE_VIEWS or device not in DEVICES:
            return
        key = (view, device)
        with self._lock:
            hist = self._pages.get(key)
            if hist is None:
                hist = self._pages[key] = _Histogram(PAGE_BUCKETS)
            hist.observe(milliseconds / 1000.0)

    def record_snapshot(self, tables: dict[str, tuple[int, int, int]], newest_flow: int) -> None:
        clean = {
            name: (max(0, rows), max(0, size), max(0, parts))
            for name, (rows, size, parts) in tables.items()
            if re.fullmatch(r"[a-z0-9_.]{1,100}", name)
        }
        with self._lock:
            self._tables = clean
            self._newest_flow = max(0, newest_flow)
            self._refresh_timestamp = int(time.time())
            self._refresh_ok = 1

    def record_refresh_failed(self) -> None:
        with self._lock:
            self._refresh_ok = 0

    def render(self) -> str:
        """Prometheus text exposition format (0.0.4)."""
        now = time.monotonic()
        lines: list[str] = []

        def header(name: str, kind: str, text: str) -> None:
            lines.append(f"# HELP {name} {text}")
            lines.append(f"# TYPE {name} {kind}")

        def histogram(name: str, text: str, series: dict[tuple[str, str], _Histogram], label_names: tuple[str, str]) -> None:
            header(name, "histogram", text)
            a_name, b_name = label_names
            for (a, b), hist in sorted(series.items()):
                prefix = f'{a_name}="{_label(a)}",{b_name}="{_label(b)}"'
                for bound, count in zip(hist.buckets, hist.counts):
                    lines.append(f'{name}_bucket{{{prefix},le="{bound:g}"}} {count}')
                lines.append(f'{name}_bucket{{{prefix},le="+Inf"}} {hist.counts[-1]}')
                lines.append(f"{name}_sum{{{prefix}}} {_fmt(hist.total)}")
                lines.append(f"{name}_count{{{prefix}}} {hist.counts[-1]}")

        with self._lock:
            histogram("heavyflow_question_seconds", "Question duration in seconds.", self._questions, ("view", "source"))

            header("heavyflow_question_slowest_seconds", "gauge", "Slowest question in the last 10 minutes, in seconds.")
            for (view, source), window in sorted(self._slowest.items()):
                lines.append(f'heavyflow_question_slowest_seconds{{view="{view}",source="{source}"}} {_fmt(window.value(now))}')

            header("heavyflow_question_rows_read_total", "counter", "ClickHouse rows read by questions.")
            for (view, source), total in sorted(self._rows_read.items()):
                lines.append(f'heavyflow_question_rows_read_total{{view="{view}",source="{source}"}} {total}')

            header("heavyflow_question_memory_bytes_max", "gauge", "Highest query peak memory in the last 10 minutes, in bytes.")
            for source, window in sorted(self._memory_max.items()):
                lines.append(f'heavyflow_question_memory_bytes_max{{source="{source}"}} {round(window.value(now))}')

            header("heavyflow_question_failures_total", "counter", "Questions that were refused or failed.")
            for code in FAILURE_CODES:
                lines.append(f'heavyflow_question_failures_total{{code="{code}"}} {self._failures[code]}')

            header("heavyflow_slot_wait_seconds_total", "counter", "Seconds questions spent waiting for a ClickHouse slot.")
            lines.append(f"heavyflow_slot_wait_seconds_total {_fmt(self._slot_wait_seconds)}")

            header("heavyflow_slot_wait_count", "counter", "Times a question had to wait for a ClickHouse slot.")
            lines.append(f"heavyflow_slot_wait_count {self._slot_wait_count}")

            histogram("heavyflow_page_seconds", "Page load time as felt by the browser, in seconds.", self._pages, ("view", "device"))

            header("heavyflow_table_rows", "gauge", "Rows stored in each ClickHouse table.")
            for table, (rows, _, _) in sorted(self._tables.items()):
                lines.append(f'heavyflow_table_rows{{table="{table}"}} {rows}')

            header("heavyflow_table_bytes", "gauge", "Bytes on disk for each ClickHouse table.")
            for table, (_, size, _) in sorted(self._tables.items()):
                lines.append(f'heavyflow_table_bytes{{table="{table}"}} {size}')

            header("heavyflow_table_parts", "gauge", "Active parts in each ClickHouse table.")
            for table, (_, _, parts) in sorted(self._tables.items()):
                lines.append(f'heavyflow_table_parts{{table="{table}"}} {parts}')

            header("heavyflow_newest_flow_timestamp_seconds", "gauge", "Unix timestamp of the newest recorded flow.")
            if self._newest_flow is not None:
                lines.append(f"heavyflow_newest_flow_timestamp_seconds {self._newest_flow}")

            header("heavyflow_refresh_ok", "gauge", "1 if the last background table refresh succeeded, 0 if stale.")
            lines.append(f"heavyflow_refresh_ok {self._refresh_ok}")

            header("heavyflow_refresh_timestamp_seconds", "gauge", "Unix timestamp of the last successful background table refresh.")
            lines.append(f"heavyflow_refresh_timestamp_seconds {self._refresh_timestamp}")

            header("heavyflow_build_info", "gauge", "Build commit of the running app.")
            lines.append(f'heavyflow_build_info{{commit="{_label(self._commit)}"}} 1')

        return "\n".join(lines) + "\n"


async def refresh_once(db: ClickHouse, metrics: Metrics) -> bool:
    """Refreshes table sizes and newest flow once. Never raises on ClickHouse errors."""
    from app.clickhouse import TICKET, Ticket

    token = TICKET.set(Ticket("_metrics", internal=True))
    try:
        rows = await db.rows(REFRESH_SQL, within=REFRESH_TIMEOUT_SECONDS)
        if not rows:
            metrics.record_refresh_failed()
            return False
        tables = {r["table"]: (int(r["rows"]), int(r["bytes"]), int(r["parts"])) for r in rows}
        newest = int(rows[0]["newest"]) if rows[0]["newest"] is not None else 0
        metrics.record_snapshot(tables, newest)
        return True
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("Metrics refresh failed: %s", exc)
        metrics.record_refresh_failed()
        return False
    finally:
        TICKET.reset(token)


async def refresh_loop(db: ClickHouse, metrics: Metrics, interval: float = REFRESH_SECONDS) -> None:
    """Refreshes ClickHouse table metrics at most once every `interval` seconds."""
    while True:
        await refresh_once(db, metrics)
        await asyncio.sleep(interval)


class _HTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 16


class MetricsServer:
    """Plain HTTP server that serves only GET /metrics on its own port."""

    def __init__(self, port: int, metrics: Metrics, host: str = "0.0.0.0") -> None:
        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            error_content_type = "text/plain; charset=utf-8"
            error_message_format = "%(code)d %(message)s\n"

            def setup(self) -> None:
                super().setup()
                self.request.settimeout(5)

            def send_response(self, code: int, message: str | None = None) -> None:
                self.send_response_only(code, message)
                self.send_header("Date", self.date_time_string())

            def _reply(self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None) -> None:
                self.close_connection = True
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Connection", "close")
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if urlsplit(self.path).path != "/metrics":
                    self._reply(404, b"not found\n", "text/plain; charset=utf-8")
                    return
                self._reply(200, metrics.render().encode("utf-8"), PROMETHEUS_TYPE)

            def _method_not_allowed(self) -> None:
                self._reply(405, b"method not allowed\n", "text/plain; charset=utf-8", {"Allow": "GET"})

            do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _method_not_allowed

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self._server = _HTTPServer((host, port), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.1}, name="metrics", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)
