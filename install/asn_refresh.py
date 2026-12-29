"""Fetch DB-IP Lite ASN (https://db-ip.com, CC BY 4.0) and replace the file only with a good copy.

Any error ends the job as failed and leaves the previous file in place. The checks are for
broken or wrong files. DB-IP itself is trusted not to build one that attacks the reader.
"""
import fcntl
import ipaddress
import os
import sys
import time
import urllib.request
import zlib

URL = "https://download.db-ip.com/free/dbip-asn-lite-{}.mmdb.gz"
# December 2026: 5.3 MB, unpacked 9.7 MB, 719,414 prefixes. These leave room to grow.
MAX_DOWNLOAD = 16 << 20
MAX_FILE = 32 << 20
# The outlet's memory follows this number. Raise its limit before raising this.
PREFIXES = range(500_000, 1_000_000)
# Addresses that have kept their AS for years.
KNOWN = {"8.8.8.8": 15169, "1.1.1.1": 13335, "9.9.9.9": 19281,
         "2001:4860:4860::8888": 15169, "2606:4700:4700::1111": 13335}
MARKER = b"\xab\xcd\xefMaxMind.com"


def number(data, at, size):
    if at + size > len(data):
        raise ValueError("a value runs past the end")
    return int.from_bytes(data[at:at + size], "big")


def decode(data, at, base):
    """One value of the MaxMind DB format, and where the next one starts."""
    kind, size, at = data[at] >> 5, data[at] & 31, at + 1
    if kind == 1:  # pointer
        extra = (size >> 3) + 1
        target = number(data, at, extra)
        if extra < 4:
            target += ((size & 7) << 8 * extra) + (0, 2048, 526336)[extra - 1]
        return decode(data, base + target, base)[0], at + extra
    if kind == 0:
        kind, at = data[at] + 7, at + 1
    if size > 28:
        extra = size - 28
        size, at = number(data, at, extra) + (29, 285, 65821)[extra - 1], at + extra
    if kind == 2:
        number(data, at, size)  # checks the length
        return data[at:at + size].decode(errors="replace"), at + size
    if kind in (5, 6, 9):
        return number(data, at, size), at + size
    if kind not in (7, 11):
        raise ValueError(f"unexpected type {kind}")
    values = []
    for _ in range(size * 2 if kind == 7 else size):
        value, at = decode(data, at, base)
        values.append(value)
    return dict(zip(values[::2], values[1::2])) if kind == 7 else values, at


def check(data):
    """Read the whole database the way the outlet does. Returns its build time."""
    start = data.rindex(MARKER, max(0, len(data) - (128 << 10))) + len(MARKER)
    meta = decode(data, start, start)[0]
    nodes, built = meta["node_count"], meta["build_epoch"]
    if not (meta["database_type"].startswith("DBIP-ASN-Lite") and 0 < nodes * 6 < start
            and meta["record_size"] == 24 and meta["ip_version"] == 6 and built <= time.time()):
        raise ValueError(f"unexpected metadata: {meta}")
    tree = nodes * 6

    if any(data[tree:tree + 16]):
        raise ValueError("the tree does not end where it should")

    def as_number(record):
        if record < nodes + 16:
            raise ValueError("a record points between the sections")
        return decode(data, record - nodes + tree, tree + 16)[0]["autonomous_system_number"]

    # Every prefix must lead to an AS number. 2002::/16, 2001::/32 and ::ffff:0:0/96 point back
    # at the IPv4 part, which the outlet reads once. Any other node used twice is an error: a small
    # file could be endless that way, and that kills the outlet.
    ipv4 = 0
    for _ in range(96):
        ipv4 = number(data, ipv4 * 6, 3)
        if ipv4 >= nodes:
            raise ValueError("there are no IPv4 addresses")
    todo, seen, records, prefixes = [0], bytearray(nodes), set(), 0
    for depth in range(129):
        level, todo = todo, []
        for node in level:
            if node > nodes:
                prefixes += 1
                records.add(node)
            elif node == nodes or (node == ipv4 and (depth in (16, 32) or depth == 96 and seen[node])):
                continue
            elif seen[node] or node == ipv4 and depth != 96:
                raise ValueError("the tree uses a node twice")
            else:
                seen[node] = 1
                todo += number(data, node * 6, 3), number(data, node * 6 + 3, 3)
    if todo:
        raise ValueError("the tree is deeper than an address")
    if prefixes not in PREFIXES:
        raise ValueError(f"unexpected number of prefixes: {prefixes}")
    for record in records:
        if not 0 <= as_number(record) < 1 << 32:
            raise ValueError("an AS number is not a number")

    for address, expected in KNOWN.items():
        bits, node = int(ipaddress.ip_address(address)), 0
        for shift in range(127, -1, -1):
            node = number(data, node * 6 + (bits >> shift & 1) * 3, 3)
            if node >= nodes:
                break
        if node <= nodes or as_number(node) != expected:
            raise ValueError(f"{address} is not in AS {expected}")
    return built


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """DB-IP serves the file directly, so any redirect is an error."""

    def redirect_request(self, *args):
        return None


def download(url):
    request = urllib.request.Request(url, headers={"User-Agent": "heavy-flow-asn-refresh"})
    with urllib.request.build_opener(NoRedirect).open(request, timeout=60) as response:
        packed = response.read(MAX_DOWNLOAD + 1)
    if len(packed) > MAX_DOWNLOAD:
        raise ValueError("the download is too large")
    gzip = zlib.decompressobj(wbits=31)
    data = gzip.decompress(packed, MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise ValueError("the unpacked file is too large")
    if not gzip.eof:  # reached only when length and CRC are right
        raise ValueError("the download is cut off")
    return data


def release(timestamp):
    # A release appears during the 1st of the month. Move to it on the 4th, so a late one is no failure.
    return time.strftime("%Y-%m", time.gmtime(timestamp - 3 * 86400))


def main(target):
    lock = open(target + ".lock", "w")  # a run started by hand may overlap the daily one
    fcntl.flock(lock, fcntl.LOCK_EX)
    wanted = release(time.time())
    installed = 0
    if os.path.exists(target):
        try:
            with open(target, "rb") as old:
                installed = check(old.read(MAX_FILE + 1))
        except Exception as error:
            print(f"the file in place is bad, replacing it: {error!r}")
        else:
            if release(os.path.getmtime(target)) == wanted:
                print(f"release {wanted} is already in place")
                return

    data = download(URL.format(wanted))
    if check(data) < installed:
        raise ValueError("older than the file in place")

    # Renaming is atomic, and it is the event that makes the outlet load the file.
    with open(target + ".new", "wb") as new:
        new.write(data)
        new.flush()
        os.fsync(new.fileno())
    os.replace(target + ".new", target)
    print(f"installed release {wanted}, {len(data)} bytes")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/asn/asn.mmdb")
