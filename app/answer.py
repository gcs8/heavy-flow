"""The parts that every answer shares.

An answer always says how it was made: `source`, `period`, `sampling`, `double_counting` and
`notes`. `status` keeps four empty answers apart: no_traffic, no_data, cannot_see and not_kept.
A failed query is never an answer; it is an HTTP error with status query_failed.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Iterable
from dataclasses import dataclass
from typing import Any

from app.clickhouse import ClickHouse, Params
from app.config import Settings
from app.errors import QueryFailed
from app.hosts import Address, HostFile, parse_address
from app.period import HOUR, SOURCE_NAMES, Period, Slot, iso, plural
from app.query import INTERNET, NOT_INTERNET, TABLES, Item, Question, Table, must_match
from app.services import protocol_name, service

FEW_SAMPLES = 100  # below this the 95% error is over 20%
SPECIAL_ZONES = ("internet", "multicast", "link-local", "unmapped", "non-ip")

SEEN_ONLY = (
    "Seen, not total. What entered the switches is counted, and traffic within a host on the selected virtual networks, if the host exports. "
    "Other traffic within a host is never seen, and neither is a device behind the gateway that talks to the internet or to another such device."
)
# Provider names are an extra: they hold an answer back for this long at most, and get a pause after a failure.
NAMES_SECONDS = 2
NAMES_PAUSE_SECONDS = 60
NO_NAMES = ("no_provider_names", "Provider names cannot be read from ClickHouse right now (default.asns), so providers only have their AS number.")
NO_PROOF = "Switches sample packets, so small conversations are often missed. None seen does not prove there was none."


async def together(*jobs: Awaitable[Any]) -> list[Any]:
    """Like gather, but a failure stops waiting for the rest."""
    tasks = [asyncio.ensure_future(job) for job in jobs]
    try:
        return list(await asyncio.gather(*tasks))
    finally:
        for task in tasks:
            task.cancel()


def key_of(value: Any) -> tuple[Any, ...]:
    return tuple(key_of(v) if isinstance(v, list) else v for v in value)


def providers_in(ends: Iterable[Any]) -> set[int]:
    """The AS numbers among endpoint keys from FlowQuery."""
    return {number for _, number, internet in ends if internet}


def error_percent(variance: float, value: int) -> float | None:
    """95% sampling error, or a lower estimate of it on merged rollup rows."""
    return round(196 * math.sqrt(max(variance, 0)) / value, 1) if value else None


@dataclass
class Sum:
    """Added-up flows. The fields match the columns of FlowQuery's detail SQL."""

    bytes_ab: int = 0
    bytes_ba: int = 0
    packets_ab: int = 0
    packets_ba: int = 0
    may_be_double: int = 0
    both_ways: int = 0
    records: int = 0
    samples: int = 0
    top_rate: int = 0
    byte_variance: float = 0
    packet_variance: float = 0

    @classmethod
    def of(cls, row: dict[str, Any]) -> Sum:
        return cls(**{name: row[name] for name in cls.__dataclass_fields__ if name in row})

    @property
    def bytes(self) -> int:
        return self.bytes_ab + self.bytes_ba

    @property
    def packets(self) -> int:
        return self.packets_ab + self.packets_ba

    def sampling(self, lower_bound: bool = False) -> dict[str, Any]:
        return {
            "estimated": self.samples > 0,
            "samples": self.samples,
            "one_in": (self.top_rate if self.samples else min(self.top_rate, 1)) or None,
            "bytes_error_percent": error_percent(self.byte_variance, self.bytes),
            "packets_error_percent": error_percent(self.packet_variance, self.packets),
            "low_confidence": self.records > 0 and 0 < self.samples < FEW_SAMPLES,
            "lower_bound": lower_bound and self.samples > 0,
        }

    def amounts(self, hours: int) -> dict[str, Any]:
        """`hours` with data. Without any, the amounts are null: nobody counted, which is not zero."""
        if not hours:
            return {"bytes": None, "packets": None, "bits_per_second": None}
        return {"bytes": self.bytes, "packets": self.packets, "bits_per_second": round(self.bytes * 8 / (hours * HOUR))}


class Answerer:
    """Names things and writes the parts that every answer has."""

    def __init__(self, settings: Settings, hosts: HostFile, db: ClickHouse) -> None:
        self.settings, self.hosts, self.db = settings, hosts, db
        self._names_paused_until = 0.0
        self._names_failed = self._names_on_trial = False

    # ---- names -------------------------------------------------------------------------

    async def provider_names(self, numbers: Iterable[int]) -> tuple[dict[int, str], list[tuple[str, str]]]:
        """Names from Akvorado's dictionary, and a note if it cannot be read. Never fails.

        A query of its own, so that a dictionary that is missing or cannot load spoils no answer.
        """
        wanted = sorted({n for n in numbers if n})  # 0 is "not known"
        if not wanted or not self.settings.providers:
            return {}, []
        if self._names_on_trial or time.monotonic() < self._names_paused_until:
            return {}, [NO_NAMES]
        # After a failure, one lookup tries first while the others do without.
        self._names_on_trial = trial = self._names_failed
        params = Params()
        try:
            rows = await self.db.rows(f"""SELECT number, toValidUTF8(dictGetOrDefault('default.asns', 'name', toUInt64(number), '')) AS name
FROM (SELECT arrayJoin({params.add(wanted, 'Array(UInt32)')}) AS number) WHERE name != ''""", params, NAMES_SECONDS)
        except QueryFailed as exc:
            if exc.code != "busy":  # no free slot says nothing about the dictionary
                self._names_failed, self._names_paused_until = True, time.monotonic() + NAMES_PAUSE_SECONDS
            return {}, [NO_NAMES]
        finally:
            if trial:
                self._names_on_trial = False
        self._names_failed = False
        return {row["number"]: row["name"] for row in rows}, []

    def provider(self, number: int, names: dict[int, str]) -> dict[str, Any]:
        name = names.get(number)
        return {"type": "provider", "as": number, "name": name, "label": f"{name} (AS{number})" if name else f"AS{number}" if number else "Internet, provider not known",
                "network": INTERNET, "item": f"as:{number}"}

    def endpoint(self, value: Any, network: str, names: dict[int, str]) -> dict[str, Any]:
        """A key from FlowQuery as a named thing. `item` is what to send back to filter on it."""
        address, number, internet = value
        parsed = parse_address(address)
        if internet and parsed.is_unspecified:
            return self.provider(number, names)
        host = self.hosts.by_address.get(parsed)
        item = f"host:{host.name}" if host else f"ip:{parsed}"
        return {
            "type": "internet_address" if internet else "host", "address": str(parsed), "name": host.name if host else None,
            "label": host.name if host else str(parsed), "kind": host.kind or None if host else None, "network": network or None,
            **({"as": number, "provider": names.get(number)} if internet else {}), "item": item,
        }

    def single_address(self, value: Any, network: str, names: dict[int, str]) -> dict[str, Any]:
        named = self.endpoint(value, network, names)
        return named if named["type"] == "provider" else named | {"label": named["address"], "item": f"ip:{named['address']}"}

    def exporter(self, address: Address) -> dict[str, Any]:
        known = self.hosts.exporters.get(address)
        return {"type": "exporter", "address": str(address), "name": known.name if known else None, "label": known.name if known else str(address), "item": str(address)}

    def exporter_names(self, addresses: Iterable[Address]) -> str:
        return ", ".join(self.exporter(a)["label"] for a in addresses)

    def group_name(self, by: str, key: tuple[Any, ...], row: dict[str, Any], names: dict[int, str]) -> dict[str, Any]:
        if by == "service":
            return service(*key)
        if by == "protocol":
            return {"type": "protocol", "number": key[0], "label": protocol_name(key[0]), "item": str(key[0])}
        if by == "exporter":
            return self.exporter(parse_address(key[0]))
        if by == "client_port":
            port, proto = key
            return {"type": "client_port", "port": port or None, "protocol": protocol_name(proto), "label": str(port) if port else "No clear client port",
                    "item": f"client:{port}/{proto}" if port else None}
        if by == "network_pair":
            return {"type": "network_pair", "a": key[0], "b": key[1], "label": f"Within {key[0]}" if key[0] == key[1] else f"{key[0]} and {key[1]}"}
        name = self.single_address if by.endswith("_ip") else self.endpoint
        if by == "pair":
            a, b = name(key[0], row["network_a"], names), name(key[1], row["network_b"], names)
            return {"type": "pair", "a": a, "b": b, "label": f"{a['label']} and {b['label']}"}
        if by == "peer":
            peer, used = name(key[0], row["network_b"], names), service(*key[1:])
            return {"type": "peer", "peer": peer, "service": used, "label": f"{peer['label']}, {used['label']}"}
        return name(key[0], row["network_a" if by.startswith("a") else "network_b"], names)

    # ---- what the switches can see -----------------------------------------------------

    def _place(self, item: Item) -> str:
        if item.kind == "as" or item.value == INTERNET and item.kind == "network":
            return INTERNET
        if item.kind == "network":
            return self.hosts.behind(item.value)
        if item.kind == "host":
            return self.hosts.host_behind(self.hosts.hosts[item.value])
        block = item.blocks[0]
        if block.num_addresses == 1 and (host := self.hosts.by_address.get(block.network_address)):
            return self.hosts.host_behind(host)
        if not any(block.version == n.version and block.overlaps(n) for n in NOT_INTERNET):
            return INTERNET
        for name, place in self.hosts.networks.items():
            if any(block.version == c.version and block.subnet_of(c) for c in place.cidrs):
                return place.behind
        return ""

    def _places(self, items: tuple[Item, ...]) -> set[str]:
        return {self._place(i) for i in items if not i.exclude} or {""}

    def is_blind(self, q: Question) -> bool:
        """True if everything asked for goes past the switches. Needs the host file."""
        # One group that is out of sight is enough for a side: all of its traffic is in it.
        return all(any({self._place(i) for i in group} <= {"gateway", INTERNET} for group in must_match(side)) for side in (q.a, q.b))

    # ---- the parts of every answer -----------------------------------------------------

    def answer_status(self, seen: bool, period: Period, blind: bool) -> str:
        if seen:
            return "ok"
        if blind:
            return "cannot_see"
        if period.covered_hours:
            return "no_traffic"
        return "no_data" if period.count("no_data") else "not_kept"

    def envelope(self, period: Period, total: Sum, *, blind: bool, reason: str = "", notes: Iterable[tuple[str, str]] = (), source_table: Table | None = None) -> dict[str, Any]:
        status, hours = self.answer_status(total.records > 0, period, blind), period.hours
        gone, silent, partial = (period.count(s) for s in ("not_kept", "no_data", "partial"))
        out: list[tuple[str, str]] = []
        if status == "cannot_see":
            out.append(("cannot_see", "The switches cannot see this. It goes through the gateway, whose flows are stored but not in the totals. A blind spot, not a quiet time."))
        if status == "no_traffic":
            proof = "Sampling can miss small conversations." if self.settings.coverage else NO_PROOF
            out.append(("no_traffic", f"None seen in {plural(period.covered_hours, 'hour')} with data. {proof}"))
        if gone:
            table = f"{SOURCE_NAMES[period.source]} kept for {period.facts.kept[period.source].text}, back to {iso(period.oldest)}."
            out.append(("not_kept", f"{table} {'The whole period is' if gone == hours else f'{gone:,} of the {hours:,} hours asked for are'} older and not in this answer."))
        if period.first_record is None:
            out.append(("recording_started", "No flow was ever recorded."))
        elif before := period.hours_before_first_record:
            older = period.facts.first_raw if period.source != "raw" else None
            raw = f" Raw flows go back to {iso(older)}; ask with source=raw." if older and older < period.first_record else ""
            out.append(("recording_started", f"Recording started at {iso(period.first_record)}. Nothing was recorded in the {plural(before, 'hour')} before it.{raw}"))
        if gaps := silent - period.hours_before_first_record:
            out.append(("no_data", f"{plural(gaps, 'hour')} without data: no exporter sent anything. A gap, not a quiet time."))
        if partial:
            out.append(("reads_low", f"Reads low: in {plural(partial, 'hour')} not every exporter sent flows ({self.exporter_names(period.partial_exporters)}). A silent exporter is either quiet or broken; flows cannot tell."))
        if period.cut_at_end:
            out.append(("not_over", f"Only finished hours are counted, so this ends at {iso(period.end)}."))
        if total.may_be_double and self.settings.coverage:
            out.append(("may_be_double", "Traffic between networks may be counted twice if two devices report it."))
        elif total.may_be_double:
            unsure = "" if self.hosts.networks else " Without a host file, every pair of networks is suspected."
            out.append(("may_be_double", "Traffic between two networks can be counted up to twice: when both hosts are on the switches and the gateway "
                        f"routes between them, a packet is sampled on the way up and again on the way back.{unsure}"))
        out += notes
        out.append(("seen_only", self.settings.coverage or SEEN_ONLY))
        return {
            "status": status,
            "complete": period.count("full") == hours and status != "cannot_see",
            "source": {
                "name": period.source, "table": (source_table or TABLES[period.source]).name, "reason": reason,
                "kept_for": period.facts.kept[period.source].text, "goes_back_to": iso(period.oldest) if period.oldest else None,
            },
            "period": {
                "asked": {"from": iso(period.start), "to": iso(period.end)}, "covered": period.covered_range(),
                "hours": {"asked": hours, "full": period.count("full"), "partial": partial, "no_data": silent, "not_kept": gone},
                "recording_started": iso(period.first_record) if period.first_record else None,
            },
            "sampling": total.sampling(period.source != "raw"),
            "double_counting": {"possible": total.may_be_double > 0, "bytes": total.may_be_double},
            "notes": [{"code": code, "text": text} for code, text in out],
        }

    def slot_list(self, slots: list[Slot], size: str) -> dict[str, Any]:
        return {
            "size": size, "timezone": self.settings.timezone if size == "day" else "UTC",
            "start": [iso(s.start) for s in slots],
            "state": [s.state for s in slots], "hours_with_data": [s.covered for s in slots],
        }

    @staticmethod
    def track(values: dict[str, int], slots: list[Slot], unit: str = "bytes") -> list[int | None]:
        """One value per slot. null means nobody counted; 0 means counted and none seen."""
        result: list[int | None] = []
        for slot in slots:
            value = values.get(str(slot.key), 0)
            if not slot.covered:
                result.append(None)
            else:
                result.append(round(value * 8 / (slot.covered * HOUR)) if unit == "rate" else value)
        return result

    def hours_counted(self, q: Question, total: Sum, period: Period) -> int:
        """Hours that amounts can be given for. None if the switches cannot see any of it."""
        return 0 if self.is_blind(q) and not total.records else period.covered_hours

    async def why_empty(self, q: Question, total: Sum) -> list[tuple[str, str]]:
        """Notes for an answer without traffic."""
        if total.records:
            return []
        notes = await self.unknown_networks(q.a + q.b)
        if not self.is_blind(q) and "gateway" in self._places(q.a) | self._places(q.b):
            notes.append(("partly_blind", "Devices behind the gateway are only seen when they talk to something on the switches."))
        return notes

    async def unknown_networks(self, items: tuple[Item, ...]) -> list[tuple[str, str]]:
        """An empty answer for a misspelt network must not look like a quiet network."""
        asked = {i.value for i in items if i.kind == "network"} - set(SPECIAL_ZONES) - set(self.hosts.networks)
        if not asked:
            return []
        rows = await self.db.rows("SELECT DISTINCT toString(arrayJoin([src_zone, dst_zone])) AS zone FROM heavyflow.zone_hourly WHERE counted")
        return [("unknown_network", f"No counted flow was ever seen in a network called {name!r}. Check the spelling.") for name in sorted(asked - {r["zone"] for r in rows})]
