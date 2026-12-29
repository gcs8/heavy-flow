"""The optional host file: names for addresses, hosts with several addresses, and where networks sit.

Everything works without it. docs/api.md describes the format.
"""

from __future__ import annotations

import ipaddress
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MAX_BYTES = 10_000_000
MAX_ADDRESSES = 20_000
MAX_NAME = 100

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def parse_address(text: str) -> Address:
    address = ipaddress.ip_address(text)
    if address.version == 6:
        if address.scope_id:
            raise ValueError("an address must not have a zone index")
        return address.ipv4_mapped or address
    return address


def plain_name(text: Any) -> bool:
    return isinstance(text, str) and 0 < len(text) <= MAX_NAME and text == text.strip() and text.isprintable()


@dataclass(frozen=True)
class Host:
    name: str
    addresses: tuple[Address, ...]
    kind: str = ""
    network: str = ""
    behind: str = ""  # "switch", "gateway" or "" for not known


@dataclass(frozen=True)
class NetworkPlace:
    behind: str = ""
    routed_by: str = ""
    cidrs: tuple[Network, ...] = ()


@dataclass(frozen=True)
class Exporter:
    name: str
    exports: bool = True


@dataclass(frozen=True)
class HostFile:
    hosts: dict[str, Host] = field(default_factory=dict)
    networks: dict[str, NetworkPlace] = field(default_factory=dict)
    exporters: dict[Address, Exporter] = field(default_factory=dict)
    by_address: dict[Address, Host] = field(default_factory=dict)

    def network_of(self, address: Address) -> str:
        """The network whose range holds this address, if the file has one."""
        fits = [(cidr.prefixlen, name) for name, place in self.networks.items() for cidr in place.cidrs if address in cidr]
        return max(fits)[1] if fits else ""

    def behind(self, network: str) -> str:
        return self.networks[network].behind if network in self.networks else ""

    def host_behind(self, host: Host) -> str:
        """A host with one leg on the switches can be seen there, whatever its other addresses are."""
        places = {self.behind(self.network_of(address) or host.network) for address in host.addresses}
        return host.behind or (places.pop() if len(places) == 1 else "switch" if "switch" in places else "")

    def aliases(self) -> tuple[list[Address], list[Address]]:
        """Second and later addresses of a host, and the first one each stands for."""
        pairs = [(address, host.addresses[0]) for host in self.hosts.values() for address in host.addresses[1:]]
        return [a for a, _ in pairs], [b for _, b in pairs]


def _fields(value: Any, allowed: set[str], where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{where} must be an object")
    if unknown := sorted(set(value) - allowed):
        raise ValueError(f"{where} has unknown fields: {', '.join(unknown)[:200]}")
    return value


def _choice(value: Any, where: str) -> str:
    if value not in ("", "switch", "gateway"):
        raise ValueError(f"{where} must be \"switch\" or \"gateway\"")
    return value


def parse_host_file(data: Any) -> HostFile:
    top = _fields(data, {"hosts", "networks", "exporters"}, "the host file")
    networks = {}
    for name, value in _fields(top.get("networks", {}), set(top.get("networks", {})), "networks").items():
        where = f"network {name[:MAX_NAME]!r}"
        if not plain_name(name):
            raise ValueError(f"{where} is not a usable name")
        value = _fields(value, {"behind", "routed_by", "cidrs"}, where)
        networks[name] = NetworkPlace(
            _choice(value.get("behind", ""), f"{where}: behind"),
            _choice(value.get("routed_by", ""), f"{where}: routed_by"),
            tuple(ipaddress.ip_network(c) for c in value.get("cidrs", [])),
        )
    hosts, by_address = {}, {}
    for value in top.get("hosts", []):
        value = _fields(value, {"name", "addresses", "kind", "network", "behind"}, "a host")
        name = value.get("name")
        if not plain_name(name) or name in hosts:
            raise ValueError(f"host name {str(name)[:MAX_NAME]!r} is empty, unusable or used twice")
        try:
            parse_address(name)
        except ValueError:
            pass
        else:
            raise ValueError(f"host name {name!r} is an address")
        addresses = tuple(parse_address(a) for a in value.get("addresses", []))
        if not addresses:
            raise ValueError(f"host {name!r} has no addresses")
        for text in (value.get("kind", ""), value.get("network", "")):
            if text and not plain_name(text):
                raise ValueError(f"host {name!r} has an unusable kind or network")
        host = Host(name, addresses, value.get("kind", ""), value.get("network", ""), _choice(value.get("behind", ""), f"host {name!r}: behind"))
        if host.behind == "switch" and host.network in networks and networks[host.network].behind == "gateway":
            raise ValueError(f"host {name!r} is behind the switches, so network {host.network!r} is not entirely behind the gateway")
        hosts[name] = host
        for address in addresses:
            if address in by_address:
                raise ValueError(f"address {address} is listed twice")
            by_address[address] = host
    if len(by_address) > MAX_ADDRESSES:
        raise ValueError(f"the host file has more than {MAX_ADDRESSES} addresses")
    exporters = {}
    for address, value in _fields(top.get("exporters", {}), set(top.get("exporters", {})), "exporters").items():
        value = _fields(value, {"name", "exports"}, f"exporter {address[:50]}")
        name, exports = value.get("name", address), value.get("exports", True)
        if not plain_name(name) or not isinstance(exports, bool):
            raise ValueError(f"exporter {address[:50]} has an unusable name or exports value")
        exporters[parse_address(address)] = Exporter(name, exports)
    return HostFile(hosts, networks, exporters, by_address)


def load_host_file(path: str) -> HostFile:
    if not path:
        return HostFile()
    file = Path(path)
    if file.stat().st_size > MAX_BYTES:
        raise ValueError(f"the host file is larger than {MAX_BYTES} bytes")
    try:
        return parse_host_file(json.loads(file.read_text(encoding="utf-8")))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError(f"cannot use the host file {path}: {exc}") from exc
