"""What a caller may ask, and the SQL for it.

SQL is put together from fixed text and placeholders only. Every value a caller sends goes
through Params.add() and is bound by ClickHouse.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any

from app.clickhouse import Params
from app.errors import Refused
from app.hosts import Address, HostFile, Network, parse_address, plain_name
from app.services import PROTOCOL_FILTERS

INTERNET = "internet"
# Zones that no router forwards between, or that are not a place.
NOT_ROUTED = ("internet", "multicast", "link-local", "non-ip")
# Zone names that stand for several networks at once.
MIXED_ZONES = ("unmapped", "other-private")
# Addresses that rollup.sql never calls "internet". tests/test_safety.py compares the two.
NOT_INTERNET = tuple(ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16",
    "224.0.0.0/4", "255.255.255.255/32", "::/127", "fc00::/7", "fe80::/10", "ff00::/8",
))
UNSPECIFIED = ipaddress.ip_address("::")

MAX_ITEMS = 64
NARROW_ADDRESSES = 256
MAX_DAYS = 5 * 366
ENDPOINT_BREAKDOWNS = ("a", "a_ip", "b", "b_ip", "pair", "peer")
ZONE_BREAKDOWNS = ("network_pair", "protocol", "exporter", "total")
BREAKDOWNS = ("service", "protocol", "a", "a_ip", "b", "b_ip", "pair", "peer", "network_pair", "exporter", "client_port")
DIRECTIONS = ("both", "a_to_b", "b_to_a")
UNITS = ("bytes", "packets", "rate")
SOURCES = ("auto", "raw", "hourly")


@dataclass(frozen=True)
class Table:
    name: str
    time: str


TABLES = {
    "raw": Table("heavyflow.flows_classified", "TimeReceived"),
    "hourly": Table("heavyflow.endpoint_hourly", "hour"),
    "zone": Table("heavyflow.zone_hourly", "hour"),
}
RAW_COUNTED = Table("heavyflow.flows_counted", "TimeReceived")


@dataclass(frozen=True)
class Item:
    """One thing on a side: a network, an address or range, a provider or a named host."""

    kind: str
    value: str
    exclude: bool = False
    blocks: tuple[Network, ...] = ()
    also: bool = False  # must match on top of the plain items, of which one is enough

    @property
    def text(self) -> str:
        return f"{'-' if self.exclude else '+' if self.also else ''}{self.kind}:{self.value}"

    @property
    def needs_raw(self) -> bool:
        """The rollup has no single internet addresses."""
        return any(not any(block.version == n.version and block.subnet_of(n) for n in NOT_INTERNET) for block in self.blocks)


@dataclass(frozen=True)
class Service:
    port: int
    protocols: tuple[int, ...] = ()
    client: bool = False
    exclude: bool = False
    also: bool = False


@dataclass(frozen=True)
class Span:
    """The period asked for. `hours` counts back from the last full hour."""

    hours: int = 0
    start: datetime | None = None
    end: datetime | None = None


@dataclass(frozen=True)
class Question:
    span: Span
    a: tuple[Item, ...] = ()
    b: tuple[Item, ...] = ()
    direction: str = "both"
    services: tuple[Service, ...] = ()
    protocols: tuple[int, ...] = ()
    exporters: tuple[Address, ...] = ()
    by: str = "service"
    unit: str = "bytes"
    limit: int = 10
    source: str = "auto"
    uncounted: bool = False  # the one exporter asked for is in no total: show what it sent all the same

    @property
    def one_sided(self) -> bool:
        """Both sides are the same set, so a row that matches one way matches the other way too."""
        return frozenset(self.a) == frozenset(self.b)


def parse_item(text: str, hosts: HostFile) -> Item:
    if text.startswith("+") and text[1:2] not in ("+", "-"):
        return replace(parse_item(text[1:], hosts), also=True)
    exclude = text.startswith("-")
    kind, _, value = text.removeprefix("-").partition(":")
    if kind == "network" and plain_name(value):
        return Item(kind, value, exclude)
    if kind == "as" and re.fullmatch(r"[0-9]{1,10}", value) and int(value) < 2**32:
        return Item(kind, str(int(value)), exclude)
    if kind == "host" and plain_name(value):
        if value not in hosts.hosts:
            raise Refused("unknown_host", f"No host is called {value!r}. Use ip: with its address, or add it to the host file.")
        return Item(kind, value, exclude, tuple(ipaddress.ip_network(a) for a in hosts.hosts[value].addresses))
    if kind == "ip" and len(value) < 60 and "%" not in value:
        try:
            block = ipaddress.ip_network(value if "/" in value else parse_address(value), strict=False)
        except ValueError:
            pass
        else:
            mapped = block.network_address.ipv4_mapped if block.version == 6 and block.prefixlen >= 96 else None
            block = ipaddress.ip_network(f"{mapped}/{block.prefixlen - 96}") if mapped is not None else block
            return Item(kind, str(block if block.num_addresses > 1 else block.network_address), exclude, (block,))
    raise Refused("bad_item", f"{text[:80]!r} is not understood. Use network:NAME, ip:ADDRESS, ip:RANGE/BITS, as:NUMBER or host:NAME, with a leading - to leave it out, or + if it must match as well.")


def parse_items(texts: list[str], hosts: HostFile) -> tuple[Item, ...]:
    if len(texts) > MAX_ITEMS:
        raise Refused("too_many_items", f"A side takes at most {MAX_ITEMS} items.")
    return tuple(dict.fromkeys(parse_item(text, hosts) for text in texts))


def parse_services(texts: list[str]) -> tuple[Service, ...]:
    if len(texts) > MAX_ITEMS:
        raise Refused("too_many_items", f"At most {MAX_ITEMS} services fit in one question.")
    result = []
    for text in texts:
        match = re.fullmatch(r"([-+]?)(client:)?([0-9]{1,5})(?:/([a-z0-9]{1,4}))?", text)
        if not match or int(match[3]) > 65535 or (match[2] and int(match[3]) == 0):
            raise Refused("bad_service", f"{text[:80]!r} is not a service. Use a port such as 445 or 443/udp, 0 for no service port, or client:PORT.")
        result.append(Service(int(match[3]), parse_protocols([match[4]]) if match[4] else (), bool(match[2]), match[1] == "-", match[1] == "+"))
    return tuple(dict.fromkeys(result))


def parse_protocols(texts: list[str]) -> tuple[int, ...]:
    numbers: list[int] = []
    for text in texts[:300]:
        if text in PROTOCOL_FILTERS:
            numbers += PROTOCOL_FILTERS[text]
        elif re.fullmatch(r"[0-9]{1,3}", text) and int(text) < 256:
            numbers.append(int(text))
        else:
            raise Refused("bad_protocol", f"{text[:80]!r} is not a protocol. Use tcp, udp, icmp, sctp or a number from 0 to 255.")
    return tuple(dict.fromkeys(numbers))


def parse_exporters(texts: list[str]) -> tuple[Address, ...]:
    if len(texts) > MAX_ITEMS:
        raise Refused("too_many_items", f"At most {MAX_ITEMS} exporters fit in one question.")
    try:
        return tuple(dict.fromkeys(parse_address(text) for text in texts))
    except ValueError:
        raise Refused("bad_exporter", "exporter must be the exporter's address.") from None


def _parse_time(text: str, name: str) -> datetime:
    try:
        moment = datetime.fromisoformat(text)
        moment = moment.astimezone(timezone.utc) if moment.tzinfo else None
    except (ValueError, OverflowError):
        moment = None
    if moment is None or moment.minute or moment.second or moment.microsecond:
        raise Refused("bad_time", f"{name} must be a whole UTC hour with its time zone, such as 2026-12-01T05:00:00Z.")
    return moment


def parse_span(last: str | None, start: str | None, end: str | None, default: str) -> Span:
    if start is None and end is None:
        match = re.fullmatch(r"([1-9][0-9]{0,4})([hd])", last if last is not None else default)
        hours = int(match[1]) * (24 if match[2] == "d" else 1) if match else 0
        if not 0 < hours <= MAX_DAYS * 24:
            raise Refused("bad_time", "last must look like 24h or 7d, up to 5 years.")
        return Span(hours=hours)
    if last is not None or start is None or end is None:
        raise Refused("bad_time", "Use either last, or both from and to.")
    first, stop = _parse_time(start, "from"), _parse_time(end, "to")
    if not timedelta(0) < stop - first <= timedelta(days=MAX_DAYS):
        raise Refused("bad_time", "to must be after from, by at most 5 years.")
    return Span(start=first, end=stop)


def must_match(items: tuple[Item, ...]) -> list[list[Item]]:
    """What a side has to match: one of each group. The plain items are one group, every + item is its own."""
    return [group for group in ([i for i in items if not i.exclude and not i.also], *([i] for i in items if i.also)) if group]


def is_narrow(q: Question) -> bool:
    """One side is only hosts and small ranges. A provider can be most of the internet, so it never counts."""
    def few(items: tuple[Item, ...]) -> bool:
        return any(all(i.blocks for i in group) and sum(b.num_addresses for i in group for b in i.blocks) <= NARROW_ADDRESSES for group in must_match(items))

    return few(q.a) or few(q.b)


def choose_source(q: Question) -> tuple[str, str]:
    """The smallest table that can answer, and why it was picked."""
    if any(item.needs_raw for item in q.a + q.b):
        why = "Only raw flows have single internet addresses; the rollup groups them by provider."
    elif q.by == "client_port" or any(s.client for s in q.services):
        why = "Only raw flows have client ports."
    elif q.source == "raw":
        return "raw", "Raw flows were asked for."
    elif q.source == "auto" and q.by in ZONE_BREAKDOWNS and not q.services and all(i.kind == "network" for i in q.a + q.b):
        return "zone", "Only networks, protocols and exporters are asked for."
    else:
        return "hourly", "It has every inside address, service port and network, and internet traffic by provider."
    if q.source == "hourly":
        raise Refused("needs_raw", f"The hourly rollup cannot answer this. {why}")
    return "raw", why


def _mapped(address: Address) -> str:
    return f"::ffff:{address}" if address.version == 4 else str(address)


def item_sql(item: Item, side: str, params: Params) -> str:
    if item.kind == "network":
        return f"{side}_zone = {params.add(item.value, 'String')}"
    if item.kind == "as":
        return f"({side}_zone = 'internet' AND {side}_as = {params.add(item.value, 'UInt32')})"
    parts = []
    for block in item.blocks:
        low, high = block.network_address, block.broadcast_address
        if low == high:
            part = f"{side} = {params.add(_mapped(low), 'IPv6')}"
        else:
            part = f"{side} BETWEEN {params.add(_mapped(low), 'IPv6')} AND {params.add(_mapped(high), 'IPv6')}"
        # The rollup writes "::" for every internet address.
        parts.append(f"({part} AND {side}_zone != 'internet')" if low == UNSPECIFIED and not item.needs_raw else part)
    return "(" + " OR ".join(parts) + ")"


def side_sql(items: tuple[Item, ...], side: str, params: Params) -> str:
    wanted = [item_sql(i, side, params) for i in items if not i.exclude and not i.also]
    unwanted = [item_sql(i, side, params) for i in items if i.exclude]
    parts = ([f"({' OR '.join(wanted)})"] if wanted else []) + [item_sql(i, side, params) for i in items if i.also] + ([f"NOT ({' OR '.join(unwanted)})"] if unwanted else [])
    return " AND ".join(parts) or "1"


def filter_sql(q: Question, params: Params) -> str:
    def one(s: Service) -> str:
        port = f"{'client_port' if s.client else 'service_port'} = {params.add(s.port, 'UInt16')}"
        return f"({port} AND ({' OR '.join(f'proto = {params.add(p, 'UInt8')}' for p in s.protocols)}))" if s.protocols else port

    parts = []
    if wanted := [one(s) for s in q.services if not s.exclude and not s.also]:
        parts.append(f"({' OR '.join(wanted)})")
    parts += [f"({one(s)})" for s in q.services if s.also]
    if unwanted := [one(s) for s in q.services if s.exclude]:
        parts.append(f"NOT ({' OR '.join(unwanted)})")
    if q.protocols:
        parts.append(f"({' OR '.join(f'proto = {params.add(p, 'UInt8')}' for p in q.protocols)})")
    if q.exporters:
        parts.append(f"({' OR '.join(f'exporter = {params.add(_mapped(e), 'IPv6')}' for e in q.exporters)})")
    return "".join(f" AND {part}" for part in parts)


def time_sql(table: Table, start: datetime, end: datetime, params: Params) -> str:
    kind = "DateTime('UTC')"
    return f"{table.time} >= {params.add(start, kind)} AND {table.time} < {params.add(end, kind)}"


def slot_sql(table: Table, slot: str, zone: str, params: Params) -> str:
    hour = f"toStartOfHour({table.time}, 'UTC')"
    if slot == "day":
        return f"toUnixTimestamp(toStartOfDay({hour}, {params.add(zone, 'String')}))"
    return f"toUnixTimestamp({hour})" if slot == "hour" else "toUInt32(0)"


def double_sql(hosts: HostFile, params: Params) -> str:
    """Traffic between two networks that the gateway may have routed: both passes can be sampled."""
    by_switch = params.add([n for n, p in hosts.networks.items() if p.routed_by == "switch"], "Array(String)")
    behind = params.add([n for n, p in hosts.networks.items() if p.behind == "gateway"], "Array(String)")
    fixed = ", ".join(f"'{z}'" for z in NOT_ROUTED)
    mixed = ", ".join(f"'{z}'" for z in MIXED_ZONES)
    return (
        f"(src_zone NOT IN ({fixed}) AND dst_zone NOT IN ({fixed}) AND (src_zone != dst_zone OR src_zone IN ({mixed}))"
        f" AND NOT (has({by_switch}, src_zone) AND has({by_switch}, dst_zone)) AND NOT has({behind}, src_zone) AND NOT has({behind}, dst_zone))"
    )


def endpoint_sql(side: str, address: str, hosts: HostFile, params: Params, by_address: bool = False) -> str:
    """A host, address or provider as one key. A host with several addresses counts as its first one."""
    aliases, first = hosts.aliases()
    if aliases and not by_address:
        known, stands_for = (params.add([_mapped(x) for x in group], "Array(IPv6)") for group in (aliases, first))
        address = f"if(has({known}, {address}), {stands_for}[indexOf({known}, {address})], {address})"
    return f"tuple({address}, {side}_as, {side}_zone = 'internet')"


def _literal(value: Any, text_kind: str, params: Params) -> str:
    """A key as SQL, with its values bound."""
    if isinstance(value, tuple):
        return f"tuple({', '.join(_literal(v, text_kind, params) for v in value)})"
    return params.add(value, "UInt32" if isinstance(value, int) else text_kind)


# The plain columns behind each breakdown. ClickHouse first adds up rows by these, then the key
# is worked out on the much smaller result.
SERVICE = ("service_port", "proto")
COLUMNS = {
    "total": (), "service": SERVICE, "protocol": ("proto",), "exporter": ("exporter",), "client_port": ("client_port", "proto"),
    "a": ("A",), "a_ip": ("A",), "b": ("B",), "b_ip": ("B",), "peer": ("B", *SERVICE), "pair": ("A", "B"), "network_pair": ("src_zone", "dst_zone"),
}
SUM_COLUMNS = "sum(bytes) AS v_bytes, sum(packets) AS v_packets"
# Sampling error: a row stands for `records` samples, so its variance is at least value^2 / records (exact on raw flows).
MEASURES = SUM_COLUMNS + """, sum(records) AS n, sumIf(records, max_rate > 1) AS n_sampled, max(max_rate) AS top,
        sumIf(pow(toFloat64(bytes), 2) / records, max_rate > 1) AS var_bytes, sumIf(pow(toFloat64(packets), 2) / records, max_rate > 1) AS var_packets"""

Key = tuple[Any, ...]


class FlowQuery:
    """Traffic between side A and side B, each conversation once.

    The first half reads A to B. The second half reads the way back and skips what the first
    half already counted, so traffic with both ends on both sides counts once.

    Three queries: total(), ranking(), then details() for the rows to show. Breakdowns with few
    groups use all_groups() in one pass instead.
    """

    def __init__(self, q: Question, source: str, start: datetime, end: datetime, hosts: HostFile, table: Table | None = None) -> None:
        self.q, self.source, self.table, self.start, self.end, self.hosts = q, source, table or TABLES[source], start, end, hosts
        # Checking default.flows's address indexes against the classification view takes longer
        # than it saves, even for a single address. flows_counted has its own bloom index on dst.
        self.settings = " SETTINGS use_skip_indexes = 0" if self.table == TABLES["raw"] else ""

    def ranking(self) -> tuple[str, Params]:
        """The keys of the largest rows, and how many rows there are."""
        params, value = Params(), "v_packets" if self.q.unit == "packets" else "v_bytes"
        halves = self._halves(params, self.q.by, SUM_COLUMNS, lambda key, *_: f"{key} AS k, {value} AS v")
        return f"""SELECT k, sum(v) AS total, count() OVER () AS group_count FROM ({halves})
GROUP BY k ORDER BY total DESC, k LIMIT {params.add(self.q.limit, 'UInt32')}{self.settings}""", params

    def details(self, slot: str, zone: str, keys: list[Key]) -> tuple[str, Params]:
        """Everything about the given rows."""
        params = Params()
        sql, text_kind = self._detail_sql(params, self.q.by, slot, zone, keys), "String" if self.q.by == "network_pair" else "IPv6"
        return f"{sql} HAVING k IN ({', '.join(_literal(key, text_kind, params) for key in keys)}){self.settings}", params

    def all_groups(self, slot: str, zone: str) -> tuple[str, Params]:
        """Every group, largest first. Used when all groups fit in one pass."""
        params = Params()
        order = "packets_ab + packets_ba" if self.q.unit == "packets" else "bytes_ab + bytes_ba"
        return f"{self._detail_sql(params, self.q.by, slot, zone, None)} ORDER BY {order} DESC, k{self.settings}", params

    def total(self, slot: str, zone: str) -> tuple[str, Params]:
        """Everything about all traffic together, as one row."""
        params = Params()
        return self._detail_sql(params, "total", slot, zone, None) + self.settings, params

    def _detail_sql(self, params: Params, by: str, slot: str, zone: str, keys: list[Key] | None) -> str:
        double, track = double_sql(self.hosts, params), "v_packets" if self.q.unit == "packets" else "v_bytes"

        def outer(key: str, to_a: str, way: str, zone_a: str, zone_b: str) -> str:
            return f"""{key} AS k, slot, toString(src_zone) AS sender, {zone_a} AS zone_a, {zone_b} AS zone_b, {to_a} AS to_a,
    v_bytes, v_packets, if({double}, v_bytes, 0) AS v_double, if({way}, v_bytes, 0) AS v_both, n, n_sampled, top, var_bytes, var_packets"""

        halves = self._halves(params, by, MEASURES, outer, slot_sql(self.table, slot, zone, params), keys)
        return f"""SELECT k, sumIf(v_bytes, NOT to_a) AS bytes_ab, sumIf(v_bytes, to_a) AS bytes_ba,
    sumIf(v_packets, NOT to_a) AS packets_ab, sumIf(v_packets, to_a) AS packets_ba,
    sum(v_double) AS may_be_double, sum(v_both) AS both_ways, sum(n) AS records, sum(n_sampled) AS samples, max(top) AS top_rate,
    sum(var_bytes) AS byte_variance, sum(var_packets) AS packet_variance,
    argMax(zone_a, v_bytes) AS network_a, argMax(zone_b, v_bytes) AS network_b, sumMap(map(sender, v_bytes)) AS senders,
    sumMapIf(map(slot, {track}), NOT to_a) AS track_ab, sumMapIf(map(slot, {track}), to_a) AS track_ba
FROM ({halves}) GROUP BY k"""

    def _halves(self, params: Params, by: str, sums: str, outer: Any, slot: str = "", keys: list[Key] | None = None) -> str:
        q = self.q
        period, filters = time_sql(self.table, self.start, self.end, params), filter_sql(q, params)
        forward = f"({side_sql(q.a, 'src', params)}) AND ({side_sql(q.b, 'dst', params)})"
        backward = f"({side_sql(q.b, 'src', params)}) AND ({side_sql(q.a, 'dst', params)})"

        def half(a: str, b: str, where: str, way: str, reverse: bool) -> str:
            # `counted` goes last: on raw flows it is the expensive part, and AND stops early.
            columns = ["src_zone", "dst_zone"] if slot else []
            for column in COLUMNS[by]:
                if side := {"A": a, "B": b}.get(column):
                    # Internet addresses are only kept where single addresses were asked for.
                    keep = by.endswith("_ip") or self.source != "raw"
                    columns += [f"{side if keep else f'if({side}_zone = {INTERNET!r}, toIPv6({chr(39)}::{chr(39)}), {side})'} AS {side}_address", f"{side}_as", f"{side}_zone"]
                else:
                    columns.append(column)
            columns += ([f"{slot} AS slot"] if slot else []) + [f"({way}) AS both_ways"]
            narrow = f" AND {self._keys_sql(by, keys, a, b, params)}" if keys else ""
            inner = f"SELECT {', '.join(dict.fromkeys(columns))}, {sums} FROM {self.table.name} WHERE {period} AND {where}{filters}{narrow}{'' if q.uncounted or self.table == RAW_COUNTED else ' AND counted'} GROUP BY ALL"
            key, swap = self._key(by, a, b, params)
            zones = [f"toString(if({swap}, {y}_zone, {x}_zone))" for x, y in ((a, b), (b, a))] if slot else ["''", "''"]
            return f"SELECT {outer(key, '1' if reverse else swap, 'both_ways', *zones)} FROM ({inner})"

        if q.direction == "a_to_b":
            return half("src", "dst", forward, "0", False)
        if q.direction == "b_to_a":
            return half("dst", "src", backward, "0", True)
        if q.one_sided:
            return half("src", "dst", forward, "1", False)
        return half("src", "dst", forward, backward, False) + "\nUNION ALL\n" + half("dst", "src", f"{backward} AND NOT ({forward})", "0", True)

    def _key(self, by: str, a: str, b: str, params: Params) -> tuple[str, str]:
        """The key of a row, and when its two ends are swapped so that A-B and B-A are one pair."""
        parts = []
        for column in COLUMNS[by]:
            if side := {"A": a, "B": b}.get(column):
                parts.append(endpoint_sql(side, f"{side}_address", self.hosts, params, by.endswith("_ip")))
            elif by == "network_pair":
                parts.append(f"toString({a if column == 'src_zone' else b}_zone)")
            else:
                parts.append(column)
        if by not in ("pair", "network_pair"):
            return f"tuple({', '.join(parts) or '0'})", "0"
        swap = f"(both_ways AND {parts[0]} > {parts[1]})"
        return f"if({swap}, tuple({parts[1]}, {parts[0]}), tuple({parts[0]}, {parts[1]}))", swap

    def _keys_sql(self, by: str, keys: list[Key], a: str, b: str, params: Params) -> str:
        """A quick filter for the rows behind these keys. It may let others through; HAVING drops them.

        Whole lists on plain columns. A condition per key made ClickHouse plan for 26 seconds.
        """
        if by == "network_pair":
            names = params.add(sorted({name for key in keys for name in key}), "Array(String)")
            return f"src_zone IN {names} AND dst_zone IN {names}"
        ends = [dict(zip(COLUMNS[by], key)) for key in keys]
        parts = []
        for column, side in (("A", a), ("B", b)):
            if column in COLUMNS[by]:
                # A pair may be turned around, so either end can be on either side.
                parts.append(self._ends_sql(side, [end for key in ends for end in key.values()] if by == "pair" else [key[column] for key in ends], by, params))
        for column, kind in (("exporter", "IPv6"), ("proto", "UInt8"), ("service_port", "UInt16"), ("client_port", "UInt16")):
            if column in COLUMNS[by]:
                parts.append(f"{column} IN {params.add(sorted({key[column] for key in ends}), f'Array({kind})')}")
        return " AND ".join(parts)

    def _ends_sql(self, side: str, ends: list[Any], by: str, params: Params) -> str:
        single = by.endswith("_ip")
        addresses, providers = set(), set()
        for address, number, internet in ends:
            if internet and not (single and self.source == "raw"):
                providers.add(number)
            else:
                host = None if single else self.hosts.by_address.get(parse_address(address))
                addresses |= {_mapped(x) for x in host.addresses} if host else {address}
        parts = [f"{side} IN {params.add(sorted(addresses), 'Array(IPv6)')}"] if addresses else []
        if providers:
            parts.append(f"({side}_zone = 'internet' AND {side}_as IN {params.add(sorted(providers), 'Array(UInt32)')})")
        return f"({' OR '.join(parts)})"


def ends_sql(
    q: Question, source: str, start: datetime, end: datetime, slot: str, zone: str, hosts: HostFile, by: str, limit: int = 0,
) -> tuple[str, Params]:
    """Sent and received, per network or per host. What touches a key counts once in its `bytes`.

    by: "network", "host" (the busiest `limit`), or "network_host" (the busiest `limit` in each network).
    Side A of the question is the set of hosts to list, and side B limits who they talk to.
    """
    params, table = Params(), TABLES[source]
    double, hour = double_sql(hosts, params), slot_sql(table, slot, zone, params)
    period, filters = time_sql(table, start, end, params), filter_sql(q, params)
    # Is this end one of the hosts asked for?
    src_in = f"({side_sql(q.a, 'src', params)}) AND ({side_sql(q.b, 'dst', params)})"
    dst_in = f"({side_sql(q.a, 'dst', params)}) AND ({side_sql(q.b, 'src', params)})"
    if by == "network":
        columns, keys = "", [f"toString({side}_zone)" for side in ("src", "dst")]
    else:
        columns, keys = ", src, dst, src_as, dst_as", []
        for side in ("src", "dst"):
            key = endpoint_sql(side, side, hosts, params)
            keys.append(f"tuple({key}, toString({side}_zone))" if by == "network_host" else key)
    last = {
        "network": "",
        "host": f"ORDER BY bytes DESC, k LIMIT {params.add(limit, 'UInt32')}",
        "network_host": f"ORDER BY bytes DESC, k LIMIT {params.add(limit, 'UInt32')} BY k.2",
    }[by]
    count = f", count() OVER ({'PARTITION BY k.2' if by == 'network_host' else ''}) AS group_count"
    return f"""SELECT ends.1 AS k, argMax(ends.2, v_bytes) AS network, sum(v_bytes) AS bytes, sum(v_packets) AS packets,
    sum(v_bytes * ends.3) AS sent, sum(v_bytes * ends.4) AS received, sum(v_bytes * ends.3 * ends.4) AS within,
    sum(v_double) AS may_be_double, sum(n) AS records, sum(n_sampled) AS samples, max(top) AS top_rate,
    sum(var_bytes) AS byte_variance, sum(var_packets) AS packet_variance, sumMap(map(slot, v_bytes * ends.3)) AS track_sent,
    sumMap(map(slot, v_bytes * ends.4)) AS track_received, sumMap(map(slot, v_bytes)) AS track{count}
FROM
(
    SELECT *, {double} * v_bytes AS v_double, arrayJoin(if(a_in AND b_in AND {keys[0]} = {keys[1]},
        [tuple({keys[0]}, toString(src_zone), 1, 1)],
        arrayFilter(e -> (e.3 AND a_in) OR (e.4 AND b_in), [tuple({keys[0]}, toString(src_zone), 1, 0), tuple({keys[1]}, toString(dst_zone), 0, 1)]))) AS ends
    FROM
    (
        SELECT src_zone, dst_zone{columns}, {hour} AS slot, ({src_in}) AS a_in, ({dst_in}) AS b_in, {MEASURES}
        FROM {table.name} WHERE {period}{filters} AND (({src_in}) OR ({dst_in})) AND counted GROUP BY ALL
    )
)
GROUP BY k {last}""", params


def host_counts_sql(q: Question, start: datetime, end: datetime, hosts: HostFile) -> tuple[str, Params]:
    """How many distinct hosts or providers each network has in this period."""
    params, table = Params(), TABLES["hourly"]
    period, filters = time_sql(table, start, end, params), filter_sql(q, params)
    src_in = f"({side_sql(q.a, 'src', params)}) AND ({side_sql(q.b, 'dst', params)})"
    dst_in = f"({side_sql(q.a, 'dst', params)}) AND ({side_sql(q.b, 'src', params)})"
    src_key, dst_key = (endpoint_sql(side, side, hosts, params) for side in ("src", "dst"))
    return f"""SELECT ends.2 AS k, uniqExact(ends.1) AS host_count
FROM
(
    SELECT arrayJoin(arrayFilter(e -> e.3, [tuple({src_key}, toString(src_zone), ({src_in})), tuple({dst_key}, toString(dst_zone), ({dst_in}))])) AS ends
    FROM {table.name} WHERE {period}{filters} AND (({src_in}) OR ({dst_in})) AND counted
)
GROUP BY k""", params


def edges_sql(q: Question, source: str, start: datetime, end: datetime, hosts: HostFile) -> tuple[str, Params]:
    """Who talks to whom, as client, server and service. One row per pair and service."""
    params, table = Params(), TABLES[source]
    double = double_sql(hosts, params)
    period, filters = time_sql(table, start, end, params), filter_sql(q, params)
    forward = f"({side_sql(q.a, 'src', params)}) AND ({side_sql(q.b, 'dst', params)})"
    backward = f"({side_sql(q.b, 'src', params)}) AND ({side_sql(q.a, 'dst', params)})"
    src, dst = (endpoint_sql(side, side, hosts, params) for side in ("src", "dst"))
    return f"""SELECT if(to_server, s, d) AS client, if(to_server, d, s) AS server, roles_known, service_port, proto,
    argMax(toString(if(to_server, src_zone, dst_zone)), v_bytes) AS client_network, argMax(toString(if(to_server, dst_zone, src_zone)), v_bytes) AS server_network,
    sumIf(v_bytes, to_server) AS bytes_ab, sumIf(v_bytes, NOT to_server) AS bytes_ba, sumIf(v_packets, to_server) AS packets_ab, sumIf(v_packets, NOT to_server) AS packets_ba,
    sum(v_double) AS may_be_double, sum(n) AS records, sum(n_sampled) AS samples, max(top) AS top_rate,
    sum(var_bytes) AS byte_variance, sum(var_packets) AS packet_variance, min(first) AS first_hour, max(last) AS last_hour, count() OVER () AS group_count
FROM
(
    SELECT *, {src} AS s, {dst} AS d, {double} * v_bytes AS v_double, service_side IN ('source', 'destination') AS roles_known,
        if(roles_known, service_side = 'destination', s <= d) AS to_server
    FROM
    (
        SELECT src_zone, dst_zone, src, dst, src_as, dst_as, service_port, service_side, proto, {MEASURES},
            toUnixTimestamp(min(hour)) AS first, toUnixTimestamp(max(hour)) AS last
        FROM {table.name} WHERE {period}{filters} AND (({forward}) OR ({backward})) AND counted GROUP BY ALL
    )
)
GROUP BY client, server, roles_known, service_port, proto
ORDER BY bytes_ab + bytes_ba DESC, client, server, service_port, proto LIMIT {params.add(q.limit, 'UInt32')}""", params
