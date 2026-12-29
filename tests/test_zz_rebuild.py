"""Runs last (by its name): it replaces the tables of the test server that all tests share."""

import json

import pytest

from app.store import Config
from tests.conftest import ROOT


def test_an_interrupted_rebuild_never_loses_the_hour(clickhouse, tmp_path, monkeypatch):
    from app import backup, counting
    from app.store import Store, enqueue

    def ch(sql, **params):
        return clickhouse(sql, **params).strip()

    ch("DROP DATABASE IF EXISTS heavyflow SYNC")
    ch("DROP DATABASE default SYNC")
    ch("CREATE DATABASE default")
    for name in ("dev/flows.sql", "sql/rollup.sql"):
        ch((ROOT / name).read_text())
    ch(ch((ROOT / "sql/classified.sql").read_text()))
    ch("CREATE USER IF NOT EXISTS heavyflow_reader")
    hour = int(ch("SELECT toUnixTimestamp(toStartOfHour(now()))")) - 3 * 3600
    owner = dict(kind="main", device="a", address="192.0.2.1", role="switch", start=hour, networks=[], broadcast=[])
    counting.install(ch, [[hour, [owner]]], [])
    ch(f"""INSERT INTO default.flows_test_raw (TimeReceived, SamplingRate, ExporterAddress, ExporterName, ExporterRole,
               SrcAddr, DstAddr, EType, Proto, SrcPort, DstPort, Bytes, Packets)
           SELECT toDateTime({hour}) + number, 16394, toIPv6('192.0.2.1'), 'a', 'switch', toIPv6('192.168.1.1'),
               toIPv6('192.168.1.2'), 2048, 6, 50000, 443, 100, 1 FROM numbers(1000)""")

    def totals():
        return {ch(f"SELECT sum(bytes) FROM heavyflow.{table} WHERE {time} >= toDateTime({hour})") for table, time in (
            ("endpoint_hourly", "hour"), ("zone_hourly", "hour"), ("flows_counted", "TimeReceived"), ("flows_classified", "TimeReceived"))}

    assert totals() == {"1639400000"}
    config = Config(networks=[dict(id="lan", name="Office", cidrs=["192.168.1.0/24"])],
                    devices=[dict(id="a", name="a", address="192.0.2.1", role="switch", enabled=True, rate_mode="override", rate=10)])
    key = config.networks[0].key
    assert ch("SELECT DISTINCT src_zone FROM heavyflow.zone_hourly") == "unmapped"
    store, state = Store(tmp_path), {}
    with store.transaction() as db:
        number = enqueue(db, "rebuild", 1, {"from": counting.stamp(hour) + "Z", "to": counting.stamp(hour + 3600) + "Z"})

    def job():
        with store.transaction(write=False) as db:
            return db.execute("SELECT * FROM jobs WHERE id=?", (number,)).fetchone()

    def cut(sql, **params):  # stops between the DELETE and the INSERT
        if "INSERT INTO heavyflow.flows_in" in sql:
            ch(sql.split("INSERT INTO heavyflow.flows_in")[0], **params)
            raise ValueError
        return ch(sql, **params)

    with pytest.raises(ValueError):
        counting.rebuild(cut, store, job(), state, config)
    assert state["writing_hour"] == hour and "0" in totals()
    config.networks.clear()  # A later save cannot change the hour in flight.
    with store.transaction(write=False) as db:
        state = json.loads(db.execute("SELECT snapshot FROM worker").fetchone()[0])
    # Observe every committed boundary, as a new worker would after a crash.
    from contextlib import contextmanager
    transaction = store.transaction

    @contextmanager
    def observed(*args, **kwargs):
        with transaction(*args, **kwargs) as db:
            yield db
        with transaction(write=False) as db:
            saved = json.loads(db.execute("SELECT snapshot FROM worker").fetchone()[0])
            if "writing_hour" not in saved:
                assert "replay" not in saved and "replay_policy" not in saved
                assert saved["corrections"] == state["corrections"]
                progress = db.execute("SELECT step,percent FROM jobs WHERE id=?", (number,)).fetchone()
                assert tuple(progress) == (counting.stamp(hour + 3600), 100)

    with monkeypatch.context() as patch:
        patch.setattr(store, "transaction", observed)
        assert counting.rebuild(ch, store, job(), state, config) is None
    for table in ("zone_hourly", "endpoint_hourly", "flows_counted", "flows_classified"):
        assert ch(f"SELECT DISTINCT src_zone FROM heavyflow.{table}") == key
    assert ch("SELECT countIf(SrcNetRole != '' OR SrcNetName != '') FROM default.flows") == "0"
    assert not counting.corrected(state["corrections"], hour + 3600)
    assert totals() == {"1000000"} and "writing_hour" not in state
    # The hour that a restore left for later gets its counted flows again.
    ch("TRUNCATE TABLE heavyflow.flows_counted")
    later = {"args": json.dumps({"hour": hour})}

    def down(sql, **params):
        raise ValueError

    with pytest.raises(ValueError):
        backup.follow_up(down, store, state, later, 30)
    assert "writing_hour" not in state  # nothing was deleted, so the hour stays readable
    backup.follow_up(ch, store, state, later, 30)
    assert totals() == {"1000000"} and "writing_hour" not in state
