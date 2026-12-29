"""An empty answer says why it is empty, and a partial one says what is missing."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from app.answer import Sum
from app.clickhouse import ClickHouse
from app.config import Settings
from app.period import Facts, Kept, Period, load_facts
from app.query import Span
from tests.conftest import DAYS, END, FIRST, GAP, ROOT, SILENT_FROM, Client, Clock, iso


def codes(answer: dict[str, Any]) -> set[str]:
    return {note["code"] for note in answer["notes"]}


def note(answer: dict[str, Any], code: str) -> str:
    return next(n["text"] for n in answer["notes"] if n["code"] == code)


def test_gaps_and_silent_exporters(client: Client) -> None:
    answer = client.get("/api/overview", slot="hour", hosts=0)
    hour = lambda moment: int((moment - FIRST).total_seconds()) // 3600
    state, track = answer["slots"]["state"], answer["total"]["track"]
    gap, silent = range(hour(GAP[0]), hour(GAP[1])), range(hour(SILENT_FROM), DAYS * 24)
    assert [i for i, s in enumerate(state) if s == "no_data"] == list(gap)
    # switch-b stops at 52 minutes past, so that hour already reads low.
    assert [i for i, s in enumerate(state) if s == "partial"] == list(silent)
    assert [i for i, v in enumerate(track) if v is None] == list(gap)
    assert answer["status"] == "ok" and not answer["complete"] and codes(answer) >= {"no_data", "reads_low", "seen_only"}
    assert "Switch B" in note(answer, "reads_low")
    assert answer["period"]["hours"] == {"asked": DAYS * 24, "full": DAYS * 24 - len(gap) - len(silent), "partial": len(silent), "no_data": len(gap), "not_kept": 0}
    # Only what was asked for counts: switch-a alone was never silent.
    alone = client.get("/api/explore", exporter="192.0.2.2", start=SILENT_FROM.replace(minute=0), by="protocol")
    assert alone["complete"]


def test_four_empty_answers(client: Client) -> None:
    quiet = client.get("/api/explore", a="ip:10.200.1.250", end=GAP[0])
    assert (quiet["status"], quiet["complete"], quiet["total"]["bytes"]) == ("no_traffic", True, 0)
    assert set(quiet["total"]["a_to_b"]["track"]) == {0} and "no_traffic" in codes(quiet)
    gap = client.get("/api/explore", start=GAP[0], end=GAP[1])
    assert (gap["status"], gap["total"]["bytes"], gap["total"]["a_to_b"]["track"]) == ("no_data", None, [None] * 3)
    before = client.get("/api/explore", start=FIRST - timedelta(days=9), end=FIRST - timedelta(days=8))
    assert before["status"] == "no_data" and before["period"]["recording_started"] == iso(FIRST)
    assert "no_data" not in codes(before) and note(before, "recording_started") == f"Recording started at {iso(FIRST)}. Nothing was recorded in the 24 hours before it."
    begins = client.get("/api/explore", start=FIRST - timedelta(hours=5), end=FIRST + timedelta(hours=5))
    assert (begins["status"], begins["period"]["hours"]["no_data"], begins["period"]["hours"]["full"]) == ("ok", 5, 5)
    blind = client.get("/api/explore", a="network:lonely", b="network:internet")
    assert (blind["status"], blind["total"]["bytes"], set(blind["slots"]["state"])) == ("cannot_see", None, {"cannot_see"})
    assert client.get("/api/hosts/lost-phone")["status"] == "no_traffic"  # it could reach the switches, and did not
    assert client.get("/api/edges", a="host:lost-phone", b="network:internet")["status"] == "cannot_see"
    # A range that is partly in sight does not bring a network into sight.
    assert client.get("/api/explore", a=["network:lonely", "+ip:10.0.0.0/8"], b="network:internet")["status"] == "cannot_see"
    assert client.get("/api/explore", a=["network:storage", "+ip:10.0.0.0/8"], b="network:internet")["status"] != "cannot_see"
    lonely = next(n for n in client.get("/api/overview")["networks"] if n["name"] == "lonely")
    assert (lonely["status"], lonely["bytes"]) == ("cannot_see", None)
    # Seen traffic is shown even where the host file says there should be none.
    assert client.get("/api/explore", a="network:guest", b="network:internet")["status"] == "ok"
    for path, side in (("/api/explore", "a"), ("/api/talkers", "of"), ("/api/edges", "a")):
        typo = client.get(path, **{side: "network:storrage"})
        assert typo["status"] == "no_traffic" and "unknown_network" in codes(typo), path
        phone = client.get(path, **{side: "network:lonely"})
        assert phone["status"] == "no_traffic" and "partly_blind" in codes(phone), path


@pytest.fixture
def ttl(flows: Callable[..., str]) -> Iterator[Callable[..., None]]:
    changed = set()

    def change(rule: str, table: str = "default.flows") -> None:
        changed.add(table)
        flows(f"ALTER TABLE {table} MODIFY TTL {rule} SETTINGS materialize_ttl_after_modify = 0")

    yield change
    if "default.flows" in changed:
        flows("ALTER TABLE default.flows REMOVE TTL")
    if "heavyflow.endpoint_hourly" in changed:
        change("hour + toIntervalYear(1)", "heavyflow.endpoint_hourly")
    if "heavyflow.flows_counted" in changed:
        change("TimeReceived + toIntervalDay(30)", "heavyflow.flows_counted")


def test_raw_retention_is_read_from_the_table(client: Client, ttl: Callable[..., None]) -> None:
    ask = {"a": "ip:10.200.4.17", "source": "raw"}
    full, recent = client.get("/api/explore", **ask), client.get("/api/explore", **ask, start=END - timedelta(hours=12))
    assert (full["source"]["table"], recent["source"]["table"]) == ("heavyflow.flows_counted", "heavyflow.flows_counted")
    # Shorter or unreadable TTL on flows_counted must fall back to flows_classified, never shorten the answer.
    for rule in ("TimeReceived + toIntervalDay(1)", "TimeReceived + toIntervalDay(1) RECOMPRESS CODEC(ZSTD(3))"):
        ttl(rule, "heavyflow.flows_counted")
        got = client.get("/api/explore", **ask)
        assert got["source"]["table"] == "heavyflow.flows_classified"
        assert (got | {"source": got["source"] | {"table": "heavyflow.flows_counted"}}) == full
        if "RECOMPRESS" not in rule:
            assert client.get("/api/explore", **ask, start=END - timedelta(hours=12)) == recent
    ttl("TimeReceived + toIntervalDay(30)", "heavyflow.flows_counted")
    for rule, days in (("TimeReceived + toIntervalSecond(172800)", 2), ("TimeReceived + toIntervalDay(1)", 1)):
        ttl(rule)
        answer = client.get("/api/explore", **ask)
        oldest = datetime.fromisoformat(answer["source"]["goes_back_to"])
        assert answer["source"]["kept_for"] == f"{days} day" + "s" * (days > 1)
        assert timedelta(days=days) - timedelta(hours=1) <= Clock.now - oldest <= timedelta(days=days)
        gone = int((oldest - FIRST).total_seconds()) // 3600
        assert (answer["status"], answer["complete"], answer["period"]["hours"]["not_kept"]) == ("ok", False, gone)
        assert "not_kept" in codes(answer) and answer["period"]["covered"]["from"] == iso(oldest)
        # The part that is still kept is counted in full, and nothing before it.
        kept = client.get("/api/explore", **ask | {"start": oldest})
        assert kept["total"]["bytes"] == answer["total"]["bytes"] > 0
        assert client.get("/api/explore", **ask | {"source": "auto"})["period"]["hours"]["not_kept"] == 0
    old = client.get("/api/explore", **ask, end=FIRST + timedelta(days=1))
    assert (old["status"], old["total"]["bytes"]) == ("not_kept", None)
    ttl("TimeReceived + toIntervalDay(1) RECOMPRESS CODEC(ZSTD(3))")
    unreadable = client.raw("/api/explore", **ask)
    assert (unreadable.code, unreadable.body["status"], unreadable.body["error"]["code"]) == (502, "query_failed", "retention_unreadable")


def test_not_kept_is_not_the_same_as_never_recorded(client: Client, ttl: Callable[..., None]) -> None:
    ttl("TimeReceived + toIntervalDay(3)")
    # Two hours before the first record, 23 hours that are no longer kept, then data.
    answer = client.get("/api/explore", source="raw", a="host:plex", start=FIRST - timedelta(hours=2))
    hours = answer["period"]["hours"]
    assert (hours["no_data"], hours["not_kept"]) == (2 + 3, 25) and {"recording_started", "not_kept", "no_data"} <= codes(answer)
    # A day slot made of both has no data. It is not "partial".
    ttl(f"TimeReceived + toIntervalHour({int((END - GAP[0]).total_seconds()) // 3600})")
    answer = client.get("/api/explore", source="raw", a="host:plex", start=GAP[0] - timedelta(hours=2), end=GAP[1], slot="day")
    for state, covered, value in zip(answer["slots"]["state"], answer["slots"]["hours_with_data"], answer["total"]["a_to_b"]["track"]):
        assert covered == 0 and value is None and state in ("no_data", "not_kept")
    assert answer["period"]["hours"] == {"asked": 5, "full": 0, "partial": 0, "no_data": 2, "not_kept": 3} and answer["status"] == "no_data"


def test_expired_raw_flows_are_not_called_never_recorded() -> None:
    """Raw flows already at their limit when the rollup was installed: what came before is gone, not missing."""
    now = datetime(2026, 12, 23, 12, 30, tzinfo=timezone.utc)
    facts = Facts(now, {"raw": Kept(7, "Day"), "hourly": Kept(1, "Year"), "zone": Kept(5, "Year")},
                  first_rollup=now.replace(hour=0, minute=0), first_raw=datetime(2026, 12, 16, 12, tzinfo=timezone.utc))
    for start, end in ((datetime(2026, 12, 10, tzinfo=timezone.utc), datetime(2026, 12, 11, tzinfo=timezone.utc)),
                       (datetime(2026, 12, 16, 10, tzinfo=timezone.utc), datetime(2026, 12, 16, 13, tzinfo=timezone.utc))):
        period = Period(Span(start=start, end=end), facts, "raw")
        period._judge({})
        assert set(period.states) == {"not_kept"} and period.hours_before_first_record == 0
    # With room left before the limit, the first flow really is where recording began.
    period = Period(Span(start=datetime(2026, 12, 10, tzinfo=timezone.utc), end=datetime(2026, 12, 11, tzinfo=timezone.utc)),
                    replace(facts, kept=facts.kept | {"raw": Kept(30, "Day")}), "raw")
    period._judge({})
    assert set(period.states) == {"no_data"} and period.hours_before_first_record == 24


def test_overview_hosts_have_their_own_retention(client: Client, ttl: Callable[..., None]) -> None:
    assert client.get("/api/overview", end=GAP[0])["complete"]
    ttl("hour + toIntervalDay(2)", "heavyflow.endpoint_hourly")
    answer = client.get("/api/overview", end=GAP[0])
    assert not answer["complete"] and answer["total"]["bytes"] and "hosts_not_kept" in codes(answer)
    assert {(n["host_count"], len(n["hosts"])) for n in answer["networks"]} == {(None, 0)}
    assert client.get("/api/overview", end=GAP[0], hosts=0)["complete"]  # nobody asked for hosts
    recent = client.get("/api/overview", start=END - timedelta(days=1))
    assert "hosts_not_kept" not in codes(recent) and all(n["host_count"] for n in recent["networks"] if n["bytes"])


def test_raw_flows_from_before_the_rollup(client: Client, flows: Callable[..., str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Raw answers follow the raw flows, also when the rollup or flows_counted does not reach back far enough."""
    raw_q = {"a": "host:nas", "by": "client_port", "source": "raw"}
    sent: list[str] = []
    run = ClickHouse._run
    monkeypatch.setattr(ClickHouse, "_run", lambda self, call, sql, *rest: sent.append(sql) or run(self, call, sql, *rest))
    full = client.get("/api/explore", **raw_q)
    # Coverage came from exporter_hourly: only load_facts touches default.flows (for min(TimeReceived)).
    assert sum("default.flows" in sql for sql in sent) == 1
    recent = client.get("/api/explore", **raw_q, start=END - timedelta(hours=12))
    assert (full["source"]["table"], recent["source"]["table"]) == ("heavyflow.flows_counted", "heavyflow.flows_counted")

    def matches_fallback() -> None:
        got = client.get("/api/explore", **raw_q)
        assert got["source"]["table"] == "heavyflow.flows_classified"
        assert (got | {"source": got["source"] | {"table": "heavyflow.flows_counted"}}) == full

    renamed = False
    try:
        # Missing grant or missing table: falls back to flows_classified with the exact same answer.
        flows("REVOKE SELECT ON heavyflow.flows_counted FROM heavyflow_reader")
        matches_fallback()
        flows("GRANT SELECT ON heavyflow.flows_counted TO heavyflow_reader")
        flows("RENAME TABLE heavyflow.flows_counted TO heavyflow.flows_counted_away")
        renamed = True
        matches_fallback()
        flows("RENAME TABLE heavyflow.flows_counted_away TO heavyflow.flows_counted")
        renamed = False
        # An hour that every table behind the tap missed: a gap for flows_counted, but not for the raw flows.
        missed = {"a": (FIRST + timedelta(hours=10)).strftime("%F %T"), "z": (FIRST + timedelta(hours=11)).strftime("%F %T")}
        for table, column in (("flows_counted", "TimeReceived"), ("exporter_hourly", "hour"), ("zone_hourly", "hour"), ("endpoint_hourly", "hour")):
            flows(f"ALTER TABLE heavyflow.{table} DELETE WHERE {column} >= {{a:DateTime('UTC')}} AND {column} < {{z:DateTime('UTC')}} SETTINGS mutations_sync = 2", **missed)
        gap = client.get("/api/explore", **raw_q)
        assert (gap["source"]["table"], gap["period"]["hours"]["no_data"]) == ("heavyflow.flows_counted", full["period"]["hours"]["no_data"] + 1)
        flows("REVOKE SELECT ON heavyflow.flows_counted FROM heavyflow_reader")
        matches_fallback()
        flows("GRANT SELECT ON heavyflow.flows_counted TO heavyflow_reader")
        flows((ROOT / "sql/repair.sql").read_text(), **{"from": missed["a"], "to": missed["z"]})
        assert client.get("/api/explore", **raw_q) == full
        # Partial backfill (missing older day, then missing start of the first hour): falls back for the full range, keeps flows_counted where covered.
        flows("ALTER TABLE heavyflow.flows_counted DELETE WHERE TimeReceived < {until:DateTime('UTC')} SETTINGS mutations_sync = 2", until=(FIRST + timedelta(days=1)).strftime("%F %T"))
        matches_fallback()
        assert client.get("/api/explore", **raw_q, start=END - timedelta(hours=12)) == recent
        flows((ROOT / "sql/repair.sql").read_text(), **{"from": FIRST.strftime("%F %T"), "to": (FIRST + timedelta(days=1)).strftime("%F %T")})
        flows("ALTER TABLE heavyflow.flows_counted DELETE WHERE TimeReceived < {until:DateTime('UTC')} SETTINGS mutations_sync = 2", until=(FIRST + timedelta(minutes=30)).strftime("%F %T"))
        matches_fallback()
        for table in ("exporter", "zone", "endpoint"):
            flows(f"ALTER TABLE heavyflow.{table}_hourly DELETE WHERE hour < {{until:DateTime('UTC')}} SETTINGS mutations_sync = 2", until=GAP[1].strftime("%F %T"))
        ask = {"end": GAP[0], "a": "host:plex"}
        raw, hourly = client.get("/api/explore", source="raw", **ask), client.get("/api/explore", **ask)
        assert (raw["status"], raw["complete"], raw["period"]["recording_started"]) == ("ok", True, iso(FIRST))
        assert raw["total"]["bytes"] > 0 and all(g["bytes"] is not None for g in raw["groups"])
        assert (hourly["status"], hourly["period"]["recording_started"]) == ("no_data", iso(GAP[1]))
        assert f"Raw flows go back to {iso(FIRST)}" in note(hourly, "recording_started")
    finally:
        if renamed:
            flows("RENAME TABLE heavyflow.flows_counted_away TO heavyflow.flows_counted")
        flows("GRANT SELECT ON heavyflow.flows_counted TO heavyflow_reader")
        flows((ROOT / "sql/repair.sql").read_text(), **{"from": FIRST.strftime("%F %T"), "to": GAP[1].strftime("%F %T")})


def test_a_failed_query_is_never_an_answer(settings: Settings, other_client: Callable[[Settings], Client]) -> None:
    for change, code, error in (
        ({"clickhouse_url": "http://127.0.0.1:9"}, 503, "unreachable"),
        ({"clickhouse_password": "wrong"}, 502, "access_denied"),
    ):
        broken = other_client(replace(settings, **change))
        for path in ("/api/explore", "/api/status", "/api/overview", "/api/suggest", "/readyz"):
            answer = broken.raw(path, **({"last": "1d"} if path == "/readyz" else {}))
            assert (answer.code, answer.body["status"], answer.body["error"]["code"]) == (code, "query_failed", error)
        assert broken.raw("/livez").code == 200


def test_now_is_clickhouse_time(settings: Settings, flows: Callable[..., str]) -> None:
    """The other tests run with a fixed clock."""
    async def now() -> float:
        db = ClickHouse(settings)
        try:
            return (await load_facts(db)).now.timestamp()
        finally:
            db.close()

    assert int(flows("SELECT toUnixTimestamp(now())")) <= asyncio.run(now()) <= int(flows("SELECT toUnixTimestamp(now())"))


def test_status(client: Client, settings: Settings, other_client: Callable[[Settings], Client], monkeypatch: pytest.MonkeyPatch) -> None:
    answer = client.get("/api/status")
    by_name = {e["label"]: e for e in answer["exporters"]}
    assert {k: v["state"] for k, v in by_name.items()} == {"Switch A": "silent", "Switch B": "silent", "Gateway": "export_off"} and answer["status"] == "degraded"
    assert by_name["Switch B"]["silent_ranges"] == [{"from": iso(GAP[0]), "to": iso(GAP[1])}, {"from": iso(SILENT_FROM + timedelta(minutes=8)), "to": iso(END)}]
    assert answer["collector_gaps"] == {"hours": 3, "ranges": [{"from": iso(GAP[0]), "to": iso(GAP[1])}]}
    assert answer["kept"]["hourly"]["for"] == "1 year" and answer["kept"]["raw"]["for"] == "no limit"
    assert (by_name["Gateway"]["counted"], by_name["Gateway"]["expected"], by_name["Gateway"]["silent_hours"]) == (False, False, None)
    early = client.get("/api/status", start=FIRST - timedelta(hours=5), end=FIRST + timedelta(hours=5))
    assert early["recording_started"] == iso(FIRST) and early["collector_gaps"]["hours"] == 0  # not a gap: nothing ran yet
    unlisted = {e["address"]: e for e in other_client(replace(settings, hosts_file="")).get("/api/status")["exporters"]}
    assert {a: e["expected"] for a, e in unlisted.items()} == {"192.0.2.1": False, "192.0.2.2": True, "192.0.2.3": True}
    # The last flow is 30 seconds older than END. An exporter counts as silent after 10 minutes.
    for minutes, state in ((9, "recording"), (10, "silent")):
        monkeypatch.setattr(Clock, "now", END + timedelta(minutes=minutes))
        soon = client.get("/api/status")
        # The gateway's last flow is a random one, so it may be as young.
        assert {e["label"]: e["state"] for e in soon["exporters"] if e["counted"]} == {"Switch A": state, "Switch B": "silent"} and soon["status"] == "degraded"


def test_an_exporter_that_began_later_was_off_not_broken(client: Client, flows: Callable[..., str]) -> None:
    """Stored but not counted 6 to 4 hours ago, off for 2 hours, and counted since. As the ESXi hosts were."""
    before = client.get("/api/explore")["period"]["hours"]
    try:
        flows("""INSERT INTO default.flows (TimeReceived, SamplingRate, ExporterAddress, ExporterRole, SrcAddr, SrcNetName, DstAddr, DstNetName, EType, Proto, Bytes, Packets)
            SELECT toDateTime({end:UInt32}) - ago * 3600 + second, 1, toIPv6('192.0.2.4'), if(ago > 4, 'gateway', 'switch'), toIPv6('10.200.0.5'), 'servers', toIPv6('10.200.0.6'), 'servers', 2048, 6, 1, 1
            FROM (SELECT arrayJoin([6, 5, 2, 1]) AS ago, arrayJoin([60, 3570]) AS second)""", end=int(END.timestamp()))
        late = next(e for e in client.get("/api/status")["exporters"] if e["address"] == "192.0.2.4")
        assert late["silent_ranges"] == [{"from": iso(END - timedelta(hours=4)), "to": iso(END - timedelta(hours=2))}]  # what really happened
        assert (late["expected"], late["silent_hours"]) == (True, 0) and client.get("/api/explore")["period"]["hours"] == before  # and nobody is warned
    finally:
        for table in ("default.flows", "heavyflow.flows_counted", *(f"heavyflow.{t}_hourly" for t in ("exporter", "zone", "endpoint"))):
            flows(f"ALTER TABLE {table} DELETE WHERE {'ExporterAddress' if table == 'default.flows' else 'exporter'} = toIPv6('192.0.2.4') SETTINGS mutations_sync = 2")


def test_status_only_depends_on_expected_exporters(client: Client, settings: Settings, other_client: Callable[[Settings], Client], flows: Callable[..., str]) -> None:
    insert = """INSERT INTO default.flows (TimeReceived, SamplingRate, ExporterAddress, ExporterRole, SrcAddr, SrcNetName, DstAddr, DstNetName, EType, Proto, Bytes, Packets)
        SELECT toDateTime({at:UInt32}), 1, toIPv6({exporter:String}), {role:String}, toIPv6('10.200.0.5'), 'servers', toIPv6('10.200.0.6'), 'servers', 2048, 6, 1, 1"""

    at = int(Clock.now.timestamp()) - 1

    def clean() -> None:
        for table, column in (("default.flows", "TimeReceived"), ("heavyflow.flows_counted", "TimeReceived"), *((f"heavyflow.{t}_hourly", "hour") for t in ("exporter", "zone", "endpoint"))):
            flows(f"ALTER TABLE {table} DELETE WHERE {column} >= {{end:DateTime('UTC')}} SETTINGS mutations_sync = 2", end=END.strftime("%F %T"))

    unlisted = other_client(replace(settings, hosts_file=""))
    try:
        flows(insert, exporter="192.0.2.1", role="gateway", at=at)
        assert client.get("/api/status")["status"] == "degraded"  # only the one that does not count sends
        clean()
        for exporter in ("192.0.2.2", "192.0.2.3"):
            flows(insert, exporter=exporter, role="switch", at=at)
        # The gateway is silent now, and nobody expects it: with the host file or without.
        assert client.get("/api/status")["status"] == unlisted.get("/api/status")["status"] == "ok"
    finally:
        clean()


def test_change_against_the_weeks_before(client: Client, flows: Callable[..., str]) -> None:
    """The same local weekday and hour in the four weeks before, across clock changes. Hours with gaps are left out."""
    try:
        flows("""INSERT INTO heavyflow.zone_hourly SELECT * REPLACE (hour - toIntervalDay(7) AS hour, intDiv(bytes, 2) AS bytes) FROM (SELECT * FROM heavyflow.zone_hourly);
            INSERT INTO heavyflow.exporter_hourly SELECT * REPLACE (hour - toIntervalDay(7) AS hour, first_flow - toIntervalDay(7) AS first_flow, last_flow - toIntervalDay(7) AS last_flow)
            FROM (SELECT * FROM heavyflow.exporter_hourly)""")
        usual = client.get("/api/overview", hosts=0)["usual"]
        full = client.get("/api/overview", hosts=0)["period"]["hours"]["full"]
        assert (usual["hours_compared"], usual["hours"], usual["change_percent"]) == (full, DAYS * 24, 100.0)
        # Spring forward (2026-03-08) and fall back (2026-11-01) in America/New_York.
        samples = [
            ("2026-03-02 11:00:00", 100), ("2026-03-02 12:00:00", 500), ("2026-03-09 11:00:00", 1000),
            ("2026-03-08 06:00:00", 500), ("2026-03-08 07:00:00", 500), ("2026-03-15 06:00:00", 1000),
            ("2026-10-05 11:00:00", 500), ("2026-11-02 12:00:00", 1000),
            ("2026-10-25 05:00:00", 500), ("2026-11-01 05:00:00", 1000), ("2026-11-01 06:00:00", 1000), ("2026-11-08 06:00:00", 1000),
        ]
        zone_rows = ", ".join(f"(toDateTime('{h}', 'UTC'), toIPv6('{e}'), 'servers', 'servers', 6, 1, {v if e == '192.0.2.2' else 0}, 1, 1, 1)" for h, v in samples for e in ("192.0.2.2", "192.0.2.3"))
        exp_rows = ", ".join(f"(toDateTime('{h}', 'UTC'), toIPv6('{e}'), toDateTime('{h}', 'UTC') + 60, toDateTime('{h}', 'UTC') + 3540, 2)" for h, _ in samples for e in ("192.0.2.2", "192.0.2.3"))
        flows(f"INSERT INTO heavyflow.zone_hourly VALUES {zone_rows}; INSERT INTO heavyflow.exporter_hourly VALUES {exp_rows}")
        # Week after spring forward: 7 AM EDT compares with 7 AM EST (500), not 6 AM EST (100).
        spring = client.get("/api/overview", start="2026-03-09T11:00:00Z", end="2026-03-09T12:00:00Z", hosts=0)["usual"]
        assert (spring["hours_compared"], spring["usual_bytes"], spring["change_percent"]) == (1, 500, 100.0)
        # 2 AM EDT the Sunday after spring forward has no matching 2 AM on the transition day.
        assert client.get("/api/overview", start="2026-03-15T06:00:00Z", end="2026-03-15T07:00:00Z", hosts=0)["usual"]["hours_compared"] == 0
        # Week after fall back: 7 AM EST compares with 7 AM EDT four weeks earlier (an hour earlier in UTC).
        fall = client.get("/api/overview", start="2026-11-02T12:00:00Z", end="2026-11-02T13:00:00Z", hosts=0)["usual"]
        assert (fall["hours_compared"], fall["usual_bytes"], fall["change_percent"]) == (1, 500, 100.0)
        # Repeated 1 AM on fall-back day is skipped, both as the current hour and as a prior week.
        assert client.get("/api/overview", start="2026-11-01T05:00:00Z", end="2026-11-01T07:00:00Z", hosts=0)["usual"]["hours_compared"] == 0
        after_fall = client.get("/api/overview", start="2026-11-08T06:00:00Z", end="2026-11-08T07:00:00Z", hosts=0)["usual"]
        assert (after_fall["hours_compared"], after_fall["usual_bytes"]) == (1, 500)
    finally:
        flows("""ALTER TABLE heavyflow.zone_hourly DELETE WHERE hour < {first:DateTime('UTC')} SETTINGS mutations_sync = 2;
            ALTER TABLE heavyflow.exporter_hourly DELETE WHERE hour < {first:DateTime('UTC')} SETTINGS mutations_sync = 2""", first=FIRST.strftime("%F %T"))


def test_double_counting_is_only_suspected_where_the_gateway_routes(client: Client, settings: Settings, other_client: Callable[[Settings], Client]) -> None:
    ask = {"a": "network:storage", "b": "network:docker"}
    assert client.get("/api/explore", **ask)["double_counting"] == {"possible": False, "bytes": 0}  # both routed by the switches
    unsure = other_client(replace(settings, hosts_file="")).get("/api/explore", **ask)
    assert unsure["double_counting"] == {"possible": True, "bytes": unsure["total"]["bytes"]}
    once = client.get("/api/explore", a="network:guest", b="network:docker")
    assert once["status"] == "ok" and not once["double_counting"]["possible"]  # one end is behind the gateway
    maybe = client.get("/api/explore", a="network:default", b="network:docker")
    assert maybe["double_counting"]["bytes"] == maybe["total"]["bytes"] > 0


def test_shares_and_sampling_without_packets_or_samples() -> None:
    assert Sum(bytes_ab=5, records=1).sampling() == {
        "estimated": False, "samples": 0, "one_in": None, "bytes_error_percent": 0.0, "packets_error_percent": None, "low_confidence": False, "lower_bound": False}
    assert Sum(bytes_ab=5, records=1, top_rate=4096).sampling(True)["lower_bound"] is False
    assert Sum(bytes_ab=5, records=1, top_rate=4096).sampling()["one_in"] == 1


def test_a_share_of_nothing_is_not_an_error(client: Client, flows: Callable[..., str]) -> None:
    at = END - timedelta(minutes=30)
    try:
        flows("""INSERT INTO default.flows (TimeReceived, SamplingRate, ExporterAddress, ExporterRole, SrcAddr, SrcNetName, DstAddr, DstNetName, EType, Proto, Bytes, Packets)
            VALUES ({at:DateTime('UTC')}, 4096, toIPv6('192.0.2.2'), 'switch', toIPv6('10.200.7.1'), 'nothing', toIPv6('10.200.7.2'), 'nothing', 2048, 6, 100, 0),
            ({at:DateTime('UTC')}, 4096, toIPv6('192.0.2.2'), 'switch', toIPv6('10.200.7.3'), 'nothing', toIPv6('10.200.7.4'), 'nothing', 2048, 6, 0, 1)""", at=at.strftime("%F %T"))
        for a, unit, share in (("10.200.7.1", "bytes", 100), ("10.200.7.1", "packets", None), ("10.200.7.3", "bytes", None), ("10.200.7.3", "packets", 100)):
            assert client.get("/api/explore", a=f"ip:{a}", unit=unit, start=END - timedelta(hours=1))["groups"][0]["share_percent"] == share
    finally:
        for table, column in (("default.flows", "SrcNetName"), ("heavyflow.flows_counted", "src_zone"), ("heavyflow.endpoint_hourly", "src_zone"), ("heavyflow.zone_hourly", "src_zone")):
            flows(f"ALTER TABLE {table} DELETE WHERE {column} = 'nothing' SETTINGS mutations_sync = 2")


def test_an_uncounted_exporter_shows_what_it_sent(client: Client, flows: Callable[..., str]) -> None:
    since = END - timedelta(days=1)
    sent = int(flows("SELECT sum(Bytes * SamplingRate) FROM default.flows WHERE ExporterAddress = toIPv6('192.0.2.1') AND TimeReceived >= {a:UInt32} AND TimeReceived < {b:UInt32}", a=int(since.timestamp()), b=int(END.timestamp())))
    for source in ("hourly", "raw"):
        alone = client.get("/api/explore", exporter="192.0.2.1", start=since, end=END, source=source)
        assert alone["total"]["bytes"] == sent > 0 and "Gateway" in note(alone, "not_counted")
        if source == "raw":
            assert alone["source"]["table"] == "heavyflow.flows_classified"
    everything, switches = client.get("/api/explore", start=since, end=END), client.get("/api/explore", exporter=["192.0.2.2", "192.0.2.3"], start=since, end=END)
    assert "not_counted" not in codes(everything) and everything["total"]["bytes"] == switches["total"]["bytes"]
    assert client.get("/api/explore", exporter=["192.0.2.2", "192.0.2.3"], start=since, end=END, source="raw")["source"]["table"] == "heavyflow.flows_counted"


def test_raw_hours_of_an_uncounted_exporter_come_from_raw(client: Client, flows: Callable[..., str]) -> None:
    try:
        flows("""INSERT INTO default.flows (TimeReceived, SamplingRate, ExporterAddress, ExporterRole, SrcAddr, SrcNetName, DstAddr, DstNetName, EType, Proto, Bytes, Packets)
            SELECT toDateTime({end:UInt32}) - ago * 3600 + second, 1, toIPv6('192.0.2.5'), 'gateway', toIPv6('10.200.0.5'), 'servers', toIPv6('10.200.0.6'), 'servers', 2048, 6, 1, 1
            FROM (SELECT arrayJoin([3, 2, 1]) AS ago, arrayJoin([60, 3570]) AS second)""", end=int(END.timestamp()))
        flows("ALTER TABLE default.flows DELETE WHERE ExporterAddress = toIPv6('192.0.2.5') AND TimeReceived >= toDateTime({a:UInt32}) AND TimeReceived < toDateTime({a:UInt32}) + 3600 SETTINGS mutations_sync = 2", a=int((END - timedelta(hours=2)).timestamp()))
        for source, middle in (("hourly", 2), ("raw", None)):
            answer = client.get("/api/explore", exporter="192.0.2.5", start=END - timedelta(hours=3), end=END, source=source, a="network:servers", b="network:servers", direction="a_to_b")
            assert answer["total"]["a_to_b"]["track"] == [2, middle, 2], source
    finally:
        for table in ("default.flows", *(f"heavyflow.{t}_hourly" for t in ("exporter", "zone", "endpoint"))):
            flows(f"ALTER TABLE {table} DELETE WHERE {'ExporterAddress' if table == 'default.flows' else 'exporter'} = toIPv6('192.0.2.5') SETTINGS mutations_sync = 2")
