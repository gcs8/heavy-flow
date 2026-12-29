"""A real ClickHouse with a few days of synthetic flows, and holes where collection failed.

CLICKHOUSE=/path/to/clickhouse python -m pytest
"""

from __future__ import annotations

import hashlib
import http.server
import json
import logging
import os
import socket
import subprocess
import threading
import time
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import explore, overview, period, status
from app.config import Settings
from app.main import create_app

logging.getLogger("httpx2").setLevel(logging.WARNING)
ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


NATIVE_PORT, HTTP_PORT = free_port(), free_port()  # so that several checkouts can be tested at once
URL = f"http://127.0.0.1:{HTTP_PORT}"
PASSWORD = "synthetic-'only"
DAYS = 4
# The data ends with the last full hour, so the time of day makes no difference to a test.
END = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
FIRST = END - timedelta(days=DAYS)
GAP = (FIRST + timedelta(days=1, hours=2), FIRST + timedelta(days=1, hours=5))  # no exporter
SILENT_FROM = END - timedelta(hours=10, minutes=8)  # switch-b stops at 52 minutes past the hour
NASTY = "it's \\ \"x\" {p0:String} 雪"

HOSTS = {
    "networks": {
        "storage": {"behind": "switch", "routed_by": "switch", "cidrs": ["10.200.4.0/24"]},
        "docker": {"behind": "switch", "routed_by": "switch"},
        "guest": {"behind": "gateway", "routed_by": "gateway", "cidrs": ["10.200.9.0/24"]},
        "lonely": {"behind": "gateway", "routed_by": "gateway", "cidrs": ["10.99.0.0/24"]},
    },
    "hosts": [
        {"name": "nas", "kind": "File storage", "addresses": ["10.200.4.17", "10.200.0.17"], "network": "storage"},
        {"name": "plex", "addresses": ["10.200.1.60"]},
        {"name": "lost-phone", "addresses": ["10.99.0.7"], "network": "lonely"},
    ],
    "exporters": {"192.0.2.2": {"name": "Switch A"}, "192.0.2.3": {"name": "Switch B"}, "192.0.2.1": {"name": "Gateway", "exports": False}},
}


def iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class Clock:
    """What the API takes for now. Fixed, so that no test depends on the minute it runs at."""

    now = END + timedelta(minutes=30)


@pytest.fixture(scope="session", autouse=True)
def fixed_clock() -> Iterator[None]:
    async def load_facts(db: Any) -> period.Facts:
        return replace(await period.load_facts(db), now=Clock.now)

    with pytest.MonkeyPatch.context() as patch:
        for module in (explore, overview, status):
            patch.setattr(module, "load_facts", load_facts)
        yield


@pytest.fixture(scope="session")
def clickhouse(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Callable[..., str]]:
    binary = os.environ.get("CLICKHOUSE")
    if not binary:
        pytest.fail("set CLICKHOUSE to a ClickHouse 26.8 binary")
    binary = str(Path(binary).resolve())
    work = tmp_path_factory.mktemp("clickhouse")
    config = (ROOT / "dev/clickhouse.xml").read_text()
    assert "19000" in config and "18123" in config
    (work / "clickhouse.xml").write_text(config.replace("19000", str(NATIVE_PORT)).replace("18123", str(HTTP_PORT)))

    def run(sql: str, **params: Any) -> str:
        command = [binary, "client", "--port", str(NATIVE_PORT), *(f"--param_{k}={v}" for k, v in params.items())]
        done = subprocess.run(command, input=sql, capture_output=True, text=True, check=False)
        assert done.returncode == 0, done.stderr[-2000:]
        return done.stdout

    with open(work / "server.log", "w") as log:
        server = subprocess.Popen([binary, "server", "--config-file=clickhouse.xml"], cwd=work, stdout=log, stderr=log)
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(f"{URL}/ping", timeout=1).close()
                break
            except OSError:
                assert server.poll() is None, (work / "server.log").read_text()[-2000:]
                time.sleep(0.5)
        yield run
    finally:
        server.terminate()
        server.wait(30)


@pytest.fixture(scope="session")
def flows(clickhouse: Callable[..., str]) -> Callable[..., str]:
    """Synthetic days, like dev/prove.sh, minus the hours that nobody recorded."""
    for name in ("dev/flows.sql", "sql/rollup.sql"):
        clickhouse((ROOT / name).read_text())
    clickhouse(clickhouse((ROOT / "sql/classified.sql").read_text()))
    for _ in range(2):  # the second run must keep the account working
        clickhouse((ROOT / "sql/reader.sql").read_text(), password_sha256=hashlib.sha256(PASSWORD.encode()).hexdigest())
    clickhouse("SYSTEM STOP TTL MERGES; SET allow_suspicious_low_cardinality_types = 1; CREATE TABLE default.stage AS default.flows")
    synth = (ROOT / "dev/synth.sql").read_text()
    for day in range(DAYS + 1):
        clickhouse(synth, day=(FIRST + timedelta(days=day)).date(), switch=5000, gateway=1000, peers=500, db="default", table="stage")
    # Every switch sends something in the first and the last minute of every hour. The gateway's times depend on
    # the hour of the run, so its last two minutes are left out below: it must be quiet 9 minutes after END.
    clickhouse(f"""INSERT INTO default.stage (TimeReceived, SamplingRate, ExporterAddress, ExporterRole, SrcAddr, SrcNetName, DstAddr, DstNetName, EType, Proto, Bytes, Packets)
        SELECT toDateTime({FIRST.timestamp():.0f}) + intDiv(number, 4) * 3600 + if(number % 2, 30, 3570), 4096, toIPv6(if(number % 4 < 2, '192.0.2.2', '192.0.2.3')), 'switch',
            toIPv6('10.200.0.5'), 'servers', toIPv6('10.200.0.6'), 'servers', 2048, 1, 64, 1 FROM numbers({DAYS * 24 * 4})""")
    clickhouse(f"""INSERT INTO default.flows SELECT * FROM default.stage
        WHERE TimeReceived >= toDateTime({FIRST.timestamp():.0f}) AND TimeReceived < toDateTime({END.timestamp():.0f})
          AND NOT (TimeReceived >= toDateTime({GAP[0].timestamp():.0f}) AND TimeReceived < toDateTime({GAP[1].timestamp():.0f}))
          AND NOT (ExporterAddress = toIPv6('192.0.2.3') AND TimeReceived >= toDateTime({SILENT_FROM.timestamp():.0f}))
          AND NOT (ExporterAddress = toIPv6('192.0.2.1') AND TimeReceived >= toDateTime({END.timestamp():.0f}) - 120)""")
    # Cases that the synthetic days do not have, in the seventh hour.
    rows = [
        # source, network, port, destination, network, port, protocol
        ("10.200.4.17", "storage", 445, "10.200.1.60", "docker", 50100, 6),
        ("10.200.4.17", "storage", 445, "10.200.0.17", "servers", 50101, 6),   # one host, two addresses
        ("10.200.0.17", "servers", 50102, "10.200.1.60", "docker", 445, 6),
        ("10.200.1.60", "docker", 50103, "198.51.100.41", "", 443, 17),
        ("198.51.100.41", "", 443, "10.200.1.60", "docker", 50103, 17),
        ("10.200.1.60", "docker", 0, "10.200.4.17", "storage", 2048, 1),
        ("10.200.1.60", "docker", 40000, "10.200.4.17", "storage", 50000, 17),
        ("10.200.1.61", "docker", 51000, "10.200.1.62", "docker", 30080, 6),   # a port without a name
        ("10.200.0.17", "servers", 445, "10.200.1.60", "docker", 50100, 6),    # the same conversation over the second address
        ("10.200.1.61", "docker", 51000, "10.200.8.99", "cameras", 554, 6),    # an address that only receives
        ("10.200.9.5", "guest", 51000, "10.200.1.60", "docker", 443, 6),
        ("10.200.1.60", "docker", 50104, "198.51.100.42", "", 443, 6),
        ("10.200.1.60", "docker", 50105, "198.51.100.43", "", 443, 6),
        ("10.77.0.14", NASTY, 51000, "10.200.1.60", "docker", 53, 17),
        ("::", "", 0, "ff02::1", "", 0, 58),                                   # "::" that is not the internet
    ]
    at = int((FIRST + timedelta(hours=6)).timestamp())
    provider = {"198.51.100.42": 1002, "198.51.100.43": 1003}
    lines = [json.dumps({
        "TimeReceived": at, "SamplingRate": 4096, "ExporterAddress": "192.0.2.2", "ExporterRole": "switch", "SrcAddr": src, "SrcNetName": src_net, "SrcPort": sport,
        "DstAddr": dst, "DstNetName": dst_net, "DstPort": dport, "Proto": proto, "EType": 0x0800, "SrcAS": 64500, "DstAS": provider.get(dst, 64500), "Bytes": 1000 + n, "Packets": 1,
    }) for src, src_net, sport, dst, dst_net, dport, proto in rows for n in range(3)]
    clickhouse("INSERT INTO default.flows FORMAT JSONEachRow\n" + "\n".join(lines))
    return clickhouse


class Names(http.server.BaseHTTPRequestHandler):
    """Akvorado's orchestrator: the list that ClickHouse loads provider names from."""

    csv = 'asn,name\n1001,Google LLC\n1002,"O\'Brien ""Cloud"", Inc."\n64500,Exämple Nët 雪\n65010,Never Seen Networks\n'
    working = True

    def do_GET(self) -> None:
        data = self.csv.encode()
        self.send_response(200 if self.working else 503)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_: Any) -> None:
        pass


PROVIDERS = {1001: "Google LLC", 1002: 'O\'Brien "Cloud", Inc.', 64500: "Exämple Nët 雪"}


@pytest.fixture(scope="session")
def dictionary(flows: Callable[..., str]) -> Callable[[], None]:
    """Creates provider names just as Akvorado 3 does (createDictionary in its migrations_helpers.go)."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Names)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def create() -> None:
        for name in ("asns", "protocols"):  # the account may read only the first
            flows(f"""CREATE OR REPLACE DICTIONARY default.{name} (`asn` UInt32 INJECTIVE, `name` String) PRIMARY KEY asn
                SOURCE(HTTP(URL 'http://127.0.0.1:{server.server_port}/api/v0/orchestrator/clickhouse/asns.csv' FORMAT 'CSVWithNames'))
                LIFETIME(MIN 0 MAX 3600) LAYOUT(HASHED()) SETTINGS(format_csv_allow_single_quotes = 0)""")

    # The server keeps answering until the end: ClickHouse does not stop while it waits for a dictionary.
    create()
    return create


@pytest.fixture(scope="session")
def host_file(tmp_path_factory: pytest.TempPathFactory) -> str:
    path = tmp_path_factory.mktemp("hosts") / "hosts.json"
    path.write_text(json.dumps(HOSTS))
    return str(path)


@pytest.fixture(scope="session")
def settings(flows: Callable[..., str], dictionary: Callable[[], None], host_file: str) -> Settings:
    """As in production: the read-only account, and default limits."""
    return Settings(clickhouse_url=URL, clickhouse_password=PASSWORD, hosts_file=host_file)


class Client:
    def __init__(self, settings: Settings) -> None:
        self.http = TestClient(create_app(settings), raise_server_exceptions=False)

    def raw(self, path: str, **params: Any) -> SimpleNamespace:
        """`start` and `end` stand for from and to, which are the whole data set by default."""
        if "last" not in params and "suggest" not in path:
            params = {"start": FIRST, "end": END} | params
        sent = {{"start": "from", "end": "to"}.get(k, k): iso(v) if isinstance(v, datetime) else v for k, v in params.items()}
        response = self.http.get(path, params=sent)
        return SimpleNamespace(code=response.status_code, body=response.json())

    def get(self, path: str, **params: Any) -> dict[str, Any]:
        answer = self.raw(path, **params)
        assert answer.code == 200, answer.body
        return answer.body


@pytest.fixture(scope="session")
def client(settings: Settings) -> Iterator[Client]:
    made = Client(settings)
    with made.http:
        yield made


@pytest.fixture
def other_client() -> Iterator[Callable[[Settings], Client]]:
    opened = []

    def make(changed: Settings) -> Client:
        made = Client(changed)
        made.http.__enter__()
        opened.append(made)
        return made

    yield make
    for made in opened:
        made.http.__exit__(None, None, None)
