"""Compile only managed ownership decisions. External rollup SQL is never edited."""

import json
import re
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from ipaddress import ip_address, ip_network
from pathlib import Path

HOUR = 3600


def epoch(text):
    return int(datetime.fromisoformat(text).timestamp())


def literal(text):
    # ClickHouse persists materialized expressions; pass opaque strings as hex.
    return "unhex('" + text.encode().hex() + "')"


def broadcasts(ranges, keys):
    # A more specific prefix covering a parent's last address necessarily
    # ends there too. /31 and /32 win ties but have no broadcast themselves.
    ends = {}
    for text, key in ranges.items():
        block = ip_network(text)
        if block.version == 4:
            address = str(block.broadcast_address)
            ends[address] = max((block.prefixlen, key), ends.get(address, (-1, "")))
    return [ip for ip, (bits, key) in ends.items() if bits < 31 and key in keys]


def policy(config):
    devices = {d.id: d for d in config.devices}
    networks = {n.id: n.key for n in config.networks}
    ranges = {p: n.key for n in config.networks for p in n.cidrs}
    rules = []
    for path, owner, _ in config.counting.entries():
        device = devices[owner.device]
        keys = [networks[key] for key in getattr(owner, "networks", [])]
        rules.append(dict(kind=path.split(".")[1], address=device.address, device=device.id,
                          start=epoch(owner.start), networks=keys, broadcast=broadcasts(ranges, keys) if keys else []))
    return rules


def decision(rules, hour, changes=None):
    main, inside, internet = [], [], None
    for rule in rules:
        if rule["start"] > hour:
            continue
        addresses = [rule["address"], *rule.get("aliases", [])]
        match = "(" + " OR ".join(f"ExporterAddress = toIPv6('{ip_address(a)}')" for a in addresses) + ")"
        if rule["kind"] == "main":
            main.append(match)
        elif rule["kind"] == "internet":
            internet = match
        else:
            keys, excluded = rule["networks"], rule["broadcast"]
            if changes and "ranges" in changes:
                # Keep the exporter that owned this hour, not its successor.
                keys = changes["inside"].get(rule.get("device"), changes["virtual"])
                if not keys:
                    continue
                excluded = broadcasts(changes["ranges"], keys)
            zones = ','.join(map(literal, keys))
            tests = [match, "FlowDirection = 'egress'", f"src_zone IN ({zones})", f"dst_zone IN ({zones})",
                     "DstAddr < toIPv6('ff00::')", "DstAddr NOT BETWEEN toIPv6('::ffff:224.0.0.0') AND toIPv6('::ffff:239.255.255.255')"]
            tests += [f"DstAddr != toIPv6('{ip_address(ip)}')" for ip in excluded]
            inside.append("(" + " AND ".join(tests) + ")")
    normal = " OR ".join(main) or "0"
    if internet:
        normal = f"if(is_internet AND NOT hasAny(zones, ['link-local','multicast','non-ip']), {internet}, {normal})"
    return " OR ".join([normal, *inside])


def classes(rules, devices):
    result = {}
    for rule in rules:
        device = rule.get("device", devices.get(rule["address"], rule["address"]))
        # Only this host sees its internal egress. Its networks move together,
        # independently of other hosts on the same networks.
        key = (rule["kind"], device if rule["kind"] == "inside" else "")
        result.setdefault(key, []).append(dict(rule, device=device))
    return result


def owners_at(handovers, hour, reload):
    for cutoff, before, after in handovers.values():
        for owner in before if hour < cutoff else after:
            rule = owner.copy()
            if owner["networks"]:
                # The host can keep counting a network beyond the outlet reload.
                # Exclude its broadcasts until the scheduled handover too.
                ranges = set(owner["broadcast"])
                if hour <= reload:
                    ranges.update((before or after)[0]["broadcast"])
                if hour >= reload:
                    ranges.update((after or before)[0]["broadcast"])
                rule["broadcast"] = sorted(ranges)
            yield rule


def timeline(old, config, saved, activated=None):
    # Owners change by class at the saved handover hour. Addresses and
    # broadcasts change together when the outlet reloads, possibly later.
    start = saved // HOUR * HOUR
    reload = max(start, (activated or saved) // HOUR * HOUR)
    history = [item for item in old if item[0] <= start]
    oldest = start - (config.keep.raw_days + 1) * 86400
    while len(history) > 1 and history[1][0] <= oldest:
        history.pop(0)
    active = [r for r in history[-1][1] if r["start"] <= start] if history else []
    if history and history[-1][0] == start:
        history.pop()

    devices = {d.address: d.id for d in config.devices}
    prior, wanted = classes(active, devices), classes(policy(config), devices)
    handovers = {}
    for key in sorted(prior.keys() | wanted.keys()):
        before, after = prior.get(key, []), wanted.get(key, [])
        first = key[0] == "main" and after and all(r["start"] == start for r in before + after)
        default = start if first or not before else start + HOUR
        cutoff = max((r["start"] for r in after if r["start"] > start), default=default)
        handovers[key] = cutoff, before, after

    addresses = {d.id: d.address for d in config.devices}
    previous = {r["device"]: r for group in prior.values() for r in group}
    boundaries = {start, start + HOUR, reload, reload + HOUR, *(v[0] for v in handovers.values())}
    for hour in sorted(boundaries):
        snapshot = list(owners_at(handovers, hour, reload))
        for rule in snapshot:
            device = rule["device"]
            earlier = previous.get(device, rule)
            address = earlier["address"] if hour < reload else addresses.get(device, rule["address"])
            aliases = set(earlier.get("aliases", [])) if hour == start else set()
            if hour == reload:
                aliases.add(earlier["address"])
            rule["address"] = address
            rule.pop("aliases", None)
            if aliases - {address}:
                rule["aliases"] = sorted(aliases - {address})
        if snapshot != (history[-1][1] if history else []):
            history.append([hour, snapshot])
    return history


def expression(history, corrections=()):
    parts = []
    end = 1 << 32
    for start, rules in reversed(history):
        times = {start, *(r["start"] for r in rules if start < r["start"] < end)}
        if any(r["kind"] == "inside" for r in rules):
            times.update(t for a, b, _ in corrections for t in (a, b) if start < t < end)
        for hour in sorted(times, reverse=True):
            changes = next((v for a, b, v in corrections if a <= hour < b), None)
            parts.extend([f"toUnixTimestamp(TimeReceived) >= {int(hour)}", decision(rules, hour, changes)])
        end = start
    return "multiIf(" + ", ".join([*parts, "0"]) + ")" if parts else "0"


def adjustments(config):
    # Freeze the policy with the hour, including an empty map (all ranges removed).
    return {"rates": {d.address: d.rate for d in config.devices if d.enabled and d.rate_mode == "override"},
            "ranges": {prefix: n.key for n in config.networks for prefix in n.cidrs},
            "inside": {r["device"]: r["networks"] for r in policy(config) if r["kind"] == "inside"},
            "virtual": [n.key for n in config.networks if n.kind != "normal"]}


def zone(address, ranges):
    # ClickHouse stores IPv4 as mapped IPv6. Akvorado chooses a family
    # before doing longest-prefix matching, even for a default route.
    families = {4: {}, 6: {}}
    for text, key in ranges.items():
        if not re.fullmatch(r"hf:[0-9a-f]{32}", key):
            raise ValueError("Invalid managed network key")
        prefix = ip_network(text)
        group = families[prefix.version].setdefault(prefix.prefixlen, {})
        group[str(prefix.network_address)] = key

    def lookup(family):
        result = "''"
        for length, group in sorted(families[family].items()):
            if not length:
                result = literal(next(iter(group.values())))
                continue
            bits = length + (96 if family == 4 else 0)
            bases = f"CAST({list(group)}, 'Array(IPv6)')"
            result = f"transform(IPv6CIDRToRange({address}, {bits}).1, {bases}, {list(group.values())}, {result})"
        return result

    if not families[6] and 0 not in families[4]:
        return lookup(4)
    mapped = f"{address} BETWEEN toIPv6('::ffff:0.0.0.0') AND toIPv6('::ffff:255.255.255.255')"
    return f"if({mapped}, {lookup(4)}, {lookup(6)})"


def replacements(corrections):
    # Compile the *same* projection for replay and the raw view. Older
    # checkpoints contain just rates, so their recorded networks stay intact.
    columns = {}
    for start, stop, values in reversed(corrections):
        when = f"toUnixTimestamp(TimeReceived) >= {int(start)} AND toUnixTimestamp(TimeReceived) < {int(stop)}"
        for addr, rate in values.get("rates", values).items():
            columns.setdefault("SamplingRate", []).extend([
                f"{when} AND ExporterAddress = toIPv6('{ip_address(addr)}')", f"toUInt64({int(rate)})"])
        if "ranges" in values:
            for side in ("Src", "Dst"):
                # Name is the legacy fallback. Never resurrect a removed range.
                columns.setdefault(side + "NetName", []).extend([when, "''"])
                columns.setdefault(side + "NetRole", []).extend([when, zone(side + "Addr", values["ranges"])])
    result = ["CAST(ExporterAddress, 'IPv6') AS ExporterAddress"]
    for name, parts in columns.items():
        result.append(f"multiIf({', '.join(parts)}, {name}) AS {name}")
    return ', '.join(result)


def adjustment(corrections):
    return f"""CREATE OR REPLACE VIEW heavyflow.adjusted AS SELECT * REPLACE
              ({replacements(corrections)}) FROM default.flows;
              GRANT SELECT ON heavyflow.adjusted TO heavyflow_reader;"""


def classified(ch, corrections):
    ch(adjustment(corrections))
    query = ch(Path("sql/classified.sql").read_text())
    ch(query.replace("default.flows", "heavyflow.adjusted"))


def install(ch, history, corrections):
    # Keep the original label as raw evidence. Managed prefixes carry a stable
    # role key. The old site has no such keys and does not run this installer.
    zones = ch("""SELECT default_expression FROM system.columns WHERE database='heavyflow'
                  AND table='flows_in' AND name='zones' FORMAT TSVRaw""")
    if "hf:" not in zones:
        for side in ("Src", "Dst"):
            zones = zones.replace(f"toString({side}NetName)",
                                  f"if(startsWith({side}NetRole, 'hf:'), toString({side}NetRole), toString({side}NetName))")
    if not zones.startswith("if("):
        # A pair of managed keys needs none of the address-family fallbacks.
        # Keep the original expression for anonymous or external endpoints.
        ch("""ALTER TABLE heavyflow.flows_in MODIFY COLUMN zones Array(String) MATERIALIZED
              if(startsWith(SrcNetRole, 'hf:') AND startsWith(DstNetRole, 'hf:'),
                 [toString(SrcNetRole), toString(DstNetRole)], """ + zones + ")")
    # Both live ingest and replay insert into this Null table.
    ch("ALTER TABLE heavyflow.flows_in MODIFY COLUMN counted UInt8 MATERIALIZED " + expression(history, corrections))
    classified(ch, corrections)


def by_hour(previous, oldest):
    return {t: values for start, stop, values in previous
            for t in range(max(start, oldest // HOUR * HOUR), stop, HOUR)}


def corrected(previous, oldest, updates=None):
    # Replace, never stack. Coalesce consecutive equal decisions so a month
    # at one policy needs only one branch in the raw view.
    hours = by_hour(previous, oldest)
    hours.update(updates or {})
    result = []
    for t, values in sorted(hours.items()):
        if not values:
            continue
        if result and result[-1][1:] == [t, values]:
            result[-1][1] += HOUR
        else:
            result.append([t, t + HOUR, values])
    return result


TABLES = ("endpoint_hourly", "zone_hourly", "exporter_hourly", "flows_counted")
RAW = "TimeReceived >= {from:DateTime('UTC')} AND TimeReceived < {to:DateTime('UTC')}"
ROLLUP = "hour = {from:DateTime('UTC')}"
COLUMNS = """TimeReceived, SamplingRate, ExporterAddress, ExporterRole, EType, Proto,
    SrcAddr, DstAddr, SrcPort, DstPort, SrcAS, DstAS, SrcNetName, DstNetName,
    SrcNetRole, DstNetRole, Bytes, Packets, FlowDirection"""


def raw_count(ch, params):
    return int(ch(f"SELECT count() FROM default.flows WHERE {RAW}", **params))


DROP_REPLAY = "DROP TABLE IF EXISTS heavyflow.replay SYNC"


class MissingReplay(ValueError):
    pass


def stage(ch, params, count):
    complete = False
    try:
        complete = copy_hour(ch, params, count)
        return complete
    finally:
        if not complete:
            ch(DROP_REPLAY)


def copy_hour(ch, params, count):
    # No TTL. Keep the complete input until the hour and its checkpoint are
    # durable, even if the machine is off longer than raw retention.
    ch(DROP_REPLAY)
    ch(f"""CREATE TABLE heavyflow.replay ENGINE=MergeTree ORDER BY tuple() AS
           SELECT {COLUMNS} FROM default.flows WHERE {RAW}
           SETTINGS allow_suspicious_low_cardinality_types=1""", **params)
    # Refuse holes even if the oldest and newest packets are still present.
    missing = ch(f"""SELECT 1 FROM (
        SELECT exporter, sum(records) AS n FROM heavyflow.exporter_hourly WHERE {ROLLUP} GROUP BY exporter
        UNION ALL SELECT exporter, sum(records) FROM heavyflow.endpoint_hourly WHERE {ROLLUP} GROUP BY exporter
        UNION ALL SELECT exporter, sum(records) FROM heavyflow.zone_hourly WHERE {ROLLUP} GROUP BY exporter
        UNION ALL SELECT exporter, count() FROM heavyflow.flows_counted WHERE {RAW} GROUP BY exporter
    ) AS history LEFT JOIN (SELECT CAST(ExporterAddress,'IPv6') AS exporter, count() AS held
                 FROM heavyflow.replay GROUP BY exporter) AS raw USING exporter WHERE held < n LIMIT 1""", **params)
    if missing:
        return False
    if raw_count(ch, params) != count or int(ch("SELECT count() FROM heavyflow.replay")) != count:
        raise ValueError("Raw history changed")
    return True


@contextmanager
def writing(store, state, hour, job=None, percent=None):
    # The staging copy and checkpoint do not make traffic unreadable. Close
    # only this hour until its new totals are checked. A failure leaves it
    # closed for the retry.
    with store.transaction() as db:
        state["writing_hour"] = hour
        db.execute("UPDATE worker SET snapshot=?", (json.dumps(state),))
    yield
    # Publish the checked hour, its corrections and its progress together.
    del state["writing_hour"]
    checkpoint(store, job, state, stamp(hour + HOUR), percent)


def replay(ch, store, state, hour, params, corrections, expired, job, percent):
    count = state["replay"]
    live = raw_count(ch, params)
    intact = int(ch("EXISTS TABLE heavyflow.replay")) and int(ch(
        f"SELECT count() FROM heavyflow.replay WHERE {RAW}", **params)) == count
    if not intact:
        # The checkpoint precedes DELETE. Even an empty destination now
        # needs the original number of records, not just whatever is left.
        if live < count or not stage(ch, params, live):
            raise MissingReplay
        count = live
    source = f"(SELECT {COLUMNS} FROM heavyflow.replay WHERE {RAW})"
    if live > count:
        source = f"(SELECT {COLUMNS} FROM default.flows WHERE {RAW})"
        count = live
    deletes = "\n".join(f"ALTER TABLE heavyflow.{table} DELETE WHERE {RAW if table == 'flows_counted' else ROLLUP} "
                        "SETTINGS mutations_sync=2;" for table in TABLES)
    history = state.get("history", [])
    with writing(store, state, hour, job, percent):
        if expression(history, corrections) != expression(history, state.get("corrections", [])):
            install(ch, history, corrections)
            update = ""
        else:
            update = adjustment(corrections)
        ch(f"""{deletes}
           {update}
           INSERT INTO heavyflow.flows_in ({COLUMNS})
           SELECT * REPLACE ({replacements(corrections)}) FROM {source}
           SETTINGS deduplicate_insert='disable', deduplicate_insert_select='disable', insert_deduplicate=0""", **params)
        if expired or live < count:
            # A durable copy can outlive raw during an outage. Do not compare it
            # with a now-partial source or delete it on a short write.
            for table in TABLES[:3]:
                if int(ch(f"SELECT sum(records) FROM heavyflow.{table} WHERE {ROLLUP}", **params)) != count:
                    raise ValueError("Incomplete hourly history")
        elif raw_count(ch, params) != count or ch(Path("sql/check.sql").read_text(), **params):
            raise ValueError("Replayed totals differ from raw history")
        state["corrections"] = corrections
        del state["replay"]
        state.pop("replay_policy", None)


def safe_start(days):
    return int(time.time()) - days * 86400 + 2 * HOUR


def safe_end(now):
    return (now - 900) // HOUR * HOUR


def stamp(hour):
    return datetime.fromtimestamp(hour, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def recorded(ch, first, end):
    # Include orphaned totals: the completeness check must still refuse an
    # hour that lost all its raw rows. One range query skips every empty gap.
    queries = [f"SELECT DISTINCT toStartOfHour(TimeReceived,'UTC') AS h FROM {table} WHERE {RAW}"
               for table in ("default.flows", "heavyflow.flows_counted")]
    queries += [f"SELECT DISTINCT hour AS h FROM heavyflow.{table} WHERE "
                "hour >= {from:DateTime('UTC')} AND hour < {to:DateTime('UTC')}" for table in TABLES[:3]]
    union = " UNION ALL ".join(queries)
    rows = ch(f"SELECT DISTINCT toUnixTimestamp(h) AS t FROM ({union}) ORDER BY t",
              **{"from": stamp(first), "to": stamp(end)})
    return [int(row) for row in rows.splitlines()]


WAITING = object()


def wait(db, number, hour, percent=0):
    db.execute("""UPDATE jobs SET state='waiting',step=?,retry_at=?,percent=?,tries=0,error=NULL WHERE id=?""",
               (stamp(hour), hour + HOUR + 900, percent, number))
    return WAITING


def rebuild(ch, store, job, state, config):
    args = json.loads(job["args"])
    first, end = epoch(args["from"]), epoch(args["to"])
    resume = epoch(job["step"] + "+00:00") if job["step"] else first
    changes, days, *progress = state.get("replay_policy", (adjustments(config), config.keep.raw_days))
    now = int(time.time())
    if not job["step"]:
        if first >= end or end > (now // HOUR + 1) * HOUR:
            return "Choose hours up to and including the running hour."
        # A backup may have crossed the hour since the page asked. Start at
        # the first hour that raw retention still holds for certain.
        resume = max(resume, (now // HOUR + 3) * HOUR - days * 86400)
        if resume >= end:
            return "Start at least two hours inside raw retention."

    def finish(hour, percent):
        oldest = int(time.time()) - days * 86400
        corrections = corrected(state.get("corrections", []), oldest - 86400, {hour: changes})
        params = {"from": stamp(hour), "to": stamp(hour + HOUR)}
        replay(ch, store, state, hour, params, corrections, hour < oldest, job, percent)
        ch(DROP_REPLAY)

    done = job["percent"] or 0
    if "replay" in state:  # Even a clock step cannot turn away an interrupted hour.
        done = progress[0] if progress else done  # Older checkpoints only saved the policy.
        finish(resume, done)
        resume += HOUR
    stop = max(resume, min(end, safe_end(now)))
    hours = recorded(ch, resume, stop) if resume < stop else []
    total = len(hours) + (end - stop) // HOUR
    percent = done
    for i, hour in enumerate(hours, 1):
        if hour < safe_start(days):
            return "Start at least two hours inside raw retention."
        params = {"from": stamp(hour), "to": stamp(hour + HOUR)}
        count = raw_count(ch, params)
        if not stage(ch, params, count):
            return "Raw flows are missing. The original hour was not changed."
        previous = percent
        percent = done + i * (100 - done) // total
        state.update(replay=count, replay_policy=[changes, days, percent])
        checkpoint(store, job, state, params["from"], previous)
        finish(hour, percent)
    if stop < end:
        with store.transaction() as db:
            return wait(db, job["id"], stop, percent)


def checkpoint(store, job, state, step, percent):
    with store.transaction() as db:
        if job is not None:
            db.execute("UPDATE jobs SET step=?,percent=?,error=NULL,tries=0 WHERE id=?", (step, percent, job["id"]))
        db.execute("UPDATE worker SET updated=unixepoch(),snapshot=?", (json.dumps(state),))
