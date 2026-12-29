"""The real page in a real browser, over the real API and ClickHouse, with synthetic flows only.

CLICKHOUSE=/path/to/clickhouse python -m pytest tests_ui

Chromium comes from `python -m playwright install chromium-headless-shell`.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
import uvicorn
from playwright.sync_api import Browser, Page, sync_playwright

from app import explore, overview, period, status, store
from app.config import Settings
from app.main import create_app
from tests.conftest import PASSWORD, ROOT, URL, clickhouse, dictionary, free_port  # noqa: F401

NASTY = "<img src=x onerror=alert(1)>"  # a network that somebody named badly
HOUR = timedelta(hours=1)
HOSTS: dict[str, Any] = {
    "networks": {
        **{name: {"behind": "switch", "routed_by": "switch"} for name in ("storage", "servers", "docker", "vmotion", "lab", "guests")},
        "guest": {"behind": "gateway", "routed_by": "gateway", "cidrs": ["10.200.9.0/24"]},
        "lonely": {"behind": "gateway", "routed_by": "gateway", "cidrs": ["10.99.0.0/24"]},
    },
    "hosts": [
        {"name": "test-nas", "kind": "File storage", "addresses": ["10.200.4.17", "10.200.0.17"], "network": "storage"},
        {"name": "test-san", "kind": "Block storage", "addresses": ["10.200.4.18"], "network": "storage"},
        {"name": "test-media", "kind": "Media server", "addresses": ["10.200.1.60"], "network": "docker"},
        {"name": "test-phone", "kind": "Phone", "addresses": ["10.99.0.7"], "network": "lonely"},
        {"name": NASTY, "addresses": ["10.200.4.14"], "network": "storage"},
    ],
    "exporters": {"192.0.2.2": {"name": "Test Switch A"}, "192.0.2.3": {"name": "Test Switch B"}, "192.0.2.1": {"name": "Test gateway", "exports": False}},
}


class Clock:
    """Fixed time for synthetic flows, the API and the browser, so any wall time gives the same result."""

    now = datetime.fromisoformat(os.environ.get("HEAVY_FLOW_TEST_NOW", "2026-06-15T20:30:00+00:00")).astimezone(timezone.utc)


def last_hour() -> datetime:
    return Clock.now.replace(minute=0, second=0, microsecond=0)


@pytest.fixture(scope="session", autouse=True)
def fixed_clock() -> Iterator[None]:
    async def load_facts(db: Any) -> period.Facts:
        return replace(await period.load_facts(db), now=Clock.now)

    with pytest.MonkeyPatch.context() as patch:
        for module in (explore, overview, status):
            patch.setattr(module, "load_facts", load_facts)
        yield


@dataclass
class Flows:
    """Loads one of these histories, each ending now.

    fresh: one switch, since 8 minutes past this hour.
    young: one switch, since 4 hours and 24 minutes.
    empty: nothing was ever recorded.
    days:  two switches for 9 days, one silent for the last hours, and 3 hours in which nothing was recorded.
    long:  the same, plus 88 days of older history in the rollup.
    """

    run: Callable[..., str]
    kind: str = ""
    start: datetime = field(default_factory=last_hour)
    silent_from: datetime = field(default_factory=last_hour)
    gap: tuple[datetime, datetime] = field(default_factory=lambda: (last_hour(), last_hour()))

    def __call__(self, sql: str, **params: Any) -> str:
        """The `dictionary` of the API tests takes this for its own `flows`."""
        return self.run(sql, **params)

    def load(self, kind: str) -> None:
        if kind == self.kind:
            return
        if not (self.kind == "days" and kind == "long"):
            self._fill(kind)
        if kind == "long":
            now = f"toDateTime({Clock.now.timestamp():.0f})"
            week, copies = f"hour >= {now} - INTERVAL {24 * 9} HOUR AND hour < {now} - INTERVAL 1 DAY", []
            for days in range(8, 89, 8):
                for table, moments in (("endpoint_hourly", ("hour",)), ("zone_hourly", ("hour",)), ("exporter_hourly", ("hour", "first_flow", "last_flow"))):
                    moved = ", ".join(f"{name} - toIntervalDay({days}) AS {name}" for name in moments)
                    copies.append(f"INSERT INTO heavyflow.{table} SELECT * REPLACE ({moved}) FROM (SELECT * FROM heavyflow.{table} WHERE {week})")
            self.run("; ".join(copies))
        self.kind = kind

    def _fill(self, kind: str) -> None:
        now, end = Clock.now, last_hour()
        # One client for all statements: starting it costs more than most of them.
        sql = [f"TRUNCATE TABLE {table}" for table in ("default.flows", "default.stage", "heavyflow.endpoint_hourly", "heavyflow.zone_hourly", "heavyflow.exporter_hourly", "heavyflow.flows_counted")]
        if kind == "empty":
            self.run("; ".join(sql))
            return
        self.start = end - timedelta(hours=5, minutes=-36) if kind == "young" else end + timedelta(minutes=8) if kind == "fresh" else end - timedelta(days=9)
        self.silent_from = end - timedelta(hours=3, minutes=8)
        self.gap = (end - 30 * HOUR, end - 27 * HOUR)
        day = self.start.date()
        while day <= now.date():
            sql += [f"SET param_day = '{day}'", (ROOT / "dev/synth.sql").read_text().rstrip().removesuffix(";")]
            day += timedelta(days=1)
        stamp = lambda moment: f"toDateTime({moment.timestamp():.0f})"  # noqa: E731
        kept = [f"TimeReceived >= {stamp(self.start)}", f"TimeReceived < {stamp(now)}"]
        if kind in ("young", "fresh"):
            kept.append("ExporterAddress = toIPv6('192.0.2.3')")
        else:
            kept += [f"NOT (TimeReceived >= {stamp(self.gap[0])} AND TimeReceived < {stamp(self.gap[1])})",
                     f"NOT (ExporterAddress = toIPv6('192.0.2.3') AND TimeReceived >= {stamp(self.silent_from)})"]
        sql.append(f"INSERT INTO default.flows SELECT * FROM default.stage WHERE {' AND '.join(kept)}")
        self.run(";\n".join(sql), switch=5000, gateway=0, peers=300, db="default", table="stage")
        if kind == "fresh":
            return
        rows = [
            ("10.77.0.14", NASTY, 51000, "10.200.1.60", "docker", 53, 17), ("10.200.9.5", "guest", 51000, "10.200.1.60", "docker", 443, 6),
            ("10.200.1.60", "docker", 50103, "198.51.100.41", "", 443, 17), ("198.51.100.41", "", 443, "10.200.1.60", "docker", 50103, 17),
            ("10.200.4.17", "storage", 445, "10.200.1.60", "docker", 50100, 6),
        ]
        lines = [json.dumps({
            "TimeReceived": int((end - 2 * HOUR).timestamp()) + n, "SamplingRate": 4096, "ExporterAddress": "192.0.2.3" if kind == "young" else "192.0.2.2", "ExporterRole": "switch",
            "SrcAddr": a, "SrcNetName": a_net, "SrcPort": a_port, "DstAddr": b, "DstNetName": b_net, "DstPort": b_port, "Proto": proto, "EType": 0x0800,
            "SrcAS": 64500, "DstAS": 64500, "Bytes": 900 + n, "Packets": 1,
        }) for a, a_net, a_port, b, b_net, b_port, proto in rows for n in range(5)]
        self.run("INSERT INTO default.flows FORMAT JSONEachRow\n" + "\n".join(lines))


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Tests that need the same history run together, because loading one takes seconds."""
    order = ("days", "long", "empty", "young", "fresh")
    items.sort(key=lambda item: next((order.index(name) for name in re.findall(r'flows\.load\("(\w+)"\)', inspect.getsource(item.function))), 0))


@pytest.fixture(scope="session")
def flows(clickhouse: Callable[..., str]) -> Flows:  # noqa: F811
    for name in ("dev/flows.sql", "sql/rollup.sql"):
        clickhouse((ROOT / name).read_text())
    clickhouse(clickhouse((ROOT / "sql/classified.sql").read_text()))
    clickhouse((ROOT / "sql/reader.sql").read_text(), password_sha256=hashlib.sha256(PASSWORD.encode()).hexdigest())
    clickhouse("SET allow_suspicious_low_cardinality_types = 1; CREATE TABLE default.stage AS default.flows")
    # In production Akvorado sets this.
    clickhouse("ALTER TABLE default.flows MODIFY TTL TimeReceived + toIntervalHour(720)")
    clickhouse("SYSTEM STOP TTL MERGES")
    return Flows(clickhouse)


class Site:
    """The app as in production, with switches to make it slow or break one path."""

    def __init__(self, settings: Settings, port: int = 0) -> None:
        self.slow: dict[str, float] = {}  # path prefix: seconds
        self.broken: dict[str, tuple[int, str]] = {}  # path prefix: status and body
        self.asked: list[str] = []
        app = create_app(settings)

        async def switched(scope: Any, receive: Any, send: Any) -> None:
            path = scope.get("path", "")
            if path.startswith("/api/"):
                self.asked.append(f"{path}?{scope['query_string'].decode()}")
                for prefix, seconds in list(self.slow.items()):
                    if path.startswith(prefix):
                        await asyncio.sleep(seconds)
                for prefix, (status, body) in list(self.broken.items()):
                    if path.startswith(prefix):
                        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"text/html")]})
                        return await send({"type": "http.response.body", "body": body.encode()})
            await app(scope, receive, send)

        self.server = uvicorn.Server(uvicorn.Config(switched, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        while not self.server.started:
            assert self.thread.is_alive(), "the app did not start"
            time.sleep(0.02)
        self.url = f"http://127.0.0.1:{self.server.servers[0].sockets[0].getsockname()[1]}"

    def api(self, path: str, **params: Any) -> dict[str, Any]:
        """The API's own answer, to hold against the screen. `start` and `end` stand for from and to."""
        sent = {{"start": "from", "end": "to"}.get(k, k): v for k, v in params.items()}
        with urllib.request.urlopen(f"{self.url}{path}?{urllib.parse.urlencode(sent, doseq=True)}", timeout=60) as response:
            return json.load(response)

    def close(self) -> None:
        self.server.should_exit = True
        self.thread.join(10)


@pytest.fixture(scope="session")
def settings(flows: Flows, dictionary: Callable[[], None], tmp_path_factory: pytest.TempPathFactory) -> Settings:  # noqa: F811
    path = tmp_path_factory.mktemp("hosts") / "hosts.json"
    path.write_text(json.dumps(HOSTS))
    return Settings(clickhouse_url=URL, clickhouse_password=PASSWORD, hosts_file=str(path))


@pytest.fixture(scope="session")
def shared_site(settings: Settings) -> Iterator[Site]:
    site = Site(settings)
    yield site
    site.close()


@pytest.fixture
def site(shared_site: Site) -> Site:
    shared_site.slow, shared_site.broken = {}, {}
    shared_site.asked.clear()
    return shared_site


@pytest.fixture(scope="session")
def nameless_site(settings: Settings) -> Iterator[Site]:
    """Without a host file: how it starts in production."""
    site = Site(replace(settings, hosts_file=""))
    yield site
    site.close()


@pytest.fixture(scope="session")
def dead_site(settings: Settings) -> Iterator[Site]:
    """An app whose ClickHouse is gone."""
    site = Site(replace(settings, clickhouse_url="http://127.0.0.1:9"))
    yield site
    site.close()


class Worker:
    """Stand in for the collector, not its HTTP routes or durable queue."""

    def __init__(self) -> None:
        self.store = store.Store(os.environ["HEAVY_FLOW_STATE_DIR"])

    def report(self, snapshot: dict[str, Any]) -> None:
        with self.store.transaction() as db:
            db.execute("UPDATE worker SET updated=unixepoch(),snapshot=?", (json.dumps(snapshot),))

    @property
    def jobs(self) -> list[dict[str, Any]]:
        with self.store.transaction(write=False) as db:
            rows = db.execute("SELECT * FROM jobs WHERE kind!='apply' ORDER BY id")
            return [dict(row) | {"args": json.loads(row["args"])} for row in rows]

    def fail(self, index: int, message: str, state: str = "failed") -> None:
        number = self.jobs[index]["id"]
        with self.store.transaction() as db:
            db.execute("UPDATE jobs SET state=?,error=? WHERE id=?", (state, message, number))


@dataclass
class Managed:
    """An install of its own with a real settings store. `code` is its setup code."""

    site: Site
    worker: Worker
    code: str
    admin: tuple[str, str] = ("nora", "a synthetic pass phrase")

    @property
    def home(self) -> str:
        """The same install under a name at home. Unlike 127.0.0.1, plain HTTP there is no secure context for a browser."""
        return self.site.url.replace("127.0.0.1", "heavy-flow.lan")

    def send(self, method: str, path: str, data: Any = None, who: Any = None) -> Any:
        """What another browser does. `who` is None for the admin, or its login and password."""
        jar = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())

        def ask(method: str, path: str, data: Any = None, csrf: str = "") -> Any:
            request = urllib.request.Request(self.site.url + path, method=method, data=None if data is None else json.dumps(data).encode(),
                                             headers={"Origin": self.site.url, "X-CSRF-Token": csrf, "Content-Type": "application/json"})
            with jar.open(request, timeout=30) as response:
                return json.loads(response.read() or b"null")

        start = ask("GET", "/api/session")
        login, password = who or self.admin
        if start["setup"]:
            now = ask("POST", "/api/session/setup", {"code": self.code, "login": login, "password": password}, start["csrf"])
        else:
            now = ask("POST", "/api/session/login", {"login": login, "password": password}, start["csrf"])
        return ask(method, path, data, now["csrf"])

    def save(self, **changes: Any) -> dict[str, Any]:
        """Saves settings. Two underscores stand for the dot in a path."""
        version = self.send("GET", "/api/admin/settings")["version"]
        saved: dict[str, Any] = self.send("PUT", "/api/admin/settings", {"version": version, "changes": {k.replace("__", "."): v for k, v in changes.items()}})
        return saved

    def value(self, path: str) -> Any:
        return self.send("GET", "/api/admin/settings")["settings"][path]["value"]


@pytest.fixture
def managed(settings: Settings, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Iterator[Managed]:
    class Fixed(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return Clock.now

    port = free_port()
    monkeypatch.setattr(store, "datetime", Fixed)  # rules start by the browser's clock
    monkeypatch.setenv("HEAVY_FLOW_STATE_DIR", str(tmp_path / "state"))
    site = Site(settings, port)
    yield Managed(site, Worker(), capsys.readouterr().out.split()[-1])
    site.close()


@pytest.fixture(scope="session")
def browser() -> Iterator[Browser]:
    logging.getLogger("asyncio").setLevel(logging.ERROR)
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch(args=["--host-resolver-rules=MAP heavy-flow.lan 127.0.0.1"])
        yield chromium
        chromium.close()


@pytest.fixture
def open_page(browser: Browser) -> Iterator[Callable[..., Page]]:
    """Opens pages that fail the test on any script error, refused policy or request to another site."""
    contexts, problems = [], []

    def make(url: str, width: int = 1440, height: int = 900, theme: str = "light", quiet: bool = False, ticking: bool = False, **options: Any) -> Page:
        context = browser.new_context(viewport={"width": width, "height": height}, color_scheme=theme, timezone_id="Asia/Tokyo", **options)
        contexts.append(context)
        context.set_default_timeout(15_000)
        (context.clock.set_system_time if ticking else context.clock.set_fixed_time)(Clock.now)
        page = context.new_page()
        home = urllib.parse.urlsplit(url).netloc
        page.on("pageerror", lambda error: problems.append(f"script error: {error}"))
        # A failed request is also logged; tests of failures ask for `quiet`.
        page.on("console", lambda message: message.type == "error" and not (quiet and "Failed to load resource" in message.text) and problems.append(f"console: {message.text}"))
        page.on("response", lambda answer: answer.status >= 400 and not quiet and problems.append(f"{answer.status} from {answer.url}"))  # the console leaves out the address
        page.on("request", lambda request: urllib.parse.urlsplit(request.url).netloc != home and problems.append(f"request to another site: {request.url}"))
        page.goto(url)
        return page

    yield make
    for context in contexts:
        context.close()
    assert not problems, problems


def received(page: Page, path: str, act: Callable[[], Any]) -> dict[str, Any]:
    """The answer that the page itself gets from the API when `act` is done. Spares asking slow questions twice."""
    with page.expect_response(lambda response: path in response.url) as got:
        act()
    answer: dict[str, Any] = got.value.json()
    return answer


def ready(page: Page) -> None:
    """The view has its answer, and the lists beside it have settled."""
    page.wait_for_timeout(50)  # a new address is handled a moment after it shows
    page.wait_for_selector("#view:not([aria-busy]) .deck, #view:not([aria-busy]) .state:not([data-state=loading])")
    page.wait_for_selector("#at:not([aria-busy])", state="attached")
