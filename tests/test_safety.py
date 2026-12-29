"""What the API refuses, and what it may do on ClickHouse."""

from __future__ import annotations

import asyncio
import http.client
import ipaddress
import json
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
import uvicorn

from app import clickhouse as clickhouse_module
from app.answer import together
from app.clickhouse import TICKET, ClickHouse, Ticket
from app.config import Settings
from app.errors import QueryFailed
from app.hosts import parse_host_file
from app.main import create_app
from app.query import NOT_INTERNET
from app.status import Api
from tests.conftest import END, FIRST, NASTY, PASSWORD, ROOT, URL, Client, free_port

HOSTILE = ["x' OR 1=1 -- `%27", "{p0:String}\\", "\\' UNION ALL SELECT 1 \"a/*", ");DROP TABLE default.flows $$雪"]


def test_user_text_never_reaches_the_sql(client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []
    run = ClickHouse._run
    monkeypatch.setattr(ClickHouse, "_run", lambda self, call, sql, *rest: sent.append(sql) or run(self, call, sql, *rest))
    marker = "zqx"
    for text in HOSTILE:
        for path, params in (
            ("/api/explore", {"a": f"network:{marker}{text}"}), ("/api/explore", {"b": f"-network:{marker}{text}"}), ("/api/overview", {"without": marker + text}),
            ("/api/overview", {"hosts_of": f"network:{marker}{text}"}), ("/api/talkers", {"of": f"network:{marker}{text}"}),
            ("/api/edges", {"a": f"network:{marker}{text}"}), ("/api/suggest", {"q": marker + text, "box": "any"}),
        ):
            assert client.raw(path, **params).code == 200, (path, params)
        for name in ("a", "service", "protocol", "exporter", "by", "unit", "direction", "source", "slot", "last", "limit", marker):
            answer = client.raw("/api/explore", **{name: marker + text})
            assert (answer.code, answer.body["status"]) == (422, "refused"), (name, text)
        for item in (f"ip:{marker}{text}", f"as:{text}", f"host:{text}", "ip:10.0.0.0/33", "ip:fe80::1%eth0", "ip:10.1", "network:a\nb", "network:", "x:y"):
            assert client.raw("/api/explore", a=item).code == 422, item
        assert client.raw(f"/api/hosts/{marker}").code == 404
    assert len(sent) > 40 and not any(marker in sql for sql in sent)
    # A network with every awkward character is still found, by its exact name.
    assert client.get("/api/explore", a=f"network:{NASTY}")["sampling"]["samples"] == 3


def test_filters_that_would_be_misread_are_refused(client: Client) -> None:
    for path, params, code in (
        ("/api/explore", {"form": "2026-01-01T00:00:00Z"}, "unknown_parameter"), ("/api/explore", {"by": ["a", "b"]}, "repeated_parameter"),
        ("/api/explore", {"last": "7d", "start": FIRST, "end": FIRST}, "bad_time"), ("/api/explore", {"start": "2026-12-01T00:30:00Z"}, "bad_time"),
        ("/api/explore", {"start": "2026-12-01T00:00:00"}, "bad_time"), ("/api/explore", {"start": FIRST + timedelta(days=99), "end": FIRST + timedelta(days=100)}, "not_over"),
        ("/api/explore", {"a": "ip:198.51.100.41", "source": "hourly"}, "needs_raw"), ("/api/edges", {"a": "ip:198.51.100.41"}, "needs_raw"),
        ("/api/explore", {"a": ["network:x"] * 65}, "too_many_items"), ("/api/explore", {"exporter": ["192.0.2.1", "192.0.2.2"]}, "not_counted"),
        ("/api/overview", {"hosts_of": "docker"}, "bad_item"), ("/api/overview", {"hosts_of": ["none", "network:docker"]}, "bad_item"),
        ("/api/overview", {"hosts": 0, "hosts_of": "none"}, "bad_parameter"),
    ):
        answer = client.raw(path, **params)
        assert (answer.code, answer.body["error"]["code"]) == (422, code), params


def test_expensive_questions_are_refused_unless_narrowed(client: Client) -> None:
    year = {"start": FIRST - timedelta(days=360)}
    for path, params in (
        ("/api/explore", {"by": "client_port"}), ("/api/explore", {"source": "raw", "a": "network:docker"}), ("/api/explore", {"source": "raw", "a": "ip:10.0.0.0/8"}),
        ("/api/explore", {"by": "pair", **year}), ("/api/explore", {"by": "peer", "a": "network:docker", **year}), ("/api/talkers", year), ("/api/edges", year),
        ("/api/overview", year), ("/api/explore", {"by": "pair", "a": "as:0", **year}), ("/api/explore", {"source": "raw", "a": ["as:0", "ip:10.200.4.17"]}),
        ("/api/explore", {"source": "raw", "a": "as:15169"}), ("/api/edges", {"a": "as:0", **year}), ("/api/talkers", {"of": "as:0", **year}),
    ):
        answer = client.raw(path, **params)
        assert (answer.code, answer.body["error"]["code"]) == (422, "too_broad"), (path, params)
    for path, params in (
        ("/api/explore", {"by": "client_port", "a": "ip:10.200.4.17"}), ("/api/explore", {"by": "client_port", "start": FIRST, "end": FIRST + timedelta(days=2)}),
        ("/api/explore", {"by": "pair", "b": "host:plex", **year}), ("/api/edges", {"a": "ip:10.200.4.0/24", **year}), ("/api/overview", {"hosts": 0, **year}),
    ):
        assert client.raw(path, **params).code == 200, (path, params)


def ask(settings: Settings, sql: str) -> list[dict[str, Any]]:
    db = ClickHouse(settings)
    try:
        return asyncio.run(db.rows(sql))
    finally:
        db.close()


def test_every_query_is_read_only_and_limited(settings: Settings) -> None:
    writes = ["INSERT INTO default.flows (Bytes) SELECT 1", "ALTER TABLE default.flows DELETE WHERE 1", "DROP VIEW heavyflow.flows_tap", "CREATE TABLE default.x (a Int8) ENGINE = Memory"]
    # Even an administrator's account cannot write through the API.
    for account in (settings, replace(settings, clickhouse_user="default", clickhouse_password="")):
        got = {row["name"]: row["value"] for row in ask(account, "SELECT name, value FROM system.settings")}
        assert (got["readonly"], got["max_execution_time"], got["max_memory_usage"], got["max_result_rows"]) == ("2", "30", "800000000", str(clickhouse_module.MAX_ROWS))
        assert account.clickhouse_user == "default" or got["max_threads"] == "2"
        for sql in writes:
            with pytest.raises(QueryFailed) as refused:
                ask(account, sql)
            assert refused.value.code == ("read_only" if account.clickhouse_user == "default" else "access_denied"), sql
    with pytest.raises(QueryFailed) as late:
        ask(replace(settings, max_seconds=1), "SELECT count() FROM numbers(100000000000) WHERE NOT ignore(sipHash64(number))")
    assert late.value.code == "timeout"
    with pytest.raises(QueryFailed) as large:
        ask(settings, "SELECT number FROM numbers(1000000)")
    assert large.value.code == "too_many_rows"
    with pytest.raises(QueryFailed) as hungry:
        ask(replace(settings, max_memory_bytes=50_000_000), "SELECT length(groupArray(number)) FROM numbers(20000000)")
    assert hungry.value.code == "too_much_memory"


def test_the_account_itself_is_read_only(settings: Settings, flows: Callable[..., str]) -> None:
    """Without the API in between."""
    import urllib.error
    import urllib.parse
    import urllib.request

    def direct(sql: str, **limits: Any) -> int:
        request = urllib.request.Request(f"{URL}/?{urllib.parse.urlencode(limits)}", sql.encode(), {"X-ClickHouse-User": "heavyflow_reader", "X-ClickHouse-Key": PASSWORD})
        try:
            return urllib.request.urlopen(request, timeout=20).status
        except urllib.error.HTTPError as exc:
            return exc.code

    assert flows("SHOW GRANTS FOR heavyflow_reader").splitlines() == [
        "GRANT dictGet ON default.asns TO heavyflow_reader", "GRANT SELECT ON default.flows TO heavyflow_reader",
        *(f"GRANT SELECT ON heavyflow.{table} TO heavyflow_reader" for table in ("endpoint_hourly", "exporter_hourly", "flows_classified", "flows_counted", "zone_hourly")),
    ]
    assert direct("SELECT count() FROM heavyflow.zone_hourly", max_execution_time=5) == 200
    assert direct("SELECT dictGetOrDefault('default.asns', 'name', toUInt64(1001), '')") == 200
    for sql in (
        "INSERT INTO default.flows (Bytes) SELECT 1", "ALTER TABLE heavyflow.zone_hourly DELETE WHERE 1", "SET readonly = 0", "SELECT * FROM system.users", "SELECT * FROM default.stage",
        "SELECT * FROM default.asns", "SELECT dictGet('default.protocols', 'name', toUInt64(1001))", "SYSTEM RELOAD DICTIONARY default.asns",
        f"SELECT * FROM url('{URL}/ping', 'CSV', 'a String')", "SELECT * FROM file('x', 'CSV', 'a String')", "CREATE TEMPORARY TABLE t (a Int8)",
    ):
        assert direct(sql) >= 400, sql
    for limit in ({"max_execution_time": 0}, {"max_execution_time": 3600}, {"max_memory_usage": 0}, {"max_result_rows": 0}, {"readonly": 0}, {"max_threads": 8}):
        assert direct("SELECT count() FROM heavyflow.zone_hourly", **limit) >= 400, limit


SLOW = "SELECT count() FROM numbers(1000000000000) WHERE NOT ignore(sipHash64(number))"


def running(flows: Callable[..., str]) -> int:
    return int(flows("SELECT count() FROM system.processes WHERE user = 'heavyflow_reader' AND query LIKE '%sipHash64%'"))


def wait_until(flows: Callable[..., str], count: int) -> float:
    began = time.monotonic()
    while running(flows) != count:
        assert time.monotonic() - began < 10, f"{running(flows)} queries run, not {count}"
        time.sleep(0.05)
    return time.monotonic() - began


@pytest.fixture
def server(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    """The API on a real port. /api/status is replaced by a question that never ends."""
    async def never_ends(self: Api, _: Any) -> dict[str, Any]:
        return {"answers": await together(*(self.db.rows(SLOW) for _ in range(5)))}

    monkeypatch.setattr(Api, "status", never_ends)
    port = free_port()
    runner = uvicorn.Server(uvicorn.Config(create_app(settings), port=port, log_level="warning"))
    thread = threading.Thread(target=runner.run)
    thread.start()
    while not runner.started:
        time.sleep(0.05)
    yield port
    runner.should_exit = runner.force_exit = True
    thread.join()


def send(port: int, path: str, user: str) -> http.client.HTTPConnection:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    connection.request("GET", path, headers={"X-authentik-username": user})
    return connection


def test_nobody_can_block_the_others_and_leaving_stops_the_query(server: int, flows: Callable[..., str]) -> None:
    hog = [send(server, "/api/status", "hog")]
    wait_until(flows, 1)
    time.sleep(0.3)
    assert running(flows) == 1  # one request with five queries takes one slot
    hog += [send(server, "/api/status", "hog") for _ in range(20)]
    wait_until(flows, 2)  # one caller takes two of the three slots, however much it asks
    began = time.monotonic()
    for path in ("/readyz", "/api/talkers?last=2d", "/api/suggest?q=nas"):
        assert send(server, path, "somebody else").getresponse().status == 200, path
    assert time.monotonic() - began < 12 and running(flows) == 2
    late = [send(server, "/api/status", name) for name in ("second", "third")]
    wait_until(flows, 3)
    assert send(server, "/readyz", "kubelet").getresponse().status == 200  # with every slot taken
    for connection in hog + late:
        connection.close()
    assert wait_until(flows, 0) < 5


def test_a_failure_stops_the_other_queries_of_a_request(settings: Settings, flows: Callable[..., str]) -> None:
    async def one_fails() -> None:
        db = ClickHouse(settings)

        async def other_request() -> None:
            TICKET.set(Ticket("other"))
            await db.rows(SLOW)

        async def fails() -> None:
            await asyncio.to_thread(wait_until, flows, 1)
            raise QueryFailed("x", "x")

        try:
            with pytest.raises(QueryFailed):
                await together(other_request(), fails())
            await asyncio.to_thread(wait_until, flows, 0)
        finally:
            db.close()

    asyncio.run(one_fails())


def test_too_many_questions_are_turned_away(settings: Settings) -> None:
    async def flood(callers: int) -> list[Any]:
        db = ClickHouse(settings)

        async def request(number: int) -> Any:
            TICKET.set(Ticket(f"caller {number % callers}"))
            return await db.rows("SELECT sleep(0.02)")

        answers = await asyncio.gather(*(request(n) for n in range(60)), return_exceptions=True)
        db.close()
        return [a for a in answers if isinstance(a, Exception)]

    for callers, slots, waiting in ((1, 2, clickhouse_module.MAX_WAITING_EACH), (30, 3, clickhouse_module.MAX_WAITING)):
        refused = asyncio.run(flood(callers))
        assert len(refused) == 60 - slots - waiting and {(a.code, a.status) for a in refused} == {("busy", 503)}


def test_many_internet_addresses_fit_in_memory(settings: Settings, other_client: Callable[[Settings], Client], flows: Callable[..., str]) -> None:
    """Three days of raw flows from a small range to 300,000 addresses, in a tenth of the normal memory.

    docs/api.md has the same measurement in full size: 3 million addresses in 800 MB.
    """
    day, small = END.replace(hour=0) - timedelta(days=20), other_client(replace(settings, max_memory_bytes=80_000_000))
    try:
        flows("DROP VIEW heavyflow.flows_tap")
        flows("""INSERT INTO default.flows (TimeReceived, SamplingRate, ExporterAddress, ExporterRole, SrcAddr, SrcNetName, DstAddr, EType, Proto, SrcPort, DstPort, Bytes, Packets)
            SELECT {day:DateTime('UTC')} + number % 259200, 4096, toIPv6('192.0.2.2'), 'switch', IPv4ToIPv6(toIPv4(toUInt32(0x0AC80100 + number % 256))), 'docker',
                IPv4ToIPv6(toIPv4(toUInt32(0x20000000 + number % 300000 * 3578))), 2048, 6, 50000, 443, 1000 + number % 7, 1 FROM numbers(600000)""", day=day.strftime("%F %T"))
        answer = small.get("/api/explore", by="b_ip", a="ip:10.200.1.0/24", source="raw", slot="hour", start=day, end=day + timedelta(days=3))
        assert (answer["status"], answer["sampling"]["samples"], answer["rest"]["count"]) == ("ok", 600000, 300000 - 10)
    finally:
        flows("ALTER TABLE default.flows DELETE WHERE TimeReceived < {first:DateTime('UTC')} SETTINGS mutations_sync = 2", first=FIRST.strftime("%F %T"))
        flows((ROOT / "sql/rollup.sql").read_text())


def test_internet_addresses_are_the_rollups_internet(flows: Callable[..., str]) -> None:
    """The API must know which addresses the rollup replaces. Checked at both edges of every range."""
    rule = json.loads(flows("SELECT default_expression FROM system.columns WHERE database = 'heavyflow' AND table = 'flows_in' AND name = 'zones' FORMAT JSONEachRow"))["default_expression"]
    addresses = {ipaddress.ip_address(a) for a in ("8.8.8.8", "2001:db8::1", "240.0.0.1")}
    for block in NOT_INTERNET:
        for number in (int(block[0]) - 1, int(block[0]), int(block[-1]), int(block[-1]) + 1):
            if 0 <= number <= int(ipaddress.ip_network("0.0.0.0/0" if block.version == 4 else "::/0")[-1]):
                addresses.add(type(block[0])(number))
    text = ",".join(f"toIPv6('{a}')" for a in addresses if not (a.version == 6 and a.ipv4_mapped))
    rows = flows(f"SELECT IPv6NumToString(SrcAddr), ({rule})[1] = 'internet' FROM (SELECT arrayJoin([{text}]) AS SrcAddr, SrcAddr AS DstAddr, 2048 AS EType, '' AS SrcNetName, '' AS DstNetName)").split()
    assert len(rows) > 80
    for address, internet in zip(rows[::2], rows[1::2]):
        plain = ipaddress.ip_address(address.removeprefix("::ffff:") if "." in address else address)
        assert bool(int(internet)) is not any(plain in block for block in NOT_INTERNET if block.version == plain.version), plain


def test_services_have_a_name_and_a_number(client: Client) -> None:
    morning = {"start": FIRST + timedelta(hours=6), "end": FIRST + timedelta(hours=7), "limit": 100}
    pair = client.get("/api/explore", a="ip:10.200.4.17", b="ip:10.200.1.60", **morning)
    assert {(g["name"], g["port"], g["protocol"], g["label"]) for g in pair["groups"]} >= {
        ("SMB", 445, "TCP", "SMB (445)"), (None, None, "UDP", "No clear service port"), (None, None, "ICMP", "ICMP, no ports"),
    }
    unnamed = client.get("/api/explore", a="ip:10.200.1.61", b="ip:10.200.1.62", **morning)["groups"][0]
    assert (unnamed["name"], unnamed["port"], unnamed["protocol"], unnamed["label"]) == (None, 30080, "TCP", "30080")
    web = client.get("/api/explore", a="host:plex", b="ip:198.51.100.41", **morning)["groups"][0]
    assert (web["label"], web["protocol"]) == ("QUIC (443)", "UDP")
    for service in (e["service"] for e in client.get("/api/edges", a="host:plex", **morning | {"limit": 500})["edges"]):
        assert {"name", "port", "protocol", "label"} <= service.keys()
    for text, first in (("smb", "SMB (445)"), ("445", "SMB (445)"), ("30080", "30080"), ("post", "PostgreSQL (5432)")):
        assert client.get("/api/suggest", q=text, box="service")["suggestions"][0]["label"] == first
    # What an answer or a suggestion calls `item` can be sent back.
    for group in pair["groups"]:
        assert client.get("/api/explore", a="ip:10.200.4.17", b="ip:10.200.1.60", service=group["item"], **morning)["total"]["bytes"] == group["bytes"]


def test_suggestions(client: Client) -> None:
    def first(q: str) -> dict[str, Any]:
        found = client.get("/api/suggest", q=q)["suggestions"]
        for entry in found:
            assert client.raw("/api/explore", a=entry["item"]).code == 200, entry
        return found[0]

    assert first("nas")["item"] == "host:nas" and first("file stor")["item"] == "host:nas" and first("sto")["item"] == "network:storage"
    assert first("10.200.1.60")["item"] == "ip:10.200.1.60" and first("10.200.4.")["item"] == "ip:10.200.4.0/24" and first("as1001")["item"] == "as:1001"
    found = client.get("/api/suggest", q="10.200.8.9", limit=100)["suggestions"]
    assert next(s for s in found if s["item"] == "ip:10.200.8.99")["network"] == "cameras"  # it only ever receives
    assert first("-nas")["item"] == "-host:nas" and len(client.get("/api/suggest")["suggestions"]) == 10


def test_a_host_with_one_leg_on_the_switches_can_be_seen() -> None:
    networks = {"far": {"behind": "gateway", "cidrs": ["10.1.0.0/24"]}, "near": {"behind": "switch", "cidrs": ["10.2.0.0/24"]}}
    for addresses, network, behind in ((["10.1.0.1", "10.2.0.1"], "", "switch"), (["10.2.0.1", "10.1.0.1"], "far", "switch"), (["10.1.0.1"], "", "gateway"), (["10.1.0.1", "10.3.0.1"], "", "")):
        file = parse_host_file({"networks": networks, "hosts": [{"name": "h", "addresses": addresses, "network": network}]})
        assert file.host_behind(file.hosts["h"]) == behind, addresses


def test_a_bad_host_file_is_refused() -> None:
    host = {"name": "a", "addresses": ["10.0.0.1"]}
    for bad in (
        [], {"host": []}, {"hosts": [{**host, "adresses": []}]}, {"hosts": [host, {**host, "name": "b"}]}, {"hosts": [host, host]}, {"hosts": [{**host, "addresses": []}]},
        {"hosts": [{**host, "name": "10.0.0.2"}]}, {"hosts": [{**host, "name": "a\n"}]}, {"networks": {"n": {"behind": "router"}}}, {"networks": {"n": {"cidrs": ["10.0.0.1/24"]}}},
        {"networks": {"n": {"behind": "gateway"}}, "hosts": [{**host, "network": "n", "behind": "switch"}]}, {"exporters": {"192.0.2.1": {"exports": "no"}}},
    ):
        with pytest.raises((ValueError, TypeError, AttributeError)):
            parse_host_file(bad)
