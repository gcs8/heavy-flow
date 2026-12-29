"""Collection health, and suggestions while typing."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from app.answer import SPECIAL_ZONES, together
from app.clickhouse import Params
from app.errors import Refused
from app.hosts import parse_address
from app.overview import Overview
from app.period import HOUR, QUIET_SECONDS, Period, iso, load_facts
from app.query import INTERNET, TABLES, Item, Span, parse_item, time_sql
from app.services import search_services

SUGGEST_DAYS = 7
SUGGEST_PROVIDERS = 5000  # the busiest ones; their names are looked up for every suggestion


class Api(Overview):
    async def status(self, span: Span) -> dict[str, Any]:
        """The last flow of each exporter, and the hours without data."""
        facts = await load_facts(self.db)
        period = Period(span, facts, "zone")
        rows, _ = await together(
            self.db.rows("SELECT exporter, toUnixTimestamp(max(last_flow)) AS last, toUnixTimestamp(min(first_flow)) AS first FROM heavyflow.exporter_hourly GROUP BY exporter"),
            period.load_coverage(self.db, self.hosts),
        )
        now, seen = int(facts.now.timestamp()), {parse_address(row["exporter"]): row for row in rows}
        silent = period.silent_hours
        hours = [h for i, state in enumerate(period.states) if state != "not_kept" and (h := int(period.start.timestamp()) + i * HOUR)]
        exporters = []
        for address in sorted(seen.keys() | self.hosts.exporters.keys(), key=str):
            row, configured, expected = seen.get(address), self.hosts.exporters.get(address), address in period.exporters
            if row and now - row["last"] <= 2 * QUIET_SECONDS:
                state = "recording"
            elif configured and not configured.exports:
                state = "export_off"
            else:
                state = "silent" if row else "never_seen"
            exporters.append(self.exporter(address) | {
                "state": state, "first_flow": iso(row["first"]) if row else None, "last_flow": iso(row["last"]) if row else None,
                "seconds_since_last_flow": max(0, now - row["last"]) if row else None,
                "counted": period.counted.get(address), "expected": expected,
                "silent_hours": len(silent.get(address, ())) if expected else None,
                "silent_ranges": ranges([h for h in hours if h + HOUR > row["first"] and h not in period.heard.get(address, ())]) if row else [],
            })
        gaps = [int(period.start.timestamp()) + i * HOUR for i, state in enumerate(period.states) if state == "no_data" and i >= period.hours_before_first_record]
        # Exporters that nobody expects do not matter here, whether they send or not.
        watched = {e["state"] for e in exporters if e["expected"]}
        newest = max((row["last"] for row in rows), default=None)
        return {
            # "silent" is all that flows can tell: the exporter is quiet, broken or rejected.
            "status": "no_data" if newest is None else "ok" if watched and watched == {"recording"} else "degraded",
            "now": iso(now), "period": {"from": iso(period.start), "to": iso(period.end), "hours": period.hours},
            "newest_flow": iso(newest) if newest else None, "seconds_since_newest_flow": max(0, now - newest) if newest else None,
            "recording_started": iso(period.first_record) if period.first_record else None,
            "exporters": exporters,
            "collector_gaps": {"hours": len(gaps), "ranges": ranges(gaps)},
            "kept": {name: {"for": facts.kept[name].text, "goes_back_to": iso(oldest) if (oldest := facts.kept[name].oldest(facts.now)) else None} for name in facts.kept},
            "host_file": {"hosts": len(self.hosts.hosts), "networks": len(self.hosts.networks), "exporters": len(self.hosts.exporters)},
        }

    async def suggest(self, text: str, box: str, limit: int) -> dict[str, Any]:
        """What the text may mean, best match first. Each `item` can be sent back as it is."""
        exclude, text = text.startswith("-"), text.removeprefix("-").strip().lower()
        services = [(rank, 1, -port, found | {"box": "service"}) for rank, port, found in search_services(text)] if text else []
        if text.isascii() and text.isdecimal() and 0 < int(text) < 65536:
            services.append((3, 0, 0, {"type": "client_port", "port": int(text), "label": f"Client port {int(text)}", "item": f"client:{int(text)}", "box": "service", "raw_only": True}))
        found, notes = services if box != "side" else [], []
        if box != "service":
            seen, notes = await self._seen(text)
            found += seen
        found.sort(key=lambda row: (row[0], row[1], -row[2], row[3]["label"]))
        unique = {row[3]["item"]: row[3] for row in reversed(found)}
        ordered = [unique.pop(row[3]["item"]) for row in found if row[3]["item"] in unique][:limit]
        return {
            "status": "ok", "exclude": exclude, "seen_in_last_days": SUGGEST_DAYS, "notes": [{"code": code, "text": note} for code, note in notes],
            "suggestions": [s | {"item": f"-{s['item']}"} if exclude else s for s in ordered],
        }

    def _exact(self, text: str) -> Item | None:
        """An address, a range or an AS number, whether it was seen or not."""
        if match := re.fullmatch(r"as ?([0-9]{1,10})", text):
            candidate = f"as:{match[1]}"
        elif re.fullmatch(r"([0-9]{1,3}\.){2}[0-9]{1,3}\.?", text):
            candidate = f"ip:{text.rstrip('.')}.0/24"
        else:
            candidate = f"ip:{text}"
        try:
            return parse_item(candidate, self.hosts)
        except Refused:
            return None

    def _describe(self, item: Item, names: dict[int, str]) -> dict[str, Any]:
        if item.kind == "as":
            return self.provider(int(item.value), names)
        if item.blocks[0].num_addresses > 1:
            return {"type": "range", "label": item.value, "item": item.text, "raw_only": item.needs_raw}
        host = self.hosts.by_address.get(item.blocks[0].network_address)
        return {"type": "address", "label": item.value, "name": host.name if host else None, "item": item.text, "raw_only": item.needs_raw}

    async def _seen(self, text: str) -> tuple[list[tuple[int, int, int, dict[str, Any]]], list[tuple[str, str]]]:
        """Networks, hosts and providers with traffic in the last days, everything in the host file,
        and exactly what was typed. Also the notes to give."""
        facts = await load_facts(self.db)
        params = Params()
        recent = time_sql(TABLES["zone"], facts.last_full_hour - timedelta(days=SUGGEST_DAYS), facts.last_full_hour, params)
        named = [a for h in self.hosts.hosts.values() if text in h.name.lower() or text in h.kind.lower() for a in h.addresses]
        wanted = params.add([str(a) if a.version == 6 else f"::ffff:{a}" for a in named], "Array(IPv6)")
        like = params.add(text, "String")
        hosts, providers, networks = await together(
            self.db.rows(f"""SELECT end.1 AS address, argMax(end.2, bytes) AS network, sum(bytes) AS total, replaceOne(IPv6NumToString(address), '::ffff:', '') AS shown
FROM (SELECT bytes, arrayJoin(arrayDistinct(arrayFilter(e -> e.2 != 'internet', [(src, toString(src_zone)), (dst, toString(dst_zone))]))) AS end
    FROM (SELECT src, dst, src_zone, dst_zone, sum(bytes) AS bytes FROM heavyflow.endpoint_hourly WHERE counted AND {recent} GROUP BY ALL))
GROUP BY address
HAVING position(shown, {like}) > 0 OR has({wanted}, address) ORDER BY total DESC LIMIT 200""", params),
            # Which of these match is decided below, where their names are known.
            self.db.rows(f"""SELECT end.1 AS number, sum(bytes) AS total
FROM (SELECT bytes, arrayJoin(arrayDistinct(arrayFilter(e -> e.2, [(src_as, src_zone = 'internet'), (dst_as, dst_zone = 'internet')]))) AS end
    FROM (SELECT src_as, dst_as, src_zone, dst_zone, sum(bytes) AS bytes FROM heavyflow.endpoint_hourly
        WHERE counted AND {recent} AND (src_zone = 'internet' OR dst_zone = 'internet') GROUP BY ALL))
GROUP BY number ORDER BY total DESC, number LIMIT {SUGGEST_PROVIDERS}""", params),
            self.db.rows(f"""SELECT toString(arrayJoin(arrayDistinct([src_zone, dst_zone]))) AS name, sum(bytes) AS total
FROM heavyflow.zone_hourly WHERE counted AND {recent} GROUP BY name""", params),
        )
        exact = self._exact(text)
        names, notes = await self.provider_names({row["number"] for row in providers} | ({int(exact.value)} if exact and exact.kind == "as" else set()))
        found = [(0, 0, 0, self._describe(exact, names) | {"box": "side"})] if exact else []
        for row in providers:
            # By its name or by its number, whichever fits better.
            ranks = [rank for shown in (names.get(row["number"]), f"as{row['number']}") if shown and (rank := match_rank(text, shown)) is not None]
            if ranks:
                found.append((min(ranks), 2, row["total"], self.provider(row["number"], names) | {"box": "side"}))
        traffic = {row["name"]: row["total"] for row in networks}
        for name in traffic.keys() | self.hosts.networks.keys():
            place = self.hosts.networks.get(name)
            if (rank := match_rank(text, name, *(str(c) for c in place.cidrs) if place else ())) is not None:
                found.append((rank, 0, traffic.get(name, 0), {
                    "type": "network", "label": "Internet" if name == INTERNET else name, "special": name in SPECIAL_ZONES,
                    "ranges": [str(c) for c in place.cidrs] if place else [], "item": f"network:{name}", "box": "side",
                }))
        volume: dict[str, int] = {}
        for row in hosts:
            thing = self.endpoint([row["address"], 0, False], row["network"], {})
            volume[thing["item"]] = volume.get(thing["item"], 0) + row["total"]
            if not thing["name"]:
                found.append((match_rank(text, thing["label"]) or 0, 1, row["total"], thing | {"box": "side"}))
        for host in self.hosts.hosts.values():
            if (rank := match_rank(text, host.name, host.kind, *map(str, host.addresses))) is not None:
                found.append((rank, 1, volume.get(f"host:{host.name}", 0), {
                    "type": "host", "name": host.name, "label": host.name, "kind": host.kind or None, "network": host.network or None,
                    "addresses": [str(a) for a in host.addresses], "item": f"host:{host.name}", "box": "side",
                }))
        return found, notes


def match_rank(text: str, *names: str) -> int | None:
    """0: the first name starts with the text. 1: it contains it. 2: another name does."""
    places = [name.lower().find(text) for name in names]
    if places[0] >= 0:
        return 0 if places[0] == 0 else 1
    return 2 if max(places) >= 0 else None


def ranges(hours: list[int]) -> list[dict[str, str]]:
    result: list[list[int]] = []
    for hour in hours:
        if result and result[-1][1] == hour:
            result[-1][1] = hour + HOUR
        else:
            result.append([hour, hour + HOUR])
    return [{"from": iso(a), "to": iso(b)} for a, b in result]
