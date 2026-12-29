"""Prometheus metrics: separate port, numbers that move, failures, staleness and no private labels."""

from __future__ import annotations

import asyncio
import http.client
import re
import time
from collections.abc import Callable
from dataclasses import replace

import pytest

from app.clickhouse import TICKET, ClickHouse, Ticket
from app.config import Settings
from app.metrics import PROMETHEUS_TYPE, Metrics
from tests.conftest import NASTY, Client, free_port

SAMPLE = re.compile(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{([^}]*)\})?\s+([0-9eE.+-]+)$')


def scrape(port: int, path: str = "/metrics", method: str = "GET") -> tuple[int, str, str]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request(method, path)
        response = connection.getresponse()
        return response.status, response.getheader("Content-Type", ""), response.read().decode("utf-8")
    finally:
        connection.close()


def samples(text: str) -> dict[str, float]:
    found: dict[str, float] = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        match = SAMPLE.match(line)
        assert match, f"bad metric line: {line!r}"
        name, labels, value = match.groups()
        key = f"{name}{{{labels}}}" if labels else name
        found[key] = float(value)
    return found


def wait_refresh(port: int, expected_ok: float = 1.0) -> dict[str, float]:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        status, _, body = scrape(port)
        assert status == 200
        parsed = samples(body)
        if expected_ok == 1.0 and parsed.get("heavyflow_refresh_ok") == 1.0:
            return parsed
        if expected_ok == 0.0 and "heavyflow_refresh_ok" in parsed:
            return parsed
        time.sleep(0.05)
    pytest.fail("metrics refresh did not finish in time")


def test_numbers_move_and_scrape_runs_no_query(
    settings: Settings, other_client: Callable[[Settings], Client], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HEAVY_FLOW_COMMIT", "deadbeef1234")
    port = free_port()
    made = other_client(replace(settings, metrics_port=port))
    before = wait_refresh(port)

    assert before['heavyflow_build_info{commit="deadbeef1234"}'] == 1.0
    assert before["heavyflow_newest_flow_timestamp_seconds"] > 0
    assert before['heavyflow_question_seconds_count{view="explore",source="raw"}'] == before['heavyflow_page_seconds_count{view="mix",device="phone"}'] == 0
    assert before["heavyflow_refresh_timestamp_seconds"] > 0
    for table in ("default.flows", "heavyflow.endpoint_hourly", "heavyflow.zone_hourly", "heavyflow.exporter_hourly"):
        assert before[f'heavyflow_table_rows{{table="{table}"}}'] > 0
        assert before[f'heavyflow_table_bytes{{table="{table}"}}'] > 0
        assert before[f'heavyflow_table_parts{{table="{table}"}}'] >= 1

    made.get("/api/overview", hosts=0)
    made.get("/api/explore", a="host:nas")
    made.get("/api/explore", a="host:nas", source="raw")
    assert made.http.get("/api/felt", params={"view": "mix", "device": "phone", "ms": "420"}).status_code == 204

    after = samples(scrape(port)[2])
    assert after['heavyflow_question_seconds_count{view="overview",source="zone"}'] == 1.0
    assert after['heavyflow_question_seconds_count{view="explore",source="hourly"}'] == 1.0
    assert after['heavyflow_question_seconds_count{view="explore",source="raw"}'] == 1.0
    assert after['heavyflow_question_seconds_bucket{view="explore",source="hourly",le="+Inf"}'] == 1.0
    assert after['heavyflow_question_seconds_sum{view="explore",source="hourly"}'] > 0
    assert after['heavyflow_question_slowest_seconds{view="explore",source="hourly"}'] > 0
    assert after['heavyflow_question_rows_read_total{view="explore",source="hourly"}'] > 0
    assert after['heavyflow_question_rows_read_total{view="explore",source="raw"}'] > 0
    assert after['heavyflow_question_memory_bytes_max{source="hourly"}'] > 0
    assert after['heavyflow_question_memory_bytes_max{source="raw"}'] > 0
    assert after['heavyflow_page_seconds_count{view="mix",device="phone"}'] == 1.0
    assert after['heavyflow_page_seconds_sum{view="mix",device="phone"}'] == pytest.approx(0.42)
    assert after['heavyflow_page_seconds_bucket{view="mix",device="phone",le="0.5"}'] == 1.0
    assert after['heavyflow_page_seconds_bucket{view="mix",device="phone",le="0.25"}'] == 0.0

    # Scraping /metrics never starts a ClickHouse query.
    queries: list[str] = []
    run = ClickHouse._run
    monkeypatch.setattr(ClickHouse, "_run", lambda self, call, sql, *rest: queries.append(sql) or run(self, call, sql, *rest))
    for _ in range(3):
        assert scrape(port)[0] == 200
    assert queries == []


def test_refused_and_failed_questions_count(settings: Settings, other_client: Callable[[Settings], Client]) -> None:
    port = free_port()
    made = other_client(replace(settings, metrics_port=port))
    wait_refresh(port)

    for path, params, expected in (
        ("/api/explore", {"form": "bad"}, 422),
        ("/api/explore", {"by": "client_port"}, 422),
        ("/api/explore", {"limit": 9999}, 422),
        ("/api/hosts/nobody", {}, 404),
    ):
        assert made.raw(path, **params).code == expected

    # Bad page-time reports are refused and do not count as question failures.
    for params in (
        {"view": "bad", "device": "phone", "ms": "10"},
        {"view": "mix", "device": "tablet", "ms": "10"},
        {"view": "mix", "device": "phone", "ms": "-1"},
        {"view": "mix", "device": "phone", "ms": "300001"},
        {"view": "mix", "device": "phone", "ms": "10", "extra": "1"},
        {"view": "mix", "device": "phone"},
    ):
        assert made.http.get("/api/felt", params=params).status_code == 422

    parsed = samples(scrape(port)[2])
    assert parsed['heavyflow_question_failures_total{code="refused"}'] == 4.0

    # A failed refresh keeps the site working, shows as stale, and failed questions count by code.
    broken_port = free_port()
    broken = other_client(replace(settings, clickhouse_url="http://127.0.0.1:9", metrics_port=broken_port))
    assert broken.raw("/api/overview").code == 503
    assert broken.http.get("/livez").status_code == 200
    stale = wait_refresh(broken_port, expected_ok=0.0)
    assert stale["heavyflow_refresh_ok"] == 0.0
    assert stale["heavyflow_refresh_timestamp_seconds"] == 0.0
    assert stale['heavyflow_question_failures_total{code="unreachable"}'] == 1.0
    assert not any(k.startswith("heavyflow_table_") for k in stale)


def test_no_address_name_or_question_in_metrics(settings: Settings, other_client: Callable[[Settings], Client]) -> None:
    port = free_port()
    made = other_client(replace(settings, metrics_port=port))
    wait_refresh(port)

    made.get("/api/explore", a="ip:10.200.4.17", b="ip:198.51.100.41", source="raw")
    made.get("/api/explore", a=f"network:{NASTY}")
    made.get("/api/hosts/nas")
    made.get("/api/suggest", q="nas")
    made.raw("/api/explore", a="host:secretquery999")

    body = scrape(port)[2]
    for private in ("10.200.4.17", "198.51.100.41", "192.0.2.2", "nas", "plex", "storage", "docker", "secretquery999", NASTY):
        assert private not in body, private


def test_metrics_only_on_its_own_port(settings: Settings, other_client: Callable[[Settings], Client]) -> None:
    assert Settings().metrics_port == 0
    port = free_port()
    made = other_client(replace(settings, metrics_port=port))

    assert made.http.get("/metrics").status_code == 404
    status, content_type, body = scrape(port, "/metrics")
    assert status == 200 and content_type == PROMETHEUS_TYPE and "heavyflow_build_info" in body
    for path in ("/", "/livez", "/readyz", "/api/status"):
        assert scrape(port, path)[0] == 404, path
    assert scrape(port, "/metrics", method="POST")[0] == 405


def test_slot_wait_is_recorded(settings: Settings) -> None:
    metrics = Metrics("test")

    async def contend() -> None:
        db = ClickHouse(replace(settings, max_queries=2), metrics)
        try:
            async def slow(caller: str) -> None:
                TICKET.set(Ticket(caller))
                await db.rows("SELECT sleep(0.15)")

            await asyncio.gather(slow("a"), slow("b"), slow("c"))
        finally:
            db.close()

    asyncio.run(contend())
    parsed = samples(metrics.render())
    assert parsed["heavyflow_slot_wait_count"] >= 1.0
    assert parsed["heavyflow_slot_wait_seconds_total"] > 0.0
