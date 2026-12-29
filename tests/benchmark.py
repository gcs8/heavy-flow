"""Run explicitly: CLICKHOUSE=... python -m pytest -qs tests/benchmark.py"""

import hashlib
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

import pytest

from tests.conftest import PASSWORD, ROOT, Client, Clock

EXPECTED = ROOT / "dev/benchmark.json"
QUESTIONS = {
    "status": "status?last=24h",
    "coverage": "status?last=365d",
    "overview": "overview?last=24h&hosts_of=none",
    "overview_hosts": "overview?last=7d",
    "year": "year?last=365d",
    "host": "hosts/10.200.1.60?last=7d",
    "service_week": "explore?last=7d&by=service",
    "service_year": "explore?last=365d&by=service",
    "edges": "edges?last=1h",
    "raw_host": "explore?last=3d&by=client_port&a=ip:10.200.1.60",
    "raw_all": "explore?last=2d&by=client_port",
    "raw_gateway": "explore?last=1d&by=client_port&exporter=192.0.2.1",
}


@pytest.fixture(scope="session")
def flows(clickhouse):
    """Use the API test server and reader, but keep the same year and parts on every run."""
    for name in ("dev/flows.sql", "sql/rollup.sql"):
        clickhouse((ROOT / name).read_text())
    clickhouse("ALTER TABLE heavyflow.flows_in MODIFY COLUMN trust_hypervisors UInt8 MATERIALIZED 1")
    clickhouse(clickhouse((ROOT / "sql/classified.sql").read_text()))
    clickhouse((ROOT / "sql/reader.sql").read_text(), password_sha256=hashlib.sha256(PASSWORD.encode()).hexdigest())
    clickhouse("ALTER USER heavyflow_reader SETTINGS PROFILE 'heavyflow_reader', max_threads = 1, use_query_condition_cache = 0")
    clickhouse("SYSTEM STOP MERGES")  # including TTL, even years from now
    data = (ROOT / "dev/benchmark.sql").read_text()
    clickhouse("DETACH TABLE heavyflow.flows_counted_mv SYNC")  # only rollups for the older days
    clickhouse(data, db="heavyflow", table="flows_in", start="2025-01-01", days=361, daily=2000)
    clickhouse("ATTACH TABLE heavyflow.flows_counted_mv")
    clickhouse(data, db="default", table="flows", start="2025-12-28", days=4, daily=300000)
    assert clickhouse("SELECT count() FROM default.flows").strip() == "1200000"
    assert clickhouse("SELECT count() FROM heavyflow.flows_counted").strip() == "228000"
    return clickhouse


def test_benchmark(client: Client, monkeypatch):
    monkeypatch.setattr(Clock, "now", datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc))
    metrics = client.http.app.state.metrics

    def rows_read():
        return sum(int(line.split()[-1]) for line in metrics.render().splitlines()
                   if line.startswith("heavyflow_question_rows_read_total{"))

    rows, ms = {}, {}
    for name, path in QUESTIONS.items():
        times, reads = [], []
        for _ in range(3):
            before = rows_read()
            start = time.monotonic()
            response = client.http.get("/api/" + path)
            times.append(round((time.monotonic() - start) * 1000))
            assert response.status_code == 200, (name, response.text[:500])
            if name.startswith("raw_"):
                table = "flows_classified" if name == "raw_gateway" else "flows_counted"
                assert response.json()["source"]["table"] == "heavyflow." + table
            reads.append(rows_read() - before)
        assert min(reads) > 0, name
        rows[name], ms[name] = max(reads), median(times)
        print(f"{name}: {rows[name]} rows, {ms[name]} ms", flush=True)
        if ms[name] > 3000:
            print(f"::warning::{name} took {ms[name]} ms")

    if os.getenv("UPDATE_BENCHMARK") == "1":
        EXPECTED.write_text(json.dumps(rows, indent=2) + "\n")
        return
    expected = json.loads(EXPECTED.read_text())
    assert rows.keys() == expected.keys()
    if summary := os.getenv("GITHUB_STEP_SUMMARY"):
        line = json.dumps({"commit": os.environ["GITHUB_SHA"], "rows": rows, "ms": ms}) + "\n"
        (Path(os.environ["RUNNER_TEMP"]) / "benchmark.jsonl").write_text(line)
        with open(summary, "a") as out:
            out.write("### Benchmark (rows read and median ms)\n\n```json\n" + line + "```\n")
    for name, actual in rows.items():
        # Too few is wrong as well: a question that finds nothing reads little. A real gain belongs in the baseline.
        assert abs(actual - expected[name]) <= expected[name] / 100, f"{name}: read {actual} rows, expected {expected[name]} within 1%"
