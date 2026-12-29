"""The two-sided explorer, and one host."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.answer import Answerer, Sum, key_of, providers_in, together
from app.errors import QueryFailed, Refused
from app.hosts import parse_address
from app.period import HOUR, Period, Slot, load_facts, slot_size
from app.query import ENDPOINT_BREAKDOWNS, NARROW_ADDRESSES, FlowQuery, Question, Span, Table, choose_source, is_narrow, parse_item
from app.services import protocol_name

WEEKS_BEFORE = 4
# How many days a question over whole networks may cover. Measured times are in docs/api.md.
BROAD_RAW_DAYS = 2
BROAD_PAIR_DAYS = 92
ONE_PASS = ("service", "protocol", "exporter", "network_pair")
SUM_FIELDS = ("bytes_ab", "bytes_ba", "packets_ab", "packets_ba", "may_be_double", "both_ways", "records", "samples", "byte_variance", "packet_variance")


def _sum_rows(rows: list[dict[str, Any]], fold_ab: bool) -> dict[str, Any]:
    """Adds up all groups of a one-pass query into the total row."""
    total: dict[str, Any] = {name: 0 for name in SUM_FIELDS} | {"top_rate": 0, "senders": {}, "track_ab": {}, "track_ba": {}}
    for row in rows:
        for name in SUM_FIELDS:
            total[name] += row[name]
        total["top_rate"] = max(total["top_rate"], row["top_rate"])
        for track in ("track_ab", "track_ba"):
            for k, v in row[track].items():
                total[track][k] = total[track].get(k, 0) + v
    if fold_ab:
        # network_pair swaps both-ways rows so A-B and B-A share one row; a one-sided total keeps them in a_to_b.
        total["bytes_ab"], total["bytes_ba"] = total["bytes_ab"] + total["bytes_ba"], 0
        total["packets_ab"], total["packets_ba"] = total["packets_ab"] + total["packets_ba"], 0
        for k, v in total["track_ba"].items():
            total["track_ab"][k] = total["track_ab"].get(k, 0) + v
        total["track_ba"] = {}
    return total


def check_cost(q: Question, period: Period) -> None:
    """Refuses questions that would keep ClickHouse busy for too long."""
    if period.source == "raw":
        limit_broad(q, period, BROAD_RAW_DAYS, "Raw flows")
    elif period.source == "hourly" and q.by in ("pair", "peer"):
        limit_broad(q, period, BROAD_PAIR_DAYS, "Host pairs")


def limit_broad(q: Question, period: Period, days: int, what: str) -> None:
    """The one cost rule: how long a question may be when neither side is only hosts and small ranges."""
    if not is_narrow(q) and period.end - period.read_from > timedelta(days=days):
        raise Refused("too_broad", f"{what} between whole networks or providers can be asked for {days} days at a time. "
                      f"Name hosts or ranges of at most {NARROW_ADDRESSES} addresses together on one side, or ask for a shorter period.")


def _unique_utc(wall: datetime, zone: ZoneInfo) -> int | None:
    """The UTC hour for a local wall time, or None when a clock change skips or repeats it."""
    first, second = (wall.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc) for fold in (0, 1))
    if first != second or first.astimezone(zone).replace(tzinfo=None) != wall:
        return None
    return int(first.timestamp())


class Explorer(Answerer):
    async def explore(self, q: Question, slot: str = "auto") -> dict[str, Any]:
        source, reason = choose_source(q)
        facts = await load_facts(self.db)
        if len(q.exporters) == 1 and facts.counted_from.get(q.exporters[0], 0) is None:
            q = replace(q, uncounted=True)
        return await self._explore(q, slot, Period(q.span, facts, source), reason)

    async def _explore(self, q: Question, slot: str, period: Period, reason: str) -> dict[str, Any]:
        check_cost(q, period)
        size = slot_size(slot, period.hours)
        table = await period.raw_table(self.db, q.uncounted)
        (total, rows, group_count), _ = await together(self._flows(q, period, size, table), period.load_coverage(self.db, self.hosts, q.exporters, q.uncounted, table))
        whole, blind = Sum.of(total), self.is_blind(q)
        slots, hours = period.slots(size, self.settings.timezone), self.hours_counted(q, whole, period)
        if blind and not whole.records:
            slots = [slot.unseen() for slot in slots]
        providers = providers_in(part for row in rows for part in row["k"] if isinstance(part, list))
        asked = list(dict.fromkeys(int(i.value) for i in q.a + q.b if i.kind == "as"))
        names, no_names = await self.provider_names(providers | set(asked))
        notes = await self.why_empty(q, whole) + no_names
        if q.uncounted:
            why = "It is not included in the totals." if self.settings.coverage else "It is in no total, because the switches count most of it."
            notes.append(("not_counted", f"What {self.exporter_names(q.exporters)} itself reports. {why}"))
        size_of = (lambda s: s.packets) if q.unit == "packets" else (lambda s: s.bytes)
        groups = []
        for row in rows:
            amount = Sum.of(row)
            groups.append(self.group_name(q.by, key_of(row["k"]), row, names) | self._directions(amount, row, slots, q, hours) | {
                "share_percent": round(100 * size_of(amount) / size_of(whole), 2) if size_of(whole) else None,
                "sampling": amount.sampling(period.source != "raw"),
                "may_be_double_bytes": amount.may_be_double,
                "main_sender": max(row["senders"], key=lambda name: row["senders"][name], default=None),
            })
        if period.source == "hourly" and q.by in ENDPOINT_BREAKDOWNS and providers:
            notes.append(("by_provider", "Internet addresses are grouped by provider (AS number). Ask with source=raw for single addresses."))
        return self.envelope(period, whole, blind=blind, reason=reason, notes=notes, source_table=table) | {
            "question": {
                "a": [i.text for i in q.a], "b": [i.text for i in q.b], "direction": q.direction, "by": q.by, "unit": q.unit,
                "exporters": [str(e) for e in q.exporters], "protocols": [protocol_name(p) for p in q.protocols],
                "providers": [self.provider(number, names) for number in asked],
            },
            "slots": self.slot_list(slots, size),
            "total": self._directions(whole, total, slots, q, hours) | {"both_ways_bytes": whole.both_ways if hours else None},
            "groups": groups,
            "rest": self._rest(total, rows, group_count, slots, q, hours, period.source != "raw"),
        }

    async def _flows(self, q: Question, period: Period, size: str, table: Table) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
        nothing: dict[str, Any] = {"senders": {}, "track_ab": {}, "track_ba": {}}
        if period.read_from >= period.end:
            return nothing, [], 0
        query, zone = FlowQuery(q, period.source, period.read_from, period.end, self.hosts, table), self.settings.timezone
        if q.by in ONE_PASS and not (q.by == "network_pair" and q.direction == "both" and not q.one_sided):
            try:
                rows = await self.db.rows(*query.all_groups(size, zone))
            except QueryFailed as exc:
                # A port scan can leave thousands of services. Then ask as for any other breakdown.
                if exc.code not in ("too_many_rows", "too_much_memory"):
                    raise
            else:
                return (_sum_rows(rows, q.by == "network_pair" and q.direction == "both"), rows[:q.limit], len(rows)) if rows else (nothing, [], 0)

        async def largest() -> tuple[list[dict[str, Any]], int]:
            ranked = await self.db.rows(*query.ranking())
            if not ranked:
                return [], 0
            keys = [key_of(row["k"]) for row in ranked]
            found = {key_of(row["k"]): row for row in await self.db.rows(*query.details(size, zone, keys))}
            return [found[key] for key in keys if key in found], ranked[0]["group_count"]

        total, (rows, count) = await together(self.db.rows(*query.total(size, zone)), largest())
        return total[0] if total else nothing, rows, count

    def _directions(self, amount: Sum, row: dict[str, Any], slots: list[Slot], q: Question, hours: int) -> dict[str, Any]:
        def way(name: str, size: int, packets: int, values: dict[str, int]) -> dict[str, Any]:
            return {name: {"bytes": size if hours else None, "packets": packets if hours else None, "track": self.track(values, slots, q.unit)}}

        result = amount.amounts(hours)
        if q.direction != "b_to_a":
            result |= way("a_to_b", amount.bytes_ab, amount.packets_ab, row["track_ab"])
        if q.direction != "a_to_b":
            result |= way("b_to_a", amount.bytes_ba, amount.packets_ba, row["track_ba"])
        return result

    def _rest(self, total: dict[str, Any], rows: list[dict[str, Any]], count: int, slots: list[Slot], q: Question, hours: int, lower_bound: bool = False) -> dict[str, Any] | None:
        """Everything smaller than the rows shown, so that the parts always add up to the total."""
        if count <= len(rows):
            return None
        shown = [Sum.of(row) for row in rows]
        whole = Sum.of(total)
        left = Sum(**{n: getattr(whole, n) - sum(getattr(s, n) for s in shown) for n in Sum.__dataclass_fields__ if n != "top_rate"}, top_rate=whole.top_rate)
        # Both directions together: pairs may be turned around, so only the sum is meaningful.
        track = {k: total["track_ab"].get(k, 0) + total["track_ba"].get(k, 0) for k in total["track_ab"].keys() | total["track_ba"].keys()}
        for row in rows:
            for values in (row["track_ab"], row["track_ba"]):
                for k, v in values.items():
                    track[k] = track.get(k, 0) - v
        return {"count": count - len(rows)} | left.amounts(hours) | {"track": self.track(track, slots, q.unit), "sampling": left.sampling(lower_bound), "may_be_double_bytes": left.may_be_double}

    # ---- against the weeks before ------------------------------------------------------

    async def usual(self, q: Question, period: Period) -> dict[str, Any] | None:
        """Full hours against the same local weekday and hour of the four weeks before."""
        if period.hours > 7 * 24 or period.source == "raw":
            return None
        zone = ZoneInfo(self.settings.timezone)
        # Extra hours cover any clock-change shift in the weeks before.
        before = Period(Span(start=period.start - timedelta(weeks=WEEKS_BEFORE, hours=3), end=period.end), period.facts, period.source)
        rows, _ = await together(
            self.db.rows(*FlowQuery(q, period.source, before.read_from, before.end, self.hosts).total("hour", self.settings.timezone)),
            before.load_coverage(self.db, self.hosts, q.exporters, q.uncounted),
        )
        values = {int(k): v for k, v in rows[0]["track_ab"].items()} if rows else {}
        for k, v in (rows[0]["track_ba"].items() if rows else ()):
            values[int(k)] = values.get(int(k), 0) + v
        first, start = int(before.start.timestamp()), int(period.start.timestamp())
        now = usual = 0.0
        compared = 0
        for moment in range(start, int(period.end.timestamp()), HOUR):
            i = (moment - first) // HOUR
            if before.states[i] != "full":
                continue
            wall = datetime.fromtimestamp(moment, timezone.utc).astimezone(zone).replace(tzinfo=None)
            if _unique_utc(wall, zone) != moment:
                continue
            earlier = []
            for weeks in range(1, WEEKS_BEFORE + 1):
                was = _unique_utc(wall - timedelta(weeks=weeks), zone)
                if was is not None and (was - first) % HOUR == 0 and 0 <= (j := (was - first) // HOUR) < before.hours:
                    if before.states[j] == "full" and before.due[j] == before.due[i]:
                        earlier.append(was)
            if earlier:
                compared += 1
                now += values.get(moment, 0)
                usual += sum(values.get(was, 0) for was in earlier) / len(earlier)
        return {
            "hours_compared": compared, "hours": period.hours, "bytes": round(now), "usual_bytes": round(usual),
            "change_percent": round(100 * (now / usual - 1), 1) if usual else None,
        }

    async def host(self, name: str, span: Span, limit: int, slot: str) -> dict[str, Any]:
        """One host: a track for each host and service it talks to."""
        try:
            address = parse_address(name)
        except ValueError:
            if name not in self.hosts.hosts:
                raise Refused("unknown_host", "No host has this name. Use its address, or add it to the host file.", 404) from None
            known = self.hosts.hosts[name]
        else:
            known = self.hosts.by_address.get(address)
        item = parse_item(f"host:{known.name}" if known else f"ip:{address}", self.hosts)
        q = Question(span, a=(item,), by="peer", limit=limit)
        source, reason = choose_source(q)
        facts = await load_facts(self.db)
        period = Period(span, facts, source)
        answer, usual = await together(self._explore(q, slot, period, reason), self.usual(q, Period(span, facts, source)))
        return answer | {
            "host": {
                "name": known.name if known else None, "kind": known.kind or None if known else None, "behind": self._place(item) or None,
                "addresses": [str(a) for a in known.addresses] if known else [str(address)],
            },
            "usual": usual,
        }
