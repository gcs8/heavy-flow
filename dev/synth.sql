-- One day of synthetic flows. Every value is invented; addresses are from
-- 10.200.0.0/16, documentation ranges and hashes. The same parameters always
-- give the same rows. Parameters:
--   day      Date
--   switch   sampled packets from two switches, 1 in 4096
--   gateway  flow records from the gateway, unsampled
--   peers    size of the pool of internet addresses
--   db, table  where to insert
--
-- Popularity is log-uniform (rank = n^u), so a few conversations dominate and
-- there is a long tail. Assumed traffic:
--   switch:  5500 internal conversations, 1500 of them new each day; 1 in 10 is internet
--   gateway: 86% internet, 10% between VLANs, 3% peer-to-peer, 0.5% DNS over the gateway, 0.5% inbound scans
INSERT INTO {db:Identifier}.{table:Identifier} (
    TimeReceived, SamplingRate, ExporterAddress, ExporterName, ExporterGroup, ExporterRole, ExporterSite,
    SrcAddr, DstAddr, SrcNetMask, DstNetMask, SrcAS, DstAS, SrcNetName, DstNetName, SrcNetRole, DstNetRole,
    SrcCountry, DstCountry, InIfName, OutIfName, InIfDescription, OutIfDescription, InIfSpeed, OutIfSpeed,
    InIfBoundary, OutIfBoundary, EType, Proto, SrcPort, DstPort, Bytes, Packets)
WITH
    ['servers', 'docker', 'lab', 'guests', 'storage', 'vmotion', 'default', 'iot', 'cameras', 'guest', 'ipmi', 'vpn'] AS zone_names,
    [40, 120, 30, 20, 10, 6, 40, 60, 16, 20, 12, 8] AS zone_hosts,
    x -> x / 18446744073709551616. AS unit,
    (n, h) -> toUInt64(exp(unit(h) * log(n))) AS rank_of,       -- 1..n, log-uniform
    (z, h) -> IPv4ToIPv6(toIPv4(toUInt32(0x0AC80000 + z * 256 + 10 + h % zone_hosts[z + 1]))) AS host_ip,
    p -> IPv4ToIPv6(toIPv4(toUInt32(0x20000000 + cityHash64('peer', p) % 0x40000000))) AS peer_ip
SELECT
    t, if(is_switch, 4096, 1), exporter, name, if(is_switch, 'switches', 'edge'), if(is_switch, 'switch', 'gateway'), 'lab',
    if(rev, s_ip, c_ip), if(rev, c_ip, s_ip), 24, if(s_zone < 0, 0, 24),
    if(rev, s_as, c_as), if(rev, c_as, s_as),
    if(rev, s_name, c_name), if(rev, c_name, s_name), if(rev, s_role, c_role), if(rev, c_role, s_role),
    if(rev, s_cc, c_cc), if(rev, c_cc, s_cc),
    if(rev, s_if, c_if), if(rev, c_if, s_if), if(rev, s_if, c_if) || ' port', if(rev, c_if, s_if) || ' port', 25000, 25000,
    if(rev AND s_zone < 0, 'external', 'internal'), if(NOT rev AND s_zone < 0, 'external', 'internal'),
    0x0800, proto, if(rev, s_port, c_port), if(rev, c_port, s_port),
    pkts * if(rev = heavy_down, if(jumbo, 8900, 1400), 90), pkts
FROM
(
    SELECT *,
        r1 % 100 < 55 AS rev,
        conv % 10 < 7 AS heavy_down,
        s_zone = 4 OR s_zone = 5 AS jumbo,
        host_ip(c_zone, c_host) AS c_ip,
        if(s_zone < 0, peer_ip(peer), host_ip(s_zone, bitShiftRight(conv, 20))) AS s_ip,
        toUInt32(0) AS c_as,
        toUInt32(if(s_zone < 0, 1000 + rank_of(3000, cityHash64('as', peer)), 0)) AS s_as,
        zone_names[c_zone + 1] AS c_name,
        if(s_zone < 0, '', zone_names[s_zone + 1]) AS s_name,
        if(c_zone < 6, 'switch', 'gateway') AS c_role,
        multiIf(s_zone < 0, '', s_zone < 6, 'switch', 'gateway') AS s_role,
        '' AS c_cc,
        if(s_zone < 0, ['US', 'US', 'US', 'DE', 'NL', 'IE', 'GB', 'SG'][cityHash64('cc', s_as) % 8 + 1], '') AS s_cc,
        if(is_switch, 'eth1/1/' || toString(1 + cityHash64(c_ip) % 48), 'br' || toString(c_zone)) AS c_if,
        multiIf(s_zone < 0, if(is_switch, 'eth1/1/48', 'wan0'), is_switch, 'eth1/1/' || toString(1 + cityHash64(s_ip) % 48), 'br' || toString(s_zone)) AS s_if,
        -- Client ports change every few minutes. 1 host in 10 uses the wide BSD range.
        toUInt16(multiIf(
            kind = 'p2p', 51413,
            c_ip_hash % 10 = 0, 10000 + port_seed % 55536,
            c_ip_hash % 10 < 3, 49152 + port_seed % 16384,
            32768 + port_seed % 28232)) AS c_port,
        toUInt16(multiIf(
            kind = 'scan', if(r2 % 4 = 0, r3 % 65536, [22, 23, 80, 443, 445, 3389, 8080, 5900][r3 % 8 + 1]),
            kind = 'p2p', 1024 + peer * 7919 % 64000,
            kind = 'dns', 53,
            s_zone < 0, multiIf(conv % 100 < 82, 443, conv % 100 < 87, 80, conv % 100 < 90, 53, conv % 100 < 92, 123, conv % 100 < 95, 5228, 1024 + conv % 60000),
            s_zone = 4, [2049, 3260, 445][conv % 3 + 1],
            s_zone = 5, 8000,
            [443, 443, 22, 53, 5432, 6443, 8080, 9100, 9090, 3306, 10250, 1883, 30000 + conv % 2000, 9000 + conv % 900][conv % 14 + 1])) AS s_port,
        toUInt32(if(kind = 'p2p' OR s_port IN (53, 123) OR (s_port = 443 AND conv % 3 = 0), 17, 6)) AS proto,
        toUInt64(if(is_switch, 1, rank_of(3000, r4))) AS pkts,
        multiIf(NOT is_switch, 'edge', r5 % 2 = 0, 'switch-a', 'switch-b') AS name,
        multiIf(NOT is_switch, toIPv6('192.0.2.1'), r5 % 2 = 0, toIPv6('192.0.2.2'), toIPv6('192.0.2.3')) AS exporter
    FROM
    (
        SELECT *,
            cityHash64(host_ip(c_zone, c_host)) AS c_ip_hash,
            cityHash64(conv, intDiv(toUnixTimestamp(t), 60 + conv % 240), r2 % 4) AS port_seed
        FROM
        (
            SELECT *,
                -- A conversation is a hash; its low bits pick the client host, port and so on.
                multiIf(
                    kind IN ('lan', 'vlan'), cityHash64(kind, c, if(c > 4000, toUInt32({day:Date}), 0)),
                    kind = 'dns', cityHash64(kind, r2 % 382),
                    kind = 'scan', cityHash64(kind),
                    cityHash64(kind, u, k, if(k > 60, toUInt32({day:Date}), 0))) AS conv,
                if(kind = 'inet', cityHash64('host', u), conv) AS c_host,
                -- Internet: each of 300 clients has up to 600 peers, 60 of them lasting.
                multiIf(
                    kind = 'scan', r3,
                    kind = 'p2p', rank_of({peers:UInt64} * 5, r3),
                    rank_of({peers:UInt64}, cityHash64('pick', u, k, if(k > 60, toUInt32({day:Date}), 0)))) AS peer,
                toInt32(multiIf(
                    kind = 'lan', [0, 0, 0, 1, 1, 1, 1, 2, 2, 3, 4, 5, 6, 7][conv % 14 + 1],
                    kind = 'vlan', [6, 6, 6, 7, 7, 8, 9, 10, 11, 0][conv % 10 + 1],
                    kind = 'scan', 6,
                    kind = 'dns', [1, 1, 2, 6, 7, 7][conv % 6 + 1],
                    kind = 'p2p', 0,
                    [0, 1, 1, 1, 2, 3, 6, 6, 6, 7, 7, 9, 11][cityHash64('zone', u) % 13 + 1])) AS c_zone,
                toInt32(multiIf(
                    kind = 'lan', [0, 0, 1, 1, 2, 3, 4, 4, 4, 5, 6, 1][bitShiftRight(conv, 10) % 12 + 1],
                    kind = 'vlan', [0, 0, 1, 1, 2, 3, 4, 7][bitShiftRight(conv, 10) % 8 + 1],
                    kind = 'dns', 0,
                    -1)) AS s_zone
            FROM
            (
                SELECT
                    number < {switch:UInt64} AS is_switch,
                    cityHash64({day:Date}, number, 1) AS r1, cityHash64({day:Date}, number, 2) AS r2, cityHash64({day:Date}, number, 3) AS r3,
                    cityHash64({day:Date}, number, 4) AS r4, cityHash64({day:Date}, number, 5) AS r5, cityHash64({day:Date}, number, 6) AS r6,
                    cityHash64({day:Date}, number, 7) AS r7,
                    -- 60% spread over the day, 40% between 17:00 and 23:00 UTC.
                    toDateTime({day:Date}, 'UTC') + toUInt32(if(r1 % 1000 < 600, r2 % 86400, 61200 + r2 % 21600)) AS t,
                    multiIf(is_switch, if(r7 % 10 = 0, 'inet', 'lan'),
                        r7 % 1000 < 860, 'inet', r7 % 1000 < 960, 'vlan', r7 % 1000 < 990, 'p2p', r7 % 1000 < 995, 'dns', 'scan') AS kind,
                    rank_of(5500, r3) AS c,
                    rank_of(300, r4) AS u,
                    rank_of(600, r6) AS k
                FROM numbers({switch:UInt64} + {gateway:UInt64})
            )
        )
    )
);
