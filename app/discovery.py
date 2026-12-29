"""Bounded snapshots from the outlet. Never send a request to an exporter."""

import http.client
import os
import re
import subprocess
import time
import urllib.request
from ipaddress import ip_network

from app.collector import ROOT, read
from app.hosts import parse_address

PRIVATE = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))
COUNTERS = re.compile(r'akvorado_outlet_(core_received_flows_total|core_flows_errors_total|'
                      r'flow_decoder_netflow_packets_total|flow_decoder_sflow_flows_total)\{([^}]+)\} (\S+)')
LIMIT = 2 << 20
DAY = 86400


def observe(data, generation, state, devices, now):
    same = state.get("generation") == generation
    prior = state.get("counters", {}) if same else {}
    elapsed = now - state.get("scraped", now)
    counts = {}
    truncated = len(data) > LIMIT
    for line in data[:LIMIT].decode(errors="replace").splitlines():
        match = COUNTERS.fullmatch(line)
        if not match:
            continue
        metric, labels, value = match.groups()
        tags = dict(re.findall(r'(\w+)="([^"\\]*)"', labels))
        try:
            address = str(parse_address(tags["exporter"]))  # inlet forces source, even for sFlow
            count = int(float(value))
        except (KeyError, ValueError, OverflowError):
            continue
        if address not in counts and len(counts) >= 512:
            truncated = True
            continue
        key = "records"
        if metric.startswith("flow_decoder_sflow"):
            key = "sFlow"
        elif metric.startswith("flow_decoder_netflow"):
            key = {"5": "v5", "9": "v9", "10": "IPFIX"}.get(tags.get("version"), "unknown")
        elif metric.startswith("core_flows_errors"):
            error = tags.get("error", "")
            key = error if error in ("metadata missing", "sampling rate missing") else "interface error"
        row = counts.setdefault(address, {})
        row[key] = row.get(key, 0) + count
    seen = {k: v for k, v in state.get("seen", {}).items() if v["observed"] > now - DAY}
    for address, row in counts.items():
        before = prior.get(address, {})
        reset = any(value < before.get(key, 0) for key, value in row.items())
        if reset:
            before = {}
        changes = {k: v - before.get(k, 0) for k, v in row.items() if v > before.get(k, 0)}
        if not changes:
            continue
        item = seen.setdefault(address, {"first_seen": None, "protocol": {}})
        dated = same and not reset and 0 < elapsed <= 60
        if dated:
            item["first_seen"] = item["first_seen"] or now
            item["last_seen"] = now
        else:
            item["last_seen"] = None
        item["observed"] = now
        item["rate"] = changes.get("records", 0) / elapsed if dated and "records" in row else None
        for protocol in ("sFlow", "IPFIX", "v5", "v9", "unknown"):
            if protocol in changes:
                item["protocol"][protocol] = now
        reasons = [k for k in ("metadata missing", "sampling rate missing", "interface error") if k in changes]
        item["reason"] = ", ".join(reasons) or (None if "records" in changes else "No decoded flow yet")
    recent = sorted(seen, key=lambda a: seen[a]["observed"], reverse=True)
    seen = {a: seen[a] for a in recent[:512]}
    state.update(generation=generation, counters=counts, scraped=now, seen=seen,
                 truncated=truncated or len(recent) > 512)
    known = {d.address: d.id for d in devices}
    state["devices"], state["unknown"] = [], []
    for addr, key in known.items():
        item = seen.get(addr, {})
        state["devices"].append({"id": key, "last_flow": None, "error": item.get("reason") if addr in counts else None,
                                 "flows_per_s": item.get("rate") if item.get("observed") == now else None})
    for addr, item in seen.items():
        if addr not in known:
            state["unknown"].append({"address": addr, "first_seen": item["first_seen"],
                                     "last_seen": item.get("last_seen"), "reason": item["reason"],
                                     "records_per_s": item["rate"] if item["observed"] == now else None,
                                     "protocols": sorted({"NetFlow" if k in ("v5", "v9") else k
                                                          for k, t in item["protocol"].items() if t > now - DAY})})


def sampling(state, devices, rates):
    for device, row in zip(devices, state["devices"]):
        address = device.address
        if not device.enabled or device.rate_mode != "reported":
            continue
        rate = rates.get(address, 0)
        if rate is not None and rate < 16384:
            continue
        formats = {k for k, t in state["seen"].get(address, {}).get("protocol", {}).items()
                   if t > state["scraped"] - DAY}
        if formats == {"v5"} and not state["truncated"] and rate and rate <= 65535:
            # NetFlow v5 packs two mode bits and a 14-bit interval into one field.
            row["rate_hint"] = {"from": rate, "to": (rate & 16383) or 1}
        elif formats not in ({"v9"}, {"IPFIX"}, {"sFlow"}):
            row["rate_warning"] = "High sampling rate. Cannot confirm a single NetFlow v5 rate. Check the device."


def private_ranges(rows, networks):
    covered = [ip_network(c) for n in networks for c in n.cidrs]
    ranges = {}
    for text in rows:
        addr = parse_address(text)
        if any(addr in p for p in PRIVATE) and not any(addr in p for p in covered):
            prefix = str(ip_network((addr, 24 if addr.version == 4 else 64), strict=False))
            ranges[prefix] = ranges.get(prefix, 0) + 1
    return [{"cidr": k, "addresses": v} for k, v in sorted(ranges.items(), key=lambda x: -x[1])[:100]]


def refresh(ch, config, state, ok):
    now = int(time.time())
    status = "ok" if ok else "down"
    if state.get("collector") != status or not state.get("since"):
        state.update(collector=status, since=now)
    state["listening"] = {
        "netflow": int(os.getenv("HF_NETFLOW_PORT", 2055)), "ipfix": int(os.getenv("HF_IPFIX_PORT", 4739)),
        "sflow": int(os.getenv("HF_SFLOW_PORT", 6343)),
    }
    try:
        with urllib.request.urlopen("http://outlet:8080/api/v0/metrics", timeout=2) as response:
            observe(response.read(LIMIT + 1), read(ROOT / "generation").decode(), state, config.devices, now)
    except (ValueError, OSError, http.client.HTTPException):
        state.update(unknown=None, devices=None)
    if not 0 <= now - state.get("sampled", 0) < 30 or "last" not in state:
        state.update(sampled=now, seen_networks=None, last={}, sample_limited=None, history_ok=False, high_rates=None)
        try:
            result = ch("""SELECT exporter, toUnixTimestamp(max(last_flow)) FROM heavyflow.exporter_hourly
                           WHERE hour >= now()-INTERVAL 7 DAY GROUP BY exporter LIMIT 512""")
            for row in result.splitlines():
                ip, last = row.split()
                state["last"][str(parse_address(ip))] = int(last)
            state["history_ok"] = True
            if config.devices:
                high = ch("""SELECT ExporterAddress, min(SamplingRate), max(SamplingRate) FROM default.flows
                             WHERE TimeReceived >= now()-INTERVAL 15 MINUTE
                             GROUP BY ExporterAddress HAVING max(SamplingRate) > 16383 LIMIT 512""")
                state["high_rates"] = {str(parse_address(ip)): int(top) if low == top else None
                                       for ip, low, top in map(str.split, high.splitlines())}
            rows = ch("""SELECT DISTINCT arrayJoin([SrcAddr,DstAddr]) AS ip FROM default.flows
                         WHERE TimeReceived >= now()-INTERVAL 1 HOUR LIMIT 4097
                         SETTINGS max_execution_time=5, max_memory_usage=100000000""").splitlines()
            state["seen_networks"] = private_ranges(rows[:4096], config.networks)
            state["sample_limited"] = len(rows) > 4096
        except (ValueError, OSError, subprocess.SubprocessError):
            print("Could not read recent flows")
    for device, row in zip(config.devices, state.get("devices") or []):
        row["last_flow"] = state["last"].get(device.address)
    if state.get("devices") and state.get("high_rates") is not None:
        sampling(state, config.devices, state["high_rates"])
