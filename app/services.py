"""The one list of service names. Every answer and the type-ahead read it.

A name belongs to a port. Where TCP and UDP mean different things, the key is (port, protocol).
"""

from __future__ import annotations

from typing import Any

SERVICE_NAMES: dict[int | tuple[int, int], str] = {
    22: "SSH", 25: "SMTP", 53: "DNS", 67: "DHCP", 80: "HTTP", 88: "Kerberos", 111: "RPC portmapper", 123: "NTP",
    135: "Windows RPC", 137: "NetBIOS name", 138: "NetBIOS datagram", 139: "NetBIOS session", 143: "IMAP",
    161: "SNMP", 162: "SNMP trap", 389: "LDAP", 443: "HTTPS", (443, 17): "QUIC", 445: "SMB", 465: "SMTPS", 500: "IKE",
    514: "Syslog", 546: "DHCPv6 client", 547: "DHCPv6", 554: "RTSP video", 587: "SMTP submission", 623: "IPMI", 636: "LDAPS",
    853: "DNS over TLS", 873: "rsync", 902: "VMware NBD", 993: "IMAPS", 995: "POP3S", 1194: "OpenVPN", 1433: "SQL Server",
    1812: "RADIUS", 1813: "RADIUS accounting", 1883: "MQTT", 1900: "SSDP", 1935: "RTMP", 2049: "NFS", 2377: "Swarm management",
    2379: "etcd", 2380: "etcd peer", 3128: "HTTP proxy", 3260: "iSCSI", 3300: "Ceph monitor", 3306: "MySQL", 3389: "RDP",
    3478: "STUN", 4420: "NVMe-oF", 4500: "IPsec NAT-T", 4739: "IPFIX", 4789: "VXLAN", 5060: "SIP", 5201: "iperf3", 5222: "XMPP",
    5228: "Google push", 5353: "mDNS", 5355: "LLMNR", 5432: "PostgreSQL", 5671: "AMQPS", 5672: "AMQP", 5683: "CoAP", 5900: "VNC",
    5985: "WinRM", 5986: "WinRM HTTPS", 6081: "Geneve", 6343: "sFlow", 6379: "Redis", 6443: "Kubernetes API", 6514: "Syslog TLS",
    6789: "Ceph monitor v1", 7946: "Swarm gossip", 8000: "vMotion", 8006: "Proxmox VE", 8007: "Proxmox Backup", 8080: "HTTP alternate",
    8123: "Home Assistant", 8443: "HTTPS alternate", 8472: "VXLAN overlay", 8883: "MQTT TLS", 9000: "S3 storage", 9090: "Prometheus",
    9092: "Kafka", 9093: "Alertmanager", 9100: "Metrics scrape", 9200: "Elasticsearch", 9997: "Splunk forwarding",
    10001: "UniFi discovery", 10050: "Zabbix agent", 10051: "Zabbix server", 10250: "Kubelet", 11211: "memcached",
    20048: "NFS mountd", 25565: "Minecraft", 27017: "MongoDB", 32400: "Plex", 51820: "WireGuard",
    (41641, 17): "Tailscale",
}

PROTOCOLS = {1: "ICMP", 2: "IGMP", 6: "TCP", 17: "UDP", 41: "IPv6 tunnel", 47: "GRE", 50: "ESP", 58: "ICMPv6", 89: "OSPF", 112: "VRRP", 132: "SCTP"}
PROTOCOL_FILTERS = {"tcp": (6,), "udp": (17,), "sctp": (132,), "icmp": (1, 58)}
WITH_PORTS = (6, 17, 132)


def protocol_name(number: int) -> str:
    return PROTOCOLS.get(number, f"protocol {number}")


def service_name(port: int, protocol: int) -> str | None:
    return SERVICE_NAMES.get((port, protocol)) or SERVICE_NAMES.get(port)


def service(port: int, protocol: int) -> dict[str, Any]:
    """How a service is written in every answer. `label` is ready to show, for example "SMB (445)"."""
    name = service_name(port, protocol) if port else None
    if port:
        label = f"{name} ({port})" if name else str(port)
    elif protocol in WITH_PORTS:
        label = "No clear service port"
    else:
        label = f"{protocol_name(protocol)}, no ports"
    slug = next((slug for slug, numbers in PROTOCOL_FILTERS.items() if numbers == (protocol,)), str(protocol))
    return {
        "type": "service", "name": name, "port": port or None, "protocol": protocol_name(protocol),
        "protocol_number": protocol, "label": label, "item": f"{port}/{slug}",
    }


def search_services(text: str) -> list[tuple[int, int, dict[str, Any]]]:
    """(rank, port, suggestion) for every service whose name or port matches. 0 is the best rank."""
    text = text.lower()
    found = {}
    for key, name in SERVICE_NAMES.items():
        port, protocol = key if isinstance(key, tuple) else (key, None)
        where = name.lower().find(text)
        rank = 0 if str(port) == text or where == 0 else 1 if str(port).startswith(text) or where > 0 else None
        if rank is not None:
            item = str(port) if protocol is None else f"{port}/{protocol_name(protocol).lower()}"
            found[item] = (rank, port, {
                "type": "service", "name": name, "port": port, "protocol": protocol and protocol_name(protocol),
                "label": f"{name} ({port})", "item": item,
            })
    if text.isdecimal() and 0 < int(text) < 65536 and text.isascii() and str(int(text)) not in found:
        port = int(text)
        found[str(port)] = (0, port, {"type": "service", "name": None, "port": port, "protocol": None, "label": str(port), "item": str(port)})
    return sorted(found.values(), key=lambda row: row[:2])
