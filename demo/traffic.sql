-- One row per conversation and direction per hour. Local IDs are network number
-- followed by the last octet; 1..3 are documentation addresses with private ASNs.
INSERT INTO {db:Identifier}.{table:Identifier}
    (TimeReceived, SamplingRate, ExporterAddress, ExporterRole, EType, Proto,
     SrcAddr, DstAddr, SrcPort, DstPort, SrcAS, DstAS, SrcNetName, DstNetName, Bytes, Packets)
WITH
    toDateTime({now:UInt32}, 'UTC') AS started,
    number + {first:UInt32} AS age,
    toStartOfHour(started) - toIntervalHour(age) AS stamp,
    dateDiff('day', stamp, started, 'America/New_York') AS days_ago,
    toHour(stamp, 'America/New_York') AS hour,
    -- Schedule by elapsed hours after local midnight: 1 AM can occur twice.
    dateDiff('hour', toStartOfDay(stamp, 'America/New_York'), stamp, 'UTC') AS elapsed,
    toDayOfWeek(stamp, 0, 'America/New_York') >= 6 AS weekend,
    cityHash64(stamp, client, server, port) AS noise,
    multiIf(
        activity = 'backup', elapsed = 1,
        activity = 'upload', days_ago BETWEEN 1 AND 3 AND elapsed IN (2, 3),
        activity = 'movie', hour BETWEEN 19 AND 22 OR (weekend AND hour BETWEEN 14 AND 16),
        activity = 'work', NOT weekend AND hour BETWEEN 8 AND 17,
        activity = 'home', hour BETWEEN 7 AND 23 AND (weekend OR hour NOT BETWEEN 9 AND 15 OR noise % 4 = 0),
        1) AS active,
    id -> if(id < 10, '', ['Home', 'Office', 'Servers', 'Cameras'][intDiv(id, 100)]) AS zone,
    id -> toIPv6(if(id < 10, concat('198.51.100.', toString(id)),
        concat('192.168.', toString(intDiv(id, 100) * 10), '.', toString(id % 100)))) AS ip,
    id -> if(id < 10, 64511 + id, 0) AS asn,
    49152 + noise % 16384 AS ephemeral,
    if(reply, server, client) AS src,
    if(reply, client, server) AS dst,
    if(reply, down, up) * if(activity = 'upload', 1400 - 250 * days_ago + noise % 100, 500 + noise % 1000) AS volume
SELECT
    if(age = 0, started, stamp + if(reply, 3540, 60)), 1,
    toIPv6(if(router, '192.168.10.1', '192.168.10.2')), if(router, 'gateway', 'switch'),
    2048, if(port IN (53, 123) OR activity = 'movie', 17, 6),
    ip(src), ip(dst), if(reply, port, ephemeral), if(reply, ephemeral, port),
    asn(src), asn(dst), zone(src), zone(dst), volume, 1 + intDiv(volume, 1200)
FROM numbers({hours:UInt32}) AS times
CROSS JOIN values('client UInt16, server UInt16, port UInt16, up UInt64, down UInt64, activity String',
    -- Typical sent and received kB. The camera sends more on each of the last three nights.
    (110, 2, 443, 18000, 180000, 'home'), (110, 310, 445, 42000, 62000, 'home'),
    (111, 3, 443, 8000, 120000, 'home'), (112, 3, 443, 13000, 75000, 'home'),
    (113, 1, 443, 3000, 95000, 'home'), (114, 1, 443, 42000, 2400000, 'movie'),
    (115, 2, 443, 9000, 155000, 'home'), (116, 1, 443, 900, 34000, 'home'),
    (117, 3, 443, 100, 700, 'home'), (114, 313, 32400, 8000, 420000, 'home'),
    (210, 310, 445, 72000, 480000, 'work'), (211, 310, 445, 26000, 99000, 'work'),
    (210, 2, 443, 22000, 180000, 'work'), (211, 3, 443, 57000, 84000, 'work'),
    (210, 212, 9100, 4100, 210, 'work'), (213, 310, 445, 7200, 90, 'work'),
    (214, 2, 5060, 8000, 8100, 'work'), (215, 3, 443, 42000, 81000, 'work'),
    (310, 311, 873, 7100000, 110000, 'backup'), (312, 3, 25, 240, 1100, 'always'),
    (314, 2, 53, 125, 420, 'always'), (315, 314, 53, 110, 375, 'always'),
    (316, 410, 554, 2500, 155000, 'always'), (316, 411, 554, 2400, 145000, 'always'),
    (316, 412, 554, 2100, 120000, 'always'), (413, 315, 1883, 550, 120, 'always'),
    (410, 3, 443, 17600000, 140000, 'upload')) AS pairs
-- The router reports a second copy of internet flows. Only the switch counts.
ARRAY JOIN [0, 1, 0, 1] AS reply, [0, 0, 1, 1] AS router
WHERE active AND (NOT router OR server < 10) AND NOT (days_ago = 5 AND hour BETWEEN 12 AND 14)
SETTINGS max_block_size = 512, min_insert_block_size_rows = 65536, min_insert_block_size_bytes = 0;
