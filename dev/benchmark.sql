-- All times and addresses are invented. Hypervisors report both directions of a
-- local delivery. Only the egress copy counts, not ingress or gateway records.
INSERT INTO {db:Identifier}.{table:Identifier} (
    TimeReceived, SamplingRate, ExporterAddress, ExporterRole, FlowDirection,
    SrcAddr, DstAddr, SrcNetName, DstNetName, DstAS, EType, Proto, SrcPort, DstPort, Bytes, Packets)
WITH
    number % 100 AS kind,
    kind < 82 AS hv,
    kind >= 82 AND kind < 96 AS sw,
    -- The first five in each hundred are the egress copies of the next five.
    cityHash64(number + if(kind < 5, 5, 0)) AS h,
    cityHash64(h) AS peer,
    if(h % 5 = 0, 60, 1 + h % 120) AS client,
    if(hv, 10 + client % 4, if(sw, 2 + h % 2, 1)) AS exporter,
    kind >= 96 OR (kind >= 10 AND peer % 5 = 0) AS outside,
    [443, 443, 53, 2049, 6443, 22, 5432, 8080][cityHash64('port', h) % 8 + 1] AS port,
    (net, host) -> IPv4ToIPv6(toIPv4(toUInt32(net + host))) AS ip
SELECT
    toDateTime({start:Date}, 'UTC') + intDiv(number, {daily:UInt64}) * 86400 + cityHash64('time', h) % 86400,
    if(sw, 4096, 1), ip(0xC0000200, exporter), multiIf(hv, 'hypervisor', sw, 'switch', 'gateway'),
    multiIf(kind < 5, 'egress', hv, 'ingress', 'undefined'),
    ip(if(kind >= 96, 0x0AC80900, 0x0AC80100), client),
    if(outside, ip(0xC6336400, 1 + peer % 200), ip(if(hv, 0x0AC80200, 0x0AC80400), 1 + peer % 240)),
    if(kind >= 96, 'guest', 'Docker'), multiIf(outside, '', hv, 'pods', 'storage'),
    if(outside, 64500, 0), 2048, if(port = 53, 17, 6), 32768 + peer % 28000, port,
    100 + h % 1300, 1
FROM numbers({days:UInt32} * {daily:UInt64})
SETTINGS max_threads = 1, max_block_size = 65536, min_insert_block_size_rows = 65536, min_insert_block_size_bytes = 0;
