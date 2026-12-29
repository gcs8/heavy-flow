"""Standalone outlet settings and the unprivileged process in its PID namespace."""

import hashlib
import json
import os
import signal
import time
from ipaddress import ip_address, ip_network
from pathlib import Path

ROOT = Path("/outlet")
ACTIVE = ROOT / "outlet.yaml"


def render(config, password):
    exporters, fallback, override = {}, {}, {}
    for device in config.devices:
        if not device.enabled:
            continue
        ip = ip_address(device.address)
        key = f"{ip}/{ip.max_prefixlen}"
        exporters[key] = {"name": device.name, "role": device.role,
                          "default": {"name": "unknown", "description": "unknown", "speed": 1000}}
        if device.rate_mode != "reported":
            (fallback if device.rate_mode == "fallback" else override)[key] = device.rate
    # Akvorado looks up IPv4 as mapped IPv6. Subtract that space from
    # covering IPv6 ranges, letting more specific originals win any ties.
    mapped = ip_network("::ffff:0:0/96")
    networks = {}
    prefixes = [(ip_network(text), n) for n in config.networks for text in n.cidrs]
    for prefix, n in sorted(prefixes, key=lambda pair: pair[0].prefixlen):
        exclude = prefix.version == 6 and mapped.subnet_of(prefix)
        for block in prefix.address_exclude(mapped) if exclude else [prefix]:
            networks[str(block)] = {"name": n.name, "role": n.key, "site": n.site}
    # JSON is a subset of YAML. Strings here are data, never classifier expressions.
    return json.dumps({
        "kafkainput": {"brokers": ["kafka:9092"], "topic": "flows"},
        "schema": {"enabled": ["SrcVlan", "DstVlan"]},
        "clickhousedb": {"servers": ["clickhouse:9000"], "username": "outlet", "password": password},
        "flow": {"state-persist-file": "/run/akvorado/flow.state"},
        "geoip": {"asn-database": ["/asn/asn.mmdb"] if config.names.providers else [], "optional": True},
        "metadata": {"providers": [{"type": "static", "exporters": exporters}]},
        "core": {"default-sampling-rate": fallback, "override-sampling-rate": override},
        "networks": {"networks": networks},
    }, sort_keys=True).encode()


def replace(path, data):
    new = path.with_suffix(".tmp-" + path.name)
    with new.open("wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    new.replace(path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return b""


def digest(data):
    return hashlib.sha256(data).hexdigest().encode()


def outlet():
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            args = (proc / "cmdline").read_bytes().split(b"\0")
            if args[1:3] == [b"outlet", bytes(ACTIVE)] and os.readlink(proc / "exe") == "/usr/local/bin/akvorado":
                return proc
        except OSError:
            continue


def boot():
    return Path("/proc/sys/kernel/random/boot_id").read_bytes().strip()


def signal_loop():
    # The helper owns the PID namespace across outlet restarts. Compare Linux
    # process start ticks, never wall-clock timestamps or the last poll's PID.
    prefix = boot() + b":"
    generation = None
    while True:
        time.sleep(0.25)
        proc = outlet()
        if not proc:
            continue
        try:
            started = (proc / "stat").read_bytes().split()[21]
            identity = prefix + proc.name.encode() + b":" + started
            if identity != generation:
                replace(ROOT / "generation", identity)
                generation = identity
            stop = read(ROOT / "stop")
            if stop.startswith(prefix) and int(started) <= int(stop[len(prefix):]):
                if read(ROOT / "signalled") != identity:
                    replace(ROOT / "signalled", identity)
                    os.kill(int(proc.name), signal.SIGTERM)
        except (FileNotFoundError, ProcessLookupError):
            continue


if __name__ == "__main__":
    os.umask(0o077)
    signal_loop()
