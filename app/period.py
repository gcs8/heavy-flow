"""When: retention, coverage and time slots.

Every answer is held against exporter_hourly, which says for each hour which exporters sent
anything and their first and last flow. A missing hour is a gap in the data and never becomes
a zero. "full" only means every expected exporter sent flows near the start and end of the
hour (or in the neighbouring hour), not that nothing was missing in between.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.clickhouse import ClickHouse, Params
from app.errors import QueryFailed, Refused
from app.hosts import Address, HostFile, parse_address
from app.query import RAW_COUNTED, TABLES, Span, Table, time_sql

HOUR = 3600
# An exporter that stops or starts this long before or after the hour leaves a partial hour.
# Gaps inside an hour with flows near both ends still count as "full".
QUIET_SECONDS = 300
# An exporter is missed when it sent something this long before the period.
LOOKBACK = timedelta(days=7)
MAX_HOUR_SLOTS = 31 * 24

SOURCE_TABLES = {"raw": "default.flows", "hourly": "heavyflow.endpoint_hourly", "zone": "heavyflow.zone_hourly"}
SOURCE_NAMES = {"raw": "Raw flows are", "hourly": "The hourly rollup is", "zone": "Network totals are"}
UNIT_SECONDS = {"Second": 1, "Minute": 60, "Hour": HOUR, "Day": 86400, "Week": 7 * 86400}
UNIT_MONTHS = {"Month": 1, "Quarter": 3, "Year": 12}


def iso(moment: datetime | int) -> str:
    moment = datetime.fromtimestamp(moment, timezone.utc) if isinstance(moment, int) else moment
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def plural(count: int, word: str) -> str:
    return f"{count:,} {word}{'' if count == 1 else 's'}"


@dataclass(frozen=True)
class Kept:
    """How long one table keeps rows, read from its TTL. No amount means it has no limit."""

    amount: int = 0
    unit: str = ""

    @property
    def text(self) -> str:
        if not self.amount:
            return "no limit"
        seconds = self.amount * UNIT_SECONDS.get(self.unit, 0)
        for unit in ("day", "hour"):
            if seconds and seconds % UNIT_SECONDS[unit.title()] == 0:
                return plural(seconds // UNIT_SECONDS[unit.title()], unit)
        return plural(self.amount, self.unit.lower())

    def oldest(self, now: datetime) -> datetime | None:
        """The first hour that is certainly still complete."""
        if not self.amount:
            return None
        if self.unit in UNIT_SECONDS:
            limit = now - timedelta(seconds=self.amount * UNIT_SECONDS[self.unit])
        else:
            months = now.year * 12 + now.month - 1 - self.amount * UNIT_MONTHS[self.unit]
            # The 1st plus the day of the month never comes out too early.
            limit = now.replace(year=months // 12, month=months % 12 + 1, day=1) + timedelta(days=now.day - 1)
        return limit.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)


def parse_ttl(engine: str) -> Kept:
    """The delete rule from system.tables.engine_full, such as "TTL hour + toIntervalYear(1)"."""
    if " TTL " not in engine:
        return Kept()
    match = re.search(r" TTL \w+ \+ toInterval(Second|Minute|Hour|Day|Week|Month|Quarter|Year)\((\d+)\)(?: DELETE)?(?: SETTINGS|$)", engine)
    if not match or int(match[2]) == 0:
        raise QueryFailed("retention_unreadable", "How long a table is kept cannot be read from its TTL, so no answer can be trusted.")
    return Kept(int(match[2]), match[1])


@dataclass(frozen=True)
class Facts:
    now: datetime
    kept: dict[str, Kept]
    first_rollup: datetime | None = None  # the oldest record there is; None if there is none at all
    first_raw: datetime | None = None
    counted_from: dict[Address, int | None] = field(default_factory=dict)  # first hour that counts; None if none ever did
    counted_kept: Kept | None = None  # heavyflow.flows_counted TTL; None if absent, unreadable or ungranted

    @property
    def last_full_hour(self) -> datetime:
        return self.now.replace(minute=0, second=0, microsecond=0)


async def load_facts(db: ClickHouse) -> Facts:
    # Only a plain min() is answered from the parts' own minimum; minOrNull() reads every raw flow. 0 means none.
    rows = await db.rows("""SELECT toUnixTimestamp(now()) AS now, database || '.' || name AS full_name, engine_full,
    (SELECT toUnixTimestamp(minOrNull(hour)) FROM heavyflow.exporter_hourly) AS first_rollup,
    (SELECT toUnixTimestamp(toStartOfHour(min(TimeReceived), 'UTC')) FROM default.flows) AS first_raw,
    (SELECT groupArray((toString(exporter), since, ever)) FROM (SELECT exporter, toUnixTimestamp(minIf(hour, counted)) AS since, max(counted) AS ever FROM heavyflow.zone_hourly GROUP BY exporter)) AS counted_from
FROM system.tables
WHERE database IN ('default', 'heavyflow') AND name IN ('flows', 'flows_counted', 'endpoint_hourly', 'zone_hourly')""")
    engines = {row["full_name"]: row["engine_full"] for row in rows}
    if missing := [name for name in SOURCE_TABLES.values() if name not in engines]:
        raise QueryFailed("not_installed", f"ClickHouse has no {missing[0]}, or the account may not read it. See docs/external.md and sql/reader.sql.")
    now, rollup, raw = (datetime.fromtimestamp(t, timezone.utc) if (t := rows[0][name]) else None for name in ("now", "first_rollup", "first_raw"))
    counted_kept: Kept | None = None
    if RAW_COUNTED.name in engines:
        try:
            counted_kept = parse_ttl(engines[RAW_COUNTED.name])
        except QueryFailed:
            counted_kept = None
    return Facts(now, {s: parse_ttl(engines[name]) for s, name in SOURCE_TABLES.items()}, rollup, raw,
                 {parse_address(address): since if ever else None for address, since, ever in rows[0]["counted_from"]},
                 counted_kept)


@dataclass(frozen=True)
class Slot:
    key: int  # what ClickHouse calls the slot
    start: int
    end: int
    hours: tuple[str, ...]  # state of each hour

    @property
    def state(self) -> str:
        states = set(self.hours)
        if len(states) == 1:
            return self.hours[0]
        # Without a single hour of data, a day is not "partial".
        return "partial" if self.covered else "no_data"

    @property
    def covered(self) -> int:
        return sum(state in ("full", "partial") for state in self.hours)

    def unseen(self) -> Slot:
        """The same slot for traffic that the switches cannot see."""
        return Slot(self.key, self.start, self.end, ("cannot_see",) * len(self.hours))


class Period:
    """The hours asked for, and what is known about each of them."""

    def __init__(self, span: Span, facts: Facts, source: str) -> None:
        end = facts.last_full_hour
        self.facts, self.source, self.cut_at_end = facts, source, False
        self.start = span.start or end - timedelta(hours=span.hours)
        self.end = span.end or end
        if self.end > end:
            self.end, self.cut_at_end = end, True
        if self.start >= self.end:
            raise Refused("not_over", f"This period has no finished hour yet. The last one ended at {iso(end)}.")
        oldest = facts.kept[source].oldest(facts.now)
        self.oldest = oldest
        # Rows older than this may still be there until ClickHouse drops the part. They are not used.
        self.read_from = min(max(self.start, oldest), self.end) if oldest else self.start
        self.states: list[str] = []
        self.exporters: list[Address] = []
        self.partial_exporters: list[Address] = []
        self.silent_hours: dict[Address, list[int]] = {}  # only of expected exporters
        self.heard: dict[Address, set[int]] = {}  # hours with flows of any exporter, counted or not
        self.due: list[int] = []  # how many expected exporters had begun, for each hour
        self.hours_before_first_record = 0
        self.counted: dict[Address, bool] = {}  # exporters seen in the period or the week before
        # Raw flows can be older than the rollup, and the rollup remembers flows that are gone by now.
        known = [t for t in (facts.first_rollup, facts.first_raw if source == "raw" else None) if t]
        self.first_record = min(known, default=None)
        self.first_source = "raw" if self.first_record and self.first_record != facts.first_rollup else "zone"

    @property
    def hours(self) -> int:
        return int((self.end - self.start).total_seconds()) // HOUR

    async def raw_table(self, db: ClickHouse, uncounted: bool = False) -> Table:
        """Use flows_counted for counted raw questions when it exists and reaches back far enough."""
        if self.source != "raw" or uncounted or self.facts.counted_kept is None:
            return TABLES[self.source]
        oldest = self.facts.counted_kept.oldest(self.facts.now)
        if oldest is not None and self.read_from < oldest:
            return TABLES["raw"]
        if self.read_from >= self.end:
            return RAW_COUNTED
        first = (await db.rows("SELECT toUnixTimestamp(min(TimeReceived)) AS first FROM heavyflow.flows_counted"))[0]["first"]
        if not first:
            return TABLES["raw"]
        if first <= int(self.read_from.timestamp()):
            return RAW_COUNTED
        # Recording may have begun inside the first hour; use flows_counted only if default.flows has no counted flow earlier.
        first_raw = self.facts.first_raw
        if first_raw is None or first >= int(first_raw.timestamp()) + HOUR:
            return TABLES["raw"]
        since, until = max(self.read_from, first_raw), min(self.end, datetime.fromtimestamp(first, timezone.utc))
        if since >= until:
            return RAW_COUNTED
        params = Params()
        earlier = await db.rows(
            f"SELECT 1 FROM heavyflow.flows_classified WHERE {time_sql(TABLES['raw'], since, until, params)} AND counted LIMIT 1 SETTINGS use_skip_indexes = 0",
            params,
        )
        return TABLES["raw"] if earlier else RAW_COUNTED

    async def load_coverage(self, db: ClickHouse, hosts: HostFile, only: tuple[Address, ...] = (), uncounted: bool = False, table: Table | None = None) -> None:
        params = Params()
        look = self.start - LOOKBACK
        window = time_sql(TABLES["zone"], look, self.end + timedelta(hours=1), params)
        # Exporters whose flows are never counted do not matter for any total.
        rows = await db.rows(f"""SELECT exporter, groupArray(h) AS hours, groupArray(a) AS firsts, groupArray(z) AS lasts,
    exporter IN (SELECT exporter FROM heavyflow.zone_hourly WHERE counted AND {window}) AS is_counted
FROM (SELECT exporter, toUnixTimestamp(hour) AS h, toUnixTimestamp(min(first_flow)) AS a, toUnixTimestamp(max(last_flow)) AS z
    FROM heavyflow.exporter_hourly WHERE {window} GROUP BY exporter, hour)
GROUP BY exporter ORDER BY exporter""", params)
        seen = {parse_address(row["exporter"]): dict(zip(row["hours"], zip(row["firsts"], row["lasts"]))) for row in rows if row["is_counted"]}
        self.heard = {parse_address(row["exporter"]): set(row["hours"]) for row in rows}
        never_counted = {parse_address(row["exporter"]) for row in rows if not row["is_counted"]}
        never_counted |= {a for a, since in self.facts.counted_from.items() if since is None}
        if uncounted:  # judge it by its own hours
            seen |= {a: next((dict(zip(row["hours"], zip(row["firsts"], row["lasts"]))) for row in rows if parse_address(row["exporter"]) == a), {}) for a in only}
        # flows_counted is filled together with exporter_hourly, so they share their gaps. default.flows can have hours
        # that both lack, for example while the rollup was disconnected.
        if self.source == "raw" and not (table == RAW_COUNTED and self._rollup_covers_raw()):
            await self._read_raw_hours(db, seen, never_counted)
        configured = {address: exporter.exports for address, exporter in hosts.exporters.items()}
        expected = {a for a, exports in configured.items() if exports} | {a for a in seen if configured.get(a, True)}
        if not uncounted and (left_out := never_counted & set(only)):
            raise Refused("not_counted", f"Flows from {min(map(str, left_out))} are stored but not counted, so they are in no total. Ask for this exporter alone in Explore to see them.")
        self.exporters = sorted(set(only) or expected - never_counted, key=str)
        self.counted = {a: True for a in seen} | {a: False for a in never_counted}
        self._judge({a: seen.get(a, {}) for a in only} if only else seen)

    def _rollup_covers_raw(self) -> bool:
        """True when exporter_hourly reaches back as far as this period and the raw flows do."""
        if self.read_from >= self.end:
            return True
        rollup, raw = self.facts.first_rollup, self.facts.first_raw
        if rollup is None or raw is None:
            return False
        # Before first_record neither table has rows; from there on, both must cover read_from.
        covered = max(self.read_from, self.first_record) if self.first_record else self.read_from
        return rollup <= covered and (raw < covered or raw == rollup)

    async def _read_raw_hours(self, db: ClickHouse, seen: dict[Address, dict[int, tuple[int, int]]], never_counted: set[Address]) -> None:
        """Inside the period, raw flows speak for themselves: they may lack hours that the rollup
        has, and the other way round for hours before the rollup was installed."""
        if self.read_from >= self.end:
            return
        params = Params()
        rows = await db.rows(f"""SELECT exporter, groupArray(h) AS hours, groupArray(a) AS firsts, groupArray(z) AS lasts
FROM (SELECT CAST(ExporterAddress, 'IPv6') AS exporter, toUnixTimestamp(toStartOfHour(TimeReceived, 'UTC')) AS h,
    toUnixTimestamp(min(TimeReceived)) AS a, toUnixTimestamp(max(TimeReceived)) AS z
    FROM default.flows WHERE {time_sql(TABLES['raw'], self.read_from, self.end, params)} GROUP BY exporter, h)
GROUP BY exporter""", params)
        raw = {parse_address(row["exporter"]): dict(zip(row["hours"], zip(row["firsts"], row["lasts"]))) for row in rows}
        if unknown := raw.keys() - seen.keys() - never_counted:
            params = Params()
            listed = params.add([str(a) if a.version == 6 else f"::ffff:{a}" for a in unknown], "Array(IPv6)")
            counted = await db.rows(f"""SELECT DISTINCT exporter FROM heavyflow.flows_classified
WHERE {time_sql(TABLES['raw'], self.read_from, self.end, params)} AND exporter IN {listed} AND counted""", params)
            seen |= {parse_address(row["exporter"]): {} for row in counted}
            never_counted |= unknown - seen.keys()
        first, end = int(self.read_from.timestamp()), int(self.end.timestamp())
        for address, hours in seen.items():
            around = {h: flows for h, flows in hours.items() if not first <= h < end}
            seen[address] = around | raw.get(address, {})

    def _judge(self, seen: dict[Address, dict[int, tuple[int, int]]]) -> None:
        first, now = int(self.start.timestamp()), int(self.facts.now.timestamp())
        oldest = int(self.read_from.timestamp())
        known_from = int((self.start - LOOKBACK).timestamp())
        # Before the first record nothing was recorded, so nothing was thrown away either. That is
        # only known while the record itself is younger than the limit of the table it is in.
        limit, began = self.facts.kept[self.first_source].oldest(self.facts.now), self.first_record
        end = int(self.end.timestamp())
        recorded_from = end if not began else int(began.timestamp()) if limit is None or began > limit else 0
        self.hours_before_first_record = max(0, min(recorded_from, end) - first) // HOUR
        # An exporter that began after the rollup did is not missed before that. It was off, not broken.
        rollup = int(self.facts.first_rollup.timestamp()) if self.facts.first_rollup else 0
        begins = {a: since for a in {*self.exporters, *seen} if (since := self.facts.counted_from.get(a) or 0) > rollup}
        self.due = [sum(begins.get(a, 0) <= hour for a in self.exporters) for hour in range(first, end, HOUR)]
        partial = set()
        for hour in range(first, end, HOUR):
            if hour < recorded_from:
                self.states.append("no_data")
                continue
            if hour < oldest:
                self.states.append("not_kept")
                continue
            whole, any_data = True, any(hour in hours and begins.get(a, 0) <= hour for a, hours in seen.items())
            for address in self.exporters:
                if hour < begins.get(address, 0):
                    continue
                hours = seen.get(address, {})
                flows = hours.get(hour)
                if not flows:
                    whole = False
                    partial.add(address)
                    self.silent_hours.setdefault(address, []).append(hour)
                    continue
                stopped = flows[1] < hour + HOUR - QUIET_SECONDS and hour + HOUR not in hours and now > flows[1] + 2 * QUIET_SECONDS
                started = flows[0] > hour + QUIET_SECONDS and hour - HOUR not in hours and hour > known_from
                if stopped or started:
                    whole = False
                    partial.add(address)
            self.states.append("no_data" if not any_data else "full" if whole else "partial")
        self.partial_exporters = sorted(partial, key=str)

    def count(self, *states: str) -> int:
        return sum(state in states for state in self.states)

    @property
    def covered_hours(self) -> int:
        return self.count("full", "partial")

    def covered_range(self) -> dict[str, str] | None:
        good = [i for i, state in enumerate(self.states) if state in ("full", "partial")]
        if not good:
            return None
        first = int(self.start.timestamp())
        return {"from": iso(first + good[0] * HOUR), "to": iso(first + (good[-1] + 1) * HOUR)}

    def slots(self, size: str, zone: str) -> list[Slot]:
        first = int(self.start.timestamp())
        if size == "hour":
            return [Slot(first + i * HOUR, first + i * HOUR, first + (i + 1) * HOUR, (state,)) for i, state in enumerate(self.states)]
        local = ZoneInfo(zone)
        day, days = self.start.astimezone(local).date(), []
        while True:
            midnight = int(datetime(day.year, day.month, day.day, tzinfo=local).timestamp())
            if midnight >= self.end.timestamp():
                break
            days.append(midnight)
            day += timedelta(days=1)
        members: dict[int, list[str]] = {midnight: [] for midnight in days}
        starts: dict[int, int] = {}
        for i, state in enumerate(self.states):
            hour = first + i * HOUR
            midnight = days[max(0, bisect_right(days, hour) - 1)]
            members[midnight].append(state)
            starts.setdefault(midnight, hour)
        return [Slot(m, starts[m], starts[m] + len(states) * HOUR, tuple(states)) for m, states in members.items() if states]


def slot_size(asked: str, hours: int) -> str:
    if asked == "auto":
        return "hour" if hours <= 7 * 24 else "day"
    if asked == "hour" and hours > MAX_HOUR_SLOTS:
        raise Refused("too_many_slots", "Hourly slots are limited to 31 days. Use slot=day.")
    return asked
