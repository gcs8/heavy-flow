"""Boundaries between managed settings and the collector."""

import json

import pytest

from app.collector import render
from app.store import Config


def test_labels_are_data_and_disabled_senders_are_absent():
    label = '"}, "clickhousedb": {}, "x": "${HOME} -- ; DROP TABLE flows'
    config = Config(devices=[dict(id="a", name=label, address="::ffff:192.0.2.1", role="switch",
                                  enabled=True, rate_mode="override", rate=7),
                             dict(id="b", name="off", address="192.0.2.2", role="gateway")],
                    networks=[dict(id="lan", name=label, cidrs=["192.0.2.0/24"])])
    data = json.loads(render(config, "test"))
    assert data["clickhousedb"]["servers"] == ["clickhouse:9000"]
    exporters = data["metadata"]["providers"][0]["exporters"]
    assert list(exporters) == ["192.0.2.1/32"] and exporters["192.0.2.1/32"]["name"] == label
    assert data["core"] == {"override-sampling-rate": {"192.0.2.1/32": 7}, "default-sampling-rate": {}}
    assert data["networks"]["networks"]["192.0.2.0/24"]["name"] == label


def test_discovery_reports_deltas_not_lifetime_totals_or_stale_devices():
    from app.discovery import observe

    state = {}
    raw = b'\n'.join([b'akvorado_outlet_core_received_flows_total{exporter="192.0.2.1"} 20',
                      b'akvorado_outlet_flow_decoder_netflow_packets_total{exporter="::ffff:192.0.2.1",version="10"} 20',
                      b'akvorado_outlet_core_flows_errors_total{error="metadata missing",exporter="192.0.2.1"} 20'])
    observe(raw, "first", state, [], 100)
    assert state["unknown"][0]["records_per_s"] is None
    observe(raw.replace(b" 20", b" 30"), "first", state, [], 105)
    assert state["unknown"] == [dict(address="192.0.2.1", first_seen=105, last_seen=105, protocols=["IPFIX"],
                                     records_per_s=2, reason="metadata missing")]
    observe(raw, "second", state, [], 110)
    assert state["unknown"][0]["records_per_s"] is None
    observe(raw, "second", state, [], 90000)
    assert state["unknown"] == []


def test_read_time_labels_are_bound_even_with_sql_syntax(clickhouse):
    from app.clickhouse import Params, encode, named_zones

    params = Params()
    label = "Home'); DROP TABLE flows; -- \\"
    sql = named_zones("SELECT src_zone FROM heavyflow.flows_classified", params, [("hf:one", label)])
    # An isolated source, independent of the shared flow fixtures.
    sql = sql.replace("heavyflow.flows_classified", "(SELECT 'hf:one' AS src_zone, 'internet' AS dst_zone)")
    assert label not in sql
    assert clickhouse(sql + " FORMAT TSVRaw", **{k: encode(v) for k, v in params.values.items()}).strip() == label


def test_alerts_and_oidc_refuse_local_or_mixed_dns_answers(monkeypatch):
    import socket
    import pytest
    from app.oidc import public_socket

    for address in ("127.0.0.1", "::ffff:127.0.0.1", "::1", "169.254.169.254", "fe80::1", "0.1.2.3",
                    "255.255.255.255", "224.0.0.1", "fd00:ec2::254", "64:ff9b::1", "2002:7f00:1::",
                    "::127.0.0.1", "2001::1", "168.63.129.16", "::ffff:0:127.0.0.1"):
        replies = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ("192.168.1.2", address)]
        monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kw: replies)
        with pytest.raises(OSError, match="Disallowed"):
            public_socket(("alerts.example", 443), 1)


def test_owner_cutoffs_and_inside_broadcast_on_clickhouse(clickhouse):
    from app.counting import expression, timeline

    start = "2026-01-01T00:00:00Z"
    after = "2026-01-01T01:00:00Z"
    config = Config(devices=[dict(id=role, name=role, address=f"192.0.2.{i}", enabled=True, role=role)
                             for i, role in enumerate(("switch", "gateway", "hypervisor"), 1)],
                    networks=[dict(id="vm", name="Guest's network", kind="vms", cidrs=["192.0.2.0/25"])],
                    counting={"main": [{"device": "switch", "from": start}],
                              "internet": {"device": "gateway", "from": after},
                              "inside": [{"device": "hypervisor", "from": after, "networks": ["vm"]}]})
    sql = expression(timeline([], config, 0))
    key = config.networks[0].key
    rows = clickhouse(f"""WITH toDateTime('2026-01-01 00:00:00', 'UTC') + (number % 2)*3600 AS TimeReceived,
        toIPv6(concat('192.0.2.', toString(1 + intDiv(number, 2)))) AS ExporterAddress,
        if(number < 2 OR number >= 6, 'switch', if(number < 4, 'gateway', 'hypervisor')) AS ExporterRole,
        '{key}' AS src_zone, if(number < 4, 'internet', src_zone) AS dst_zone,
        [src_zone, dst_zone] AS zones, has(zones, 'internet') AS is_internet, 'egress' AS FlowDirection,
        toIPv6('192.0.2.126') AS DstAddr
        SELECT {sql}, {sql.replace('DstAddr', "toIPv6('192.0.2.127')")} FROM numbers(8) ORDER BY number""")
    assert rows.splitlines() == ["1\t1", "0\t0", "0\t0", "1\t1", "0\t0", "1\t0", "0\t0", "0\t0"]


def test_a_second_save_does_not_cancel_a_later_handoff(clickhouse):
    from app.counting import epoch, expression, timeline
    from app.store import Owner

    def at(hour):
        return f"2026-01-01T{hour:02}:00:00Z"

    config = Config(devices=[dict(id=str(i), name=str(i), address=f"192.0.2.{i}", enabled=True,
                                  role="gateway" if i == 3 else "switch") for i in (1, 2, 3)],
                    counting={"main": [{"device": "1", "from": at(9)}]})
    old = timeline([], config, epoch(at(9)))
    config.counting.main = [Owner.model_validate({"device": "2", "from": at(15)})]
    planned = timeline(old, config, epoch(at(10)))
    config.counting.internet = Owner.model_validate({"device": "3", "from": at(12)})
    history = timeline(planned, config, epoch(at(10)) + 3599)
    query = f"""WITH toDateTime('{at(10)[:10]} 10:00:00','UTC') + intDiv(number,3)*3600 AS TimeReceived,
        toIPv6(concat('192.0.2.',toString(number%3+1))) AS ExporterAddress, 'switch' AS ExporterRole,
        0 AS is_internet, ['lan'] AS zones SELECT sumIf(number%3+1,{expression(history)})
        FROM numbers(18) GROUP BY TimeReceived ORDER BY TimeReceived"""
    assert clickhouse(query).splitlines() == ["1", "1", "1", "1", "1", "2"]


def test_inside_handover_is_per_host(clickhouse):
    from app.counting import epoch, expression, timeline

    def host(device, hour):
        return {"device": device, "from": f"2026-01-01T{hour}:00:00Z", "networks": ["vm", "pods"]}

    config = Config(devices=[dict(id=d, name=d, address=f"192.0.2.{d}", enabled=True, role="hypervisor")
                             for d in ("1", "2", "3")],
                    networks=[dict(id=k, name=k, kind=kind, cidrs=[f"192.0.{i}.0/24"])
                              for i, k, kind in [(2, "vm", "vms"), (3, "pods", "pods")]],
                    counting={"inside": [host("1", 10), host("2", 12)]})
    start = epoch(host("1", 10)["from"])
    old = timeline([], config, start - 3600)
    # Replace the first host before the second starts. Both networks move together.
    config = Config(devices=config.devices, networks=config.networks,
                    counting={"inside": [host("3", 11), host("2", 12)]})
    history = timeline(old, config, start)
    vm, pods = config.networks
    rows = clickhouse(f"""WITH toDateTime({start}) + intDiv(number,3)*3600 AS TimeReceived,
        toIPv6(concat('192.0.2.', toString(number%3+1))) AS ExporterAddress,
        '{vm.key}' AS src_zone, '{pods.key}' AS dst_zone, 'egress' AS FlowDirection,
        toIPv6('192.0.3.1') AS DstAddr
        SELECT {expression(history)} FROM numbers(9) ORDER BY number""")
    assert rows.splitlines() == list("100" "001" "011")


def test_changes_in_the_reload_hour_expire_together(clickhouse):
    from app.counting import HOUR, epoch, expression, timeline

    then = "2026-01-01T09:00:00Z"
    start = epoch(then)
    config = Config(devices=[dict(id="h", name="host", role="hypervisor", enabled=True, address="192.0.2.1")],
                    networks=[dict(id="vm", name="Guest", kind="vms", cidrs=["10.0.1.0/24"])],
                    counting={"inside": [{"device": "h", "networks": ["vm"], "from": then}]})
    old = timeline([], config, start)
    config.devices[0].address = "192.0.2.2"
    config.networks[0].cidrs = ["10.0.2.0/24"]
    history = timeline(old, config, start + HOUR)
    sql = expression(history)
    # Old sender, new sender, old and new broadcast. Both senders count for
    # one hour, neither broadcast counts during the transition.
    rows = clickhouse(f"""WITH toDateTime({start}) + intDiv(number,4)*3600 AS TimeReceived,
        toIPv6(if(number%4=0,'192.0.2.1','192.0.2.2')) AS ExporterAddress,
        '{config.networks[0].key}' AS src_zone, src_zone AS dst_zone, 'egress' AS FlowDirection,
        toIPv6(multiIf(number%4=2,'10.0.1.255',number%4=3,'10.0.2.255','10.0.1.1')) AS DstAddr
        SELECT {sql} FROM numbers(12) ORDER BY number""")
    assert rows.splitlines() == list("1000" "1100" "0110")


def test_only_confirmed_netflow_v5_suggests_an_override():
    from app.discovery import observe, sampling

    config = Config(devices=[dict(id=str(i), name=str(i), enabled=True, role="switch", address=f"192.0.2.{i}")
                             for i in range(1, 7)])
    metrics = b"""akvorado_outlet_flow_decoder_netflow_packets_total{exporter="192.0.2.1",version="5"} 1
akvorado_outlet_flow_decoder_netflow_packets_total{exporter="192.0.2.2",version="5"} 1
akvorado_outlet_flow_decoder_sflow_flows_total{exporter="192.0.2.3"} 1
akvorado_outlet_flow_decoder_netflow_packets_total{exporter="192.0.2.4",version="10"} 1
akvorado_outlet_flow_decoder_netflow_packets_total{exporter="192.0.2.5",version="5"} 1
akvorado_outlet_flow_decoder_netflow_packets_total{exporter="192.0.2.5",version="9"} 1"""
    state = {}
    observe(metrics, "first", state, config.devices, 100)
    rates = dict(zip((d.address for d in config.devices), [16394, 10, 32768, 16394, 16394, 16394]))
    sampling(state, config.devices, rates)
    assert [d["rate_hint"] for d in state["devices"] if "rate_hint" in d] == [{"from": 16394, "to": 10}]
    assert [d["id"] for d in state["devices"] if d.get("rate_warning")] == ["5", "6"]
    assert not json.loads(render(config, "test"))["core"]["override-sampling-rate"]
    # A restart does not turn mixed evidence into a v5-only exporter.
    observe(metrics.replace(b'version="9"} 1', b'version="9"} 0'), "next", state, config.devices, 120)
    rates["192.0.2.1"] = 32768
    sampling(state, config.devices, rates)
    assert [d["rate_hint"] for d in state["devices"] if "rate_hint" in d] == [{"from": 32768, "to": 1}]
    # The v9 counter does not advance. Yesterday's v9 cannot hide today's v5 hint.
    observe(metrics.replace(b'version="9"} 1', b'version="9"} 0').replace(b'version="5"} 1', b'version="5"} 2'),
            "next", state, config.devices, 86600)
    sampling(state, config.devices, rates)
    assert state["devices"][4]["rate_hint"] == {"from": 16394, "to": 10}


def test_running_hour_waits_without_owning_the_writer(tmp_path, monkeypatch):
    from app import counting, worker
    from app.store import Store, enqueue

    store = Store(tmp_path)
    start = counting.epoch("2026-01-01T10:00:00Z")
    monkeypatch.setattr(counting.time, "time", lambda: start + 600)
    with store.transaction() as db:
        number = enqueue(db, "rebuild", 1, {"from": "2026-01-01T10:00:00Z", "to": "2026-01-01T11:00:00Z"})
        db.execute("UPDATE jobs SET state='done' WHERE kind='backup'")
        job = worker.claim(db)
    counting.rebuild(None, store, job, {}, Config())
    with store.transaction() as db:
        backup = enqueue(db, "backup", 1, {})
        assert worker.claim(db)["id"] == backup
        monkeypatch.setattr(counting.time, "time", lambda: start + 4500)
        assert worker.claim(db)["id"] == backup  # a crash must resume the writer first
        db.execute("UPDATE jobs SET state='done' WHERE id=?", (backup,))
        assert worker.claim(db)["id"] == number


def test_rebuild_edges(tmp_path, monkeypatch):
    from app import counting, worker
    from app.store import Store, enqueue

    store, hour, asked = Store(tmp_path), counting.epoch("2026-01-31T10:00:00Z"), []
    monkeypatch.setattr(counting, "recorded", lambda ch, first, end: asked.append((first, end)) or [])

    def rebuild(first, end, now):
        monkeypatch.setattr(counting.time, "time", lambda: now)
        with store.transaction() as db:
            db.execute("UPDATE jobs SET state='done' WHERE kind!='rebuild'")
            number = enqueue(db, "rebuild", 1, {"from": counting.stamp(first) + "Z", "to": counting.stamp(end) + "Z"})
            job = db.execute("SELECT * FROM jobs WHERE id=?", (number,)).fetchone()
        return counting.rebuild(None, store, job, {}, Config())

    # The page asked at 9:58 for all 30 days. The backup before it ended after 10:00.
    error = rebuild(hour - 30 * 86400 + 2 * 3600, hour, hour + 10)
    assert error is counting.WAITING and asked[0][0] >= counting.safe_start(30)
    error = rebuild(hour - 40 * 86400, hour - 35 * 86400, hour + 10)
    assert "raw retention" in error
    # The hour stays closed until its new totals are checked.
    state = {}
    with pytest.raises(ValueError), counting.writing(store, state, hour):
        raise ValueError
    with store.transaction(write=False) as db:
        assert json.loads(db.execute("SELECT snapshot FROM worker").fetchone()[0])["writing_hour"] == hour


def test_a_waiting_rebuild_uses_the_settings_of_its_hour(tmp_path, monkeypatch):
    from app import worker
    from app.store import Store, enqueue

    store, used = Store(tmp_path), []
    monkeypatch.setattr(worker, "execute", lambda store, job, config, state: used.append(config.max_queries))
    monkeypatch.setattr(worker, "schedule", lambda *_: None)
    with store.transaction() as db:
        version = store.current(db)[0]
        db.execute("UPDATE jobs SET state='done'")
        number = enqueue(db, "rebuild", version, {})
        db.execute("UPDATE jobs SET step='2026-01-01 10:00:00' WHERE id=?", (number,))
        store.save(db, "test", version, {"max_queries": 5}, False)
        db.execute("UPDATE jobs SET state='done' WHERE kind='apply'")
    # Saved, but not applied yet or rolled back: the hour is counted with what is in force.
    for applied, expected in ((version, 3), (version + 1, 5)):
        with store.transaction() as db:
            db.execute("UPDATE worker SET snapshot=json_object('applied_version',?)", (applied,))
            db.execute("UPDATE jobs SET state='done' WHERE id!=?", (number,))
            db.execute("UPDATE jobs SET state='waiting' WHERE id=?", (number,))
        worker.tick(store)
        assert used.pop() == expected


def test_rebuilt_vm_range_uses_the_old_host_and_the_new_broadcast(clickhouse):
    from app.counting import adjustments, corrected, expression, timeline

    config = Config(devices=[dict(id="h", name="host", role="hypervisor", enabled=True, address="192.0.2.1")],
                    networks=[dict(id="vm", name="Guests", kind="vms", cidrs=["10.2.0.0/24"]),
                              dict(id="new", name="Other", cidrs=["10.2.1.0/25"])],
                    counting={"inside": [{"device": "h", "networks": ["vm"], "from": "1970-01-01T01:00:00Z"}]})
    history = timeline([], config, 0)
    vm, other = config.networks
    other.kind = "vms"
    config.counting.inside[0].networks.append(other.id)
    changes = corrected([], 0, {3600: adjustments(config)})
    sql = expression(history, changes)
    rows = clickhouse(f"""WITH toDateTime(intDiv(number,2)*3600) AS TimeReceived,
        toIPv6('192.0.2.1') AS ExporterAddress, 'egress' AS FlowDirection,
        '{vm.key}' AS src_zone, '{other.key}' AS dst_zone, toIPv6(if(number%2,'10.2.1.127','10.2.1.5')) AS DstAddr
        SELECT {sql} FROM numbers(6) ORDER BY number""")
    # No earlier owner; only non-broadcast traffic in the rebuilt hour; later hour untouched.
    assert rows.splitlines() == list("00" "10" "00")


def test_rebuilt_networks_and_rates_stay_in_their_hour(clickhouse):
    from app.counting import adjustments, corrected, replacements

    config = Config(networks=[dict(id="lan", name="Office", cidrs=["10.0.0.0/8", "fd00::/8"]),
                              dict(id="vm", name="Guest", cidrs=["10.0.1.0/24", "fd00:1::/64"])],
                    devices=[dict(id="a", name="Test", role="switch", enabled=True, address="192.0.2.1",
                                  rate_mode="override", rate=10)])
    corrections = corrected([], 0, {3600: adjustments(config)})
    corrections = corrected(corrections, 0, {7200: adjustments(Config())})  # remove both ranges
    query = f"""SELECT SrcNetRole, DstNetRole, DstNetName, sum(Bytes * SamplingRate) FROM (
        SELECT * REPLACE ({replacements(corrections)}) FROM (
            SELECT toDateTime(number*3600) AS TimeReceived, toIPv6('192.0.2.1') AS ExporterAddress,
                   toIPv6('::ffff:10.0.1.2') AS SrcAddr, toIPv6('fd00:1::2') AS DstAddr,
                   '' AS SrcNetRole, '' AS DstNetRole, '' AS SrcNetName, 'old' AS DstNetName,
                   toUInt64(1) AS SamplingRate, toUInt64(100) AS Bytes FROM numbers(3)))
        GROUP BY TimeReceived, SrcNetRole, DstNetRole, DstNetName ORDER BY TimeReceived"""
    key = config.networks[1].key
    assert clickhouse(query).splitlines() == ["\t\told\t100", f"{key}\t{key}\t\t1000", "\t\t\t100"]


def test_network_families_do_not_cross(clickhouse):
    from app.counting import zone
    from app.store import Network

    v4 = Network(id="a", name="A").key
    v6 = Network(id="b", name="B").key
    for ranges in ({"::/0": v6}, {"::/64": v6}, {"0.0.0.0/0": v4}, {"::/0": v6, "0.0.0.0/0": v4}):
        sql = zone("ip", ranges)
        rows = clickhouse(f"""WITH toIPv6(if(number=0, '::ffff:8.8.8.8', '::2')) AS ip
                             SELECT {sql} FROM numbers(2) ORDER BY number""")
        assert rows.splitlines() == [ranges.get("0.0.0.0/0", ""), v6 if v6 in ranges.values() else ""]


def test_inside_broadcast_follows_the_winning_prefix(clickhouse):
    from app.counting import adjustments, decision, policy

    config = Config(devices=[dict(id="h", name="H", role="hypervisor", enabled=True, address="192.0.2.1")],
                    networks=[dict(id="vm", name="VM", kind="vms", cidrs=["10.0.0.0/24", "10.0.0.255/32",
                                  "10.0.1.0/24", "10.0.1.254/31", "10.0.2.0/24", "fd00::/64"])],
                    counting={"inside": [{"device": "h", "networks": ["vm"], "from": "1970-01-01T00:00:00Z"}]})
    rules, legacy = policy(config), policy(config)
    del legacy[0]["device"]  # Older snapshots must still count by address.
    for owners, changes in ((rules, None), (rules, adjustments(config)), (legacy, adjustments(config))):
        sql = decision(owners, 0, changes)
        rows = clickhouse(f"""WITH toIPv6('192.0.2.1') AS ExporterAddress, 'egress' AS FlowDirection,
            '{config.networks[0].key}' AS src_zone, src_zone AS dst_zone,
            toIPv6(['10.0.0.255','10.0.1.255','10.0.2.255','fd00::ffff:ffff:ffff:ffff'][number+1]) AS DstAddr
            SELECT {sql} FROM numbers(4) ORDER BY number""")
        assert rows.splitlines() == list('1101')


def test_orphan_network_key_never_reaches_the_page(clickhouse):
    from app.clickhouse import Params, encode, named_zones

    params = Params()
    sql = named_zones("SELECT src_zone,dst_zone FROM heavyflow.flows_classified", params, [])
    sql = sql.replace("heavyflow.flows_classified", "(SELECT 'hf:lost' AS src_zone, 'internet' AS dst_zone)")
    assert clickhouse(sql, **{k: encode(v) for k, v in params.values.items()}).strip() == "Removed network\tinternet"


def test_collector_does_not_match_mapped_ipv4_to_ipv6_defaults():
    from ipaddress import ip_address, ip_network

    config = Config(networks=[dict(id="low", name="Low", cidrs=["::/64"]),
                              dict(id="rest", name="Other", cidrs=["::/0"])])
    networks = json.loads(render(config, "test"))["networks"]["networks"]

    def lookup(address):
        return max(((block.prefixlen, networks[str(block)]["name"]) for block in map(ip_network, networks)
                    if ip_address(address) in block), default=(0, None))[1]

    assert lookup("::ffff:8.8.8.8") is None
    assert lookup("::2") == "Low" and lookup("fd00::1") == "Other"


def test_backup_summary_uses_one_table_and_handles_older_archives(tmp_path):
    import sqlite3
    from contextlib import closing
    from app.backup import contents

    with closing(sqlite3.connect(tmp_path / "settings.db")) as db, db:
        db.execute("CREATE TABLE config(version,document)")
        db.execute("INSERT INTO config VALUES(1,?)", (json.dumps({"networks": [{}, {}], "devices": [{}]}),))
    days = tmp_path / "days.tsv"
    days.write_text("zone_hourly\t1\t12\nendpoint_hourly\t1\t12\nexporter_hourly\t1\t12\n")
    assert contents(tmp_path, 1) == {"devices": 1, "networks": 2, "records": 12}
    days.write_text(days.read_text() + "history\t3\t1000\nhistory\t1\t2000\n")
    assert contents(tmp_path, 2) == {"devices": 1, "networks": 2, "records": 12, "hours": 4, "bytes": 3000}
