"""Every number against a brute-force count over the raw flows, in plain Python."""

from __future__ import annotations

import ipaddress
import json
import random
from collections import defaultdict
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest

from tests.conftest import END, FIRST, HOSTS, NASTY, Client

ALIASES = {a: h["name"] for h in HOSTS["hosts"] for a in h["addresses"]}
ITEMS = [
    "network:storage", "network:docker", "network:servers", "network:default", "network:internet", f"network:{NASTY}", "ip:10.200.4.17", "ip:10.200.1.60",
    "ip:10.200.1.0/28", "ip:10.200.0.0/22", "ip:10.0.0.0/8", "ip:::/127", "host:nas", "host:plex", "as:1001", "as:64500",
]
RAW_ITEMS = [*ITEMS, "ip:198.51.100.41", "ip:32.0.0.0/3", "ip:0.0.0.0/0", "ip:::/0"]


@pytest.fixture(scope="module")
def counted(flows: Callable[..., str]) -> list[dict[str, Any]]:
    """Raw flows that count: the zone, port and side are the view's, which dev/view.sql checks."""
    text = flows("""SELECT intDiv(toUnixTimestamp(TimeReceived), 3600) * 3600 AS hour, replaceOne(IPv6NumToString(exporter), '::ffff:', '') AS exporter,
        IPv6NumToString(src) AS s, IPv6NumToString(dst) AS d, src_as, dst_as, src_zone, dst_zone, proto, service_port, toString(service_side) AS side, client_port,
        bytes, packets, max_rate FROM heavyflow.flows_classified WHERE counted FORMAT JSONEachRow""")
    rows = [json.loads(line) for line in text.splitlines()]
    raw = flows("SELECT sum(Bytes * SamplingRate), count() FROM default.flows WHERE ExporterRole = 'switch'").split()
    assert [sum(r["bytes"] for r in rows), len(rows)] == [int(v) for v in raw]
    for row in rows:
        for end, number, zone in (("s", "src_as", "src_zone"), ("d", "dst_as", "dst_zone")):
            address = ipaddress.ip_address(row[end])
            row[end] = {"ip": address, "plain": str(address.ipv4_mapped or address), "as": row[number], "zone": row[zone]}
    return rows


def hits(item: str, end: dict[str, Any]) -> bool:
    kind, value = item.lstrip("-+").split(":", 1)
    if kind == "network":
        return end["zone"] == value
    if kind == "as":
        return end["zone"] == "internet" and end["as"] == int(value)
    if kind == "host":
        return ALIASES.get(end["plain"]) == value
    block = ipaddress.ip_network(value)
    if block.version == 4:
        block = ipaddress.ip_network(f"::ffff:{block.network_address}/{block.prefixlen + 96}")
    return end["ip"] in block


def on_side(items: list[str], end: dict[str, Any]) -> bool:
    wanted = [i for i in items if i[0] not in "-+"]
    return (not wanted or any(hits(i, end) for i in wanted)) and all(hits(i, end) for i in items if i[0] == "+") and not any(hits(i, end) for i in items if i[0] == "-")


def name_of(end: dict[str, Any], single: bool, raw: bool) -> str:
    if end["zone"] == "internet" and not (single and raw):
        return f"as:{end['as']}"
    return f"ip:{end['plain']}" if single or end["plain"] not in ALIASES else f"host:{ALIASES[end['plain']]}"


def group_keys(group: dict[str, Any], by: str, both: bool) -> Any:
    if by in ("service", "client_port"):
        return group["port"] or 0, group["protocol"]
    if by == "peer":
        return group["peer"]["item"], group["service"]["port"] or 0, group["service"]["protocol"]
    if by == "pair":
        ends = (group["a"]["item"], group["b"]["item"])
        return frozenset(ends) if both else ends
    return frozenset((group["a"], group["b"])) if by == "network_pair" else group["item"]


PROTOCOL = {1: "ICMP", 6: "TCP", 17: "UDP", 58: "ICMPv6"}


def expected(rows: list[dict[str, Any]], q: dict[str, Any], raw: bool) -> dict[str, Any]:
    a, b, by = q["a"], q["b"], q["by"]
    unit = "packets" if q["unit"] == "packets" else "bytes"
    out: dict[str, Any] = {"total": defaultdict(int), "groups": defaultdict(int), "ab": defaultdict(int), "ba": defaultdict(int)}
    for r in rows:
        if not q["start"].timestamp() <= r["hour"] < q["end"].timestamp():
            continue
        if q["service"] and not any(r["service_port"] == int(s.split("/")[0]) and s.split("/")[1:] in ([], [PROTOCOL[r["proto"]].lower()]) for s in q["service"]):
            continue
        if q["protocol"] and PROTOCOL[r["proto"]].lower()[:4] not in q["protocol"] or q["exporter"] and r["exporter"] not in q["exporter"]:
            continue
        there, back = on_side(a, r["s"]) and on_side(b, r["d"]), on_side(b, r["s"]) and on_side(a, r["d"])
        forward = there and q["direction"] != "b_to_a"
        if not forward and not (back and q["direction"] != "a_to_b"):
            continue
        near, far = (r["s"], r["d"]) if forward else (r["d"], r["s"])
        value, single = r[unit], by.endswith("_ip")
        out["total"]["bytes"] += r["bytes"]
        out["total"]["packets"] += r["packets"]
        out["total"]["samples"] += 1
        out["ab" if forward else "ba"][r["hour"]] += value
        used = (r["service_port"], PROTOCOL[r["proto"]])
        out["groups"][{
            "service": used, "protocol": str(r["proto"]), "exporter": r["exporter"], "client_port": (r["client_port"], used[1]),
            "a": name_of(near, single, raw), "a_ip": name_of(near, single, raw), "b": name_of(far, single, raw), "b_ip": name_of(far, single, raw),
            "peer": (name_of(far, False, raw), *used), "network_pair": frozenset((near["zone"], far["zone"])),
            "pair": (frozenset if q["direction"] == "both" else tuple)((name_of(near, False, raw), name_of(far, False, raw))),
        }[by]] += value
    return out


@pytest.mark.parametrize("source", ["auto", "raw"])
def test_explorer_matches_raw_flows(client: Client, counted: list[dict[str, Any]], source: str, monkeypatch: pytest.MonkeyPatch) -> None:
    pick = random.Random(f"heavy-flow {source}")
    raw = source == "raw"
    used, not_empty = set(), 0
    for number in range(14 if raw else 90):
        def side() -> list[str]:
            pool = RAW_ITEMS if raw else ITEMS
            return pick.sample(pool, pick.choice([0, 1, 1, 2])) + [f"-{i}" for i in pick.sample(pool, pick.choice([0, 0, 0, 1]))] + [f"+{i}" for i in pick.sample(pool, pick.choice([0, 0, 0, 0, 1]))]

        by = ["service", "protocol", "a", "a_ip", "b", "b_ip", "pair", "peer", "network_pair", "exporter", "client_port"][number % (11 if raw else 10)]
        # Broad questions over more than two days are answered in two steps, raw ones are refused.
        start, longest = FIRST + timedelta(hours=pick.randrange(0, 48 if raw else 6)), 48 if raw else 90
        q = {
            "a": side(), "b": side(), "direction": pick.choice(["both", "both", "a_to_b", "b_to_a"]), "by": by, "unit": pick.choice(["bytes", "packets"]),
            "service": pick.choice([[], [], [], ["443"], ["445", "2049/tcp"], ["0"]]), "protocol": pick.choice([[], [], [], ["tcp"], ["udp", "icmp"]]),
            "exporter": pick.choice([[], [], [], ["192.0.2.3"]]), "start": start, "end": start + timedelta(hours=pick.randrange(1, longest)),
        }
        if number % 9 == 0:
            q["b"] = q["a"]
        answer, want = client.get("/api/explore", **q, source=source, slot="hour", limit=40), expected(counted, q, raw)
        used.add(answer["source"]["name"])
        if raw:
            assert answer["source"]["table"] == "heavyflow.flows_counted", q
        total = answer["total"]
        assert (total["bytes"] is None) is (answer["status"] in ("cannot_see", "no_data")), q
        assert (total["bytes"] or 0, total["packets"] or 0, answer["sampling"]["samples"]) == tuple(want["total"][k] for k in ("bytes", "packets", "samples")), q
        for way, track in (("a_to_b", want["ab"]), ("b_to_a", want["ba"])):
            if way in total:
                assert [v or 0 for v in total[way]["track"]] == [track.get(q["start"].timestamp() + i * 3600, 0) for i in range(len(total[way]["track"]))], q
        shown: dict[Any, int] = defaultdict(int)
        for group in answer["groups"]:
            assert sum(sum(v or 0 for v in group[w]["track"]) for w in ("a_to_b", "b_to_a") if w in group) == group[q["unit"]], q
            shown[group_keys(group, by, q["direction"] == "both")] += group[q["unit"]]
        rest = answer["rest"]
        # Only a host with addresses on both sides, or a network, can be listed in both directions.
        split = {k for k in want["groups"] if by == "network_pair" or by == "pair" and "host:nas" in k}
        assert len(answer["groups"]) - len(shown) <= len(split & shown.keys()), q
        if rest is None:
            assert shown == want["groups"], q
        else:
            assert sum(shown.values()) + rest[q["unit"]] == total[q["unit"]] == sum(v or 0 for v in rest["track"]) + sum(shown.values()), q
            once, others = ({k: v for k, v in found.items() if k not in split} for found in (shown, want["groups"]))
            assert once.items() <= others.items() and sorted(once.values(), reverse=True) == sorted(others.values(), reverse=True)[:len(once)], q
            assert 0 <= rest["count"] + len(answer["groups"]) - len(want["groups"]) <= len(split), q
        not_empty += bool(answer["groups"])
    assert used == ({"raw"} if raw else {"hourly", "zone"}) and not_empty > (5 if raw else 27)
    if not raw:
        # Small breakdowns run in one pass and still split groups and rest cleanly when capped.
        for by in ("service", "protocol", "exporter", "network_pair"):
            capped = client.get("/api/explore", by=by, limit=2)
            full = client.get("/api/explore", by=by, limit=100)
            assert capped["total"] == full["total"] and capped["groups"] == full["groups"][:2]
            if len(full["groups"]) > 2:
                total_groups = len(full["groups"]) + (full["rest"]["count"] if full["rest"] else 0)
                assert capped["rest"]["count"] == total_groups - 2
                assert sum(g["bytes"] for g in capped["groups"]) + capped["rest"]["bytes"] == capped["total"]["bytes"]
            if by == "service":  # more services than one pass may return, as after a port scan
                monkeypatch.setattr("app.clickhouse.MAX_ROWS", total_groups - 1)
                assert client.get("/api/explore", by=by, limit=2) == capped
                monkeypatch.undo()


def test_a_row_can_be_asked_for_within_its_question(client: Client) -> None:
    """What a click on a row of Explore asks: the row's thing on top of the filters. If both ends fit side A,
    a row of a question in both directions holds only what its host sent, and the answer has both ways."""
    checked = 0
    for by, at, q in (("a", "a", {"a": ["network:storage", "network:servers"], "direction": "a_to_b"}), ("a", "a", {"a": ["network:storage"], "b": ["-network:storage", "-network:internet"]}),
                      ("service", "service", {"a": ["network:docker"], "service": ["443", "445"]}), ("client_port", "service", {"service": ["445"], "source": "raw"}),
                      ("service", "service", {"service": ["client:51000"], "source": "raw"})):
        q = q | {"start": END - timedelta(hours=24), "end": END}
        for group in client.get("/api/explore", **q, by=by, limit=5)["groups"]:
            inside = client.get("/api/explore", **q | {at: [*q[at], f"+{group['item']}"]})
            assert inside["total"]["bytes"] == group["bytes"], (q, group["item"])
            checked += 1
    assert checked > 8


def test_overview_talkers_and_edges_match_raw_flows(client: Client, counted: list[dict[str, Any]]) -> None:
    total = sum(r["bytes"] for r in counted)
    networks: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    hosts: dict[tuple[str, str], int] = defaultdict(int)
    talkers: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    edges: dict[tuple[Any, ...], list[int]] = defaultdict(lambda: [0, 0])
    for r in counted:
        s, d, size = r["s"], r["d"], r["bytes"]
        src, dst = name_of(s, False, False), name_of(d, False, False)
        for counts, one, two in ((networks, s["zone"], d["zone"]), (talkers, src, dst)):
            counts[one][0] += size
            counts[two][1] += size
            for key in {one, two}:
                counts[key][2] += size
        for key in {(s["zone"], src), (d["zone"], dst)}:
            hosts[key] += size
        way = 0 if r["side"] == "destination" else 1 if r["side"] == "source" else None
        client_end, server_end = (dst, src) if way == 1 else (src, dst)
        key = (client_end, server_end) if way is not None else frozenset((src, dst))
        edges[key, r["service_port"], r["proto"]][way or 0] += size

    answer = client.get("/api/overview", hosts=3)
    assert answer["total"]["bytes"] == total == sum(v or 0 for v in answer["total"]["track"])
    seen = [n for n in answer["networks"] if n["bytes"]]
    assert {n["name"]: [n["sent_bytes"], n["received_bytes"], n["bytes"]] for n in seen} == dict(networks)
    for network in seen:
        assert [sum(v or 0 for v in network[t]) for t in ("track_sent", "track_received", "track")] == networks[network["name"]]
        busiest = {host: size for (zone, host), size in hosts.items() if zone == network["name"]}
        assert network["host_count"] == len(busiest)
        assert [h["bytes"] for h in network["hosts"]] == sorted(busiest.values(), reverse=True)[:3]
        assert all(busiest[h["item"]] == h["bytes"] for h in network["hosts"])

    counts_only = client.get("/api/overview", hosts=3, hosts_of="none")
    assert [n | {"hosts": []} for n in answer["networks"]] == counts_only["networks"]
    one_open = client.get("/api/overview", hosts=3, hosts_of="network:storage")
    assert [n if n["name"] == "storage" else n | {"hosts": []} for n in answer["networks"]] == one_open["networks"]

    muted = client.get("/api/overview", without=["storage", NASTY], hosts=0)
    left = [r for r in counted if not {r["s"]["zone"], r["d"]["zone"]} & {"storage", NASTY}]
    assert muted["total"]["bytes"] == sum(r["bytes"] for r in left)
    # What is left is ranked without the traffic to a muted network. A muted one keeps its own figures.
    for network in muted["networks"]:
        among = counted if network["name"] in ("storage", NASTY) else left
        assert (network["bytes"] or 0) == sum(r["bytes"] for r in among if network["name"] in (r["s"]["zone"], r["d"]["zone"])), network["name"]
    muted_hosts = client.get("/api/overview", without=["storage"], hosts=3)
    for network in muted_hosts["networks"]:
        for host in network["hosts"]:
            assert host["bytes"] == sum(r["bytes"] for r in counted if (network["name"] == "storage" or "storage" not in (r["s"]["zone"], r["d"]["zone"]))
                                        and any(e["zone"] == network["name"] and name_of(e, False, False) == host["item"] for e in (r["s"], r["d"]))), host["item"]
    muted_open = client.get("/api/overview", without=["storage"], hosts=3, hosts_of=["network:storage", "network:docker"])
    assert [n if n["name"] in ("storage", "docker") else n | {"hosts": []} for n in muted_hosts["networks"]] == muted_open["networks"]

    answer = client.get("/api/talkers", limit=500)
    assert answer["total"]["bytes"] == total and answer["talker_count"] == len(talkers)
    listed = {t["item"]: [t["sent_bytes"], t["received_bytes"], t["bytes"]] for t in answer["talkers"]}
    assert all(talkers[k] == v for k, v in listed.items()) and min(v[2] for v in listed.values()) >= sorted((v[2] for v in talkers.values()), reverse=True)[len(listed) - 1]
    of_storage = client.get("/api/talkers", of=["network:storage"], limit=500)
    assert {t["network"] for t in of_storage["talkers"]} == {"storage"}
    assert of_storage["total"]["bytes"] == networks["storage"][2]

    answer = client.get("/api/edges", a=["host:nas"], limit=5000)
    assert not answer["truncated"]
    got = {}
    for e in answer["edges"]:
        ends = (e["client"]["item"], e["server"]["item"])
        key = (ends if e["roles_known"] else frozenset(ends), e["service"]["port"] or 0, e["service"]["protocol_number"])
        assert key not in got, "one conversation is listed twice"
        got[key] = [e["bytes_to_server"], e["bytes_to_client"]] if e["roles_known"] else [e["bytes"], 0]
    assert got == {k: v for k, v in edges.items() if "host:nas" in k[0]}


def test_year_and_days_match_raw_flows(client: Client, counted: list[dict[str, Any]]) -> None:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    days: dict[Any, int] = defaultdict(int)
    for r in counted:
        days[datetime.fromtimestamp(r["hour"], ZoneInfo("America/New_York")).date().isoformat()] += r["bytes"]
    answer = client.get("/api/year")
    starts = [datetime.fromisoformat(s).astimezone(ZoneInfo("America/New_York")).date().isoformat() for s in answer["slots"]["start"]]
    assert dict(zip(starts, answer["total"]["track"], strict=True)) == days


def test_sampling_error_matches_raw_formula(client: Client, flows: Callable[..., str]) -> None:
    """Raw sampling error matches the per-sample formula; rollups mark theirs a lower bound."""
    when = {"start": FIRST, "end": FIRST + timedelta(days=1)}
    answer = client.get("/api/explore", a="network:storage", b="network:docker", source="raw", **when)
    exact = float(flows("""SELECT 196 * sqrt(sum(pow(Bytes * SamplingRate, 2))) / sum(Bytes * SamplingRate) FROM default.flows
        WHERE ExporterRole = 'switch' AND ((SrcNetName = 'storage' AND DstNetName = 'docker') OR (SrcNetName = 'docker' AND DstNetName = 'storage'))
        AND TimeReceived < {end:DateTime('UTC')}""", end=when["end"].strftime("%F %T")))
    assert answer["sampling"]["bytes_error_percent"] == pytest.approx(exact, abs=0.06) and answer["sampling"]["lower_bound"] is False
    hourly = client.get("/api/explore", a="network:storage", b="network:docker", **when)
    assert hourly["sampling"]["bytes_error_percent"] == pytest.approx(exact, rel=0.25) and hourly["sampling"]["lower_bound"] is True
    zone = client.get("/api/explore", a="network:storage", b="network:docker", by="protocol", **when)
    assert zone["sampling"]["lower_bound"] is True and zone["groups"][0]["sampling"]["lower_bound"] is True
