-- Heavy Flow hourly rollups, fed from Akvorado's raw flow table. See docs/how-it-works.md and docs/external.md.
--
-- Everything lives in its own database. The only object that touches Akvorado's
-- schema is the last one, heavyflow.flows_tap.
--
--   default.flows --flows_tap--> flows_in (stores nothing) --+--> endpoint_hourly
--                                                            +--> zone_hourly
--                                                            +--> exporter_hourly
--                                                            +--> flows_counted

-- Needs ClickHouse 26.2 or newer. Its defaults tell a batch that is sent twice from
-- two batches that happen to add up to the same hourly row.

CREATE DATABASE IF NOT EXISTS heavyflow;

-- Input and all classification rules. ENGINE = Null keeps no rows; it only
-- passes each inserted block on to the views below.
CREATE TABLE IF NOT EXISTS heavyflow.flows_in
(
    -- Copied from Akvorado, same names.
    TimeReceived DateTime,
    SamplingRate UInt64,
    ExporterAddress IPv6,
    ExporterRole LowCardinality(String),   -- 'gateway', 'switch' or 'hypervisor'
    EType UInt32,
    Proto UInt32,
    SrcAddr IPv6,
    DstAddr IPv6,
    SrcPort UInt16,
    DstPort UInt16,
    SrcAS UInt32,
    DstAS UInt32,
    SrcNetName LowCardinality(String),     -- VLAN or zone name
    DstNetName LowCardinality(String),
    SrcNetRole LowCardinality(String),     -- 'gateway' if the gateway exports this network, else 'switch'
    DstNetRole LowCardinality(String),
    Bytes UInt64,
    Packets UInt64,
    FlowDirection Enum8('undefined' = 0, 'ingress' = 1, 'egress' = 2),   -- hypervisors only: into or out of the virtual switch

    -- Zone: the configured network name, else what the address says.
    zones Array(String) MATERIALIZED arrayMap((name, ip) -> multiIf(
        name != '', name,
        EType NOT IN (0x0800, 0x86dd), 'non-ip',
        ip BETWEEN toIPv6('::ffff:224.0.0.0') AND toIPv6('::ffff:239.255.255.255')
            OR ip = toIPv6('::ffff:255.255.255.255')
            OR ip >= toIPv6('ff00::'),
        'multicast',
        ip BETWEEN toIPv6('::ffff:169.254.0.0') AND toIPv6('::ffff:169.254.255.255')
            OR ip BETWEEN toIPv6('fe80::') AND toIPv6('febf:ffff:ffff:ffff:ffff:ffff:ffff:ffff'),
        'link-local',
        ip BETWEEN toIPv6('::ffff:10.0.0.0') AND toIPv6('::ffff:10.255.255.255')
            OR ip BETWEEN toIPv6('::ffff:172.16.0.0') AND toIPv6('::ffff:172.31.255.255')
            OR ip BETWEEN toIPv6('::ffff:192.168.0.0') AND toIPv6('::ffff:192.168.255.255')
            OR ip BETWEEN toIPv6('::ffff:100.64.0.0') AND toIPv6('::ffff:100.127.255.255')
            OR ip BETWEEN toIPv6('::ffff:127.0.0.0') AND toIPv6('::ffff:127.255.255.255')
            OR ip BETWEEN toIPv6('::ffff:0.0.0.0') AND toIPv6('::ffff:0.255.255.255')
            OR ip BETWEEN toIPv6('::') AND toIPv6('::1')
            OR ip BETWEEN toIPv6('fc00::') AND toIPv6('fdff:ffff:ffff:ffff:ffff:ffff:ffff:ffff'),
        'unmapped',
        'internet'), [toString(SrcNetName), toString(DstNetName)], [SrcAddr, DstAddr]),
    src_zone LowCardinality(String) MATERIALIZED zones[1],
    dst_zone LowCardinality(String) MATERIALIZED zones[2],
    is_internet UInt8 MATERIALIZED src_zone = 'internet' OR dst_zone = 'internet',

    -- How likely a port is the service side. 0: listed below, 1: below 1024,
    -- 2: 1024-32767, 3: ephemeral or absent. Listed ports beat other low ports
    -- because NFS clients connect from ports below 1024. With an internet peer,
    -- unlisted ports from 1024 up all count as ephemeral, so scans and
    -- peer-to-peer traffic cannot add a row per port.
    ranks Array(UInt8) MATERIALIZED arrayMap(port -> multiIf(
        port = 0, 3,
        port IN (22, 25, 53, 67, 80, 88, 111, 123, 135, 137, 138, 139, 143, 161, 162, 389, 443, 445, 465, 500,
            514, 546, 547, 554, 587, 623, 636, 853, 873, 902, 993, 995, 1194, 1433, 1812, 1813, 1883, 1900, 1935,
            2049, 2377, 2379, 2380, 3128, 3260, 3300, 3306, 3389, 3478, 4420, 4500, 4739, 4789, 5060, 5201, 5222,
            5228, 5353, 5355, 5432, 5671, 5672, 5683, 5900, 5985, 5986, 6081, 6343, 6379, 6443, 6514, 6789, 7946,
            8000, 8006, 8007, 8080, 8123, 8443, 8472, 8883, 9000, 9090, 9092, 9093, 9100, 9200, 9997, 10001,
            10050, 10051, 10250, 11211, 20048, 25565, 27017, 32400, 51820), 0,
        port = 41641 AND Proto = 17, 0,         -- Tailscale; over TCP it is just a client port
        port < 1024, 1,
        port < 32768 AND NOT is_internet, 2,
        3), [SrcPort, DstPort]),
    src_rank UInt8 MATERIALIZED ranks[1],
    dst_rank UInt8 MATERIALIZED ranks[2],
    -- Swapping source and destination swaps the side and keeps the port, so
    -- both directions of a conversation land on the same service port.
    service_side Enum8('none' = 0, 'source' = 1, 'destination' = 2, 'both' = 3) MATERIALIZED multiIf(
        Proto NOT IN (6, 17, 132), 'none',      -- only TCP, UDP and SCTP have ports
        src_rank = 3 AND dst_rank = 3, 'none',
        SrcPort = DstPort, 'both',
        src_rank < dst_rank, 'source',
        dst_rank < src_rank, 'destination',
        src_rank = 2, 'none',                   -- two unlisted mid-range ports: cannot tell
        SrcPort < DstPort, 'source',
        'destination'),
    service_port UInt16 MATERIALIZED multiIf(
        service_side = 'none', 0,
        service_side = 'destination', DstPort,
        SrcPort),

    -- THE COUNTING RULE. counted = 1 on the one kind of exporter used for totals.
    -- Hypervisor hosts are extra: they count what stays inside one host.
    -- Before the hour below, that is always the switches. 2100 means the gateway
    -- is never used. To start using it, see "Counting a gateway" in docs/external.md.
    trust_gateway UInt8 MATERIALIZED toStartOfHour(TimeReceived, 'UTC') >= toDateTime('2100-01-01 00:00:00', 'UTC'),
    -- The same for hypervisor hosts. See "Counting hypervisors" in docs/external.md.
    trust_hypervisors UInt8 MATERIALIZED toStartOfHour(TimeReceived, 'UTC') >= toDateTime('2100-01-01 00:00:00', 'UTC'),
    -- From that hour on, the gateway counts what enters or leaves a network with
    -- role 'gateway'. The switches keep the rest, and also multicast and
    -- link-local, which the gateway does not forward.
    -- A hypervisor host reports a packet when a VM sends it ('ingress'), and again when it is handed to
    -- a VM on the same host ('egress'). Only the second one stayed inside the host.
    -- It counts only between the networks listed here, so nothing that is
    -- sent to the internet or to an unlisted network. Broadcast also leaves the host,
    -- so the switches count it: list only IPv4 networks made of /24s, where it ends in .255.
    counted UInt8 MATERIALIZED if(
        ExporterRole = 'hypervisor',
        trust_hypervisors AND FlowDirection = 'egress' AND src_zone IN ('Docker', 'pods') AND dst_zone IN ('Docker', 'pods') AND bitAnd(toUInt128(DstAddr), 255) != 255,
        ExporterRole = if(
            trust_gateway AND (SrcNetRole = 'gateway' OR DstNetRole = 'gateway')
                AND src_zone != dst_zone AND dst_zone != 'multicast' AND NOT has(zones, 'link-local'),
            'gateway', 'switch'))
)
ENGINE = Null;

-- One row per hour, source, destination, protocol, service port and exporter.
-- Internet addresses are replaced by '::' and their AS number.
-- Always query with sum() and GROUP BY: rows are merged in the background.
CREATE TABLE IF NOT EXISTS heavyflow.endpoint_hourly
(
    hour DateTime('UTC') CODEC(DoubleDelta, ZSTD(3)),
    exporter IPv6 CODEC(ZSTD(3)),
    src IPv6 CODEC(ZSTD(3)),
    dst IPv6 CODEC(ZSTD(3)),
    src_as UInt32 CODEC(ZSTD(3)),
    dst_as UInt32 CODEC(ZSTD(3)),
    src_zone LowCardinality(String),
    dst_zone LowCardinality(String),
    proto UInt8 CODEC(ZSTD(3)),
    service_port UInt16 CODEC(ZSTD(3)),
    service_side Enum8('none' = 0, 'source' = 1, 'destination' = 2, 'both' = 3) CODEC(ZSTD(3)),
    counted UInt8 CODEC(ZSTD(3)),   -- part of the key, so counted and uncounted rows never merge
    bytes SimpleAggregateFunction(sum, UInt64) CODEC(T64, ZSTD(3)),    -- multiplied by the sampling rate
    packets SimpleAggregateFunction(sum, UInt64) CODEC(T64, ZSTD(3)),  -- multiplied by the sampling rate
    records SimpleAggregateFunction(sum, UInt64) CODEC(T64, ZSTD(3)),  -- raw records behind the estimate
    max_rate SimpleAggregateFunction(max, UInt64) CODEC(ZSTD(3)),      -- 1 means measured, not estimated
    scope String ALIAS multiIf(src_zone = 'internet' AND dst_zone = 'internet', 'external', src_zone = 'internet', 'inbound', dst_zone = 'internet', 'outbound', 'internal'),
    INDEX dst_bloom dst TYPE bloom_filter(0.01) GRANULARITY 1
)
ENGINE = AggregatingMergeTree
PARTITION BY toMonday(hour)
ORDER BY (src, dst, src_as, dst_as, proto, service_port, service_side, exporter, src_zone, dst_zone, counted, hour)
TTL hour + INTERVAL 1 YEAR
SETTINGS ttl_only_drop_parts = 1, non_replicated_deduplication_window = 1000;

-- One row per hour, zone pair, protocol and exporter.
CREATE TABLE IF NOT EXISTS heavyflow.zone_hourly
(
    hour DateTime('UTC') CODEC(DoubleDelta, ZSTD(3)),
    exporter IPv6 CODEC(ZSTD(3)),
    src_zone LowCardinality(String),
    dst_zone LowCardinality(String),
    proto UInt8 CODEC(ZSTD(3)),
    counted UInt8 CODEC(ZSTD(3)),   -- part of the key, so counted and uncounted rows never merge
    bytes SimpleAggregateFunction(sum, UInt64) CODEC(T64, ZSTD(3)),
    packets SimpleAggregateFunction(sum, UInt64) CODEC(T64, ZSTD(3)),
    records SimpleAggregateFunction(sum, UInt64) CODEC(T64, ZSTD(3)),
    max_rate SimpleAggregateFunction(max, UInt64) CODEC(ZSTD(3)),
    scope String ALIAS multiIf(src_zone = 'internet' AND dst_zone = 'internet', 'external', src_zone = 'internet', 'inbound', dst_zone = 'internet', 'outbound', 'internal')
)
ENGINE = AggregatingMergeTree
PARTITION BY toYear(hour)
ORDER BY (src_zone, dst_zone, proto, exporter, counted, hour)
TTL hour + INTERVAL 5 YEAR
SETTINGS ttl_only_drop_parts = 1, non_replicated_deduplication_window = 1000;

-- One row per hour and exporter, counted or not. A missing row means that no flow
-- was stored: the exporter was silent, dead or rejected. Flows cannot tell which.
CREATE TABLE IF NOT EXISTS heavyflow.exporter_hourly
(
    hour DateTime('UTC'),
    exporter IPv6,
    first_flow SimpleAggregateFunction(min, DateTime('UTC')),   -- when the collector received it
    last_flow SimpleAggregateFunction(max, DateTime('UTC')),
    records SimpleAggregateFunction(sum, UInt64)
)
ENGINE = AggregatingMergeTree
PARTITION BY toYear(hour)
ORDER BY (exporter, hour)
TTL hour + INTERVAL 5 YEAR
SETTINGS ttl_only_drop_parts = 1, non_replicated_deduplication_window = 1000;

-- Counted raw flows, already classified, for fast raw questions in the API.
-- Same columns as heavyflow.flows_classified, kept as long as default.flows.
-- Retention follows default.flows (30 days); if raw retention changes, update this TTL too.
CREATE TABLE IF NOT EXISTS heavyflow.flows_counted
(
    TimeReceived DateTime('UTC') CODEC(Delta, ZSTD(1)),
    exporter IPv6 CODEC(ZSTD(1)),
    src IPv6 CODEC(ZSTD(1)),
    dst IPv6 CODEC(ZSTD(1)),
    src_as UInt32 CODEC(ZSTD(1)),
    dst_as UInt32 CODEC(ZSTD(1)),
    src_zone LowCardinality(String),
    dst_zone LowCardinality(String),
    proto UInt8 CODEC(ZSTD(1)),
    service_port UInt16 CODEC(ZSTD(1)),
    service_side Enum8('none' = 0, 'source' = 1, 'destination' = 2, 'both' = 3) CODEC(ZSTD(1)),
    client_port UInt16 CODEC(ZSTD(1)),
    counted UInt8 ALIAS 1,
    bytes UInt64 CODEC(T64, ZSTD(1)),
    packets UInt64 CODEC(T64, ZSTD(1)),
    records UInt64 ALIAS 1,
    max_rate UInt64 CODEC(ZSTD(1)),
    INDEX dst_bloom dst TYPE bloom_filter(0.01) GRANULARITY 1
)
ENGINE = MergeTree
PARTITION BY toDate(TimeReceived, 'UTC')
ORDER BY (src, dst, TimeReceived)
TTL TimeReceived + INTERVAL 30 DAY
SETTINGS ttl_only_drop_parts = 1, non_replicated_deduplication_window = 1000;

CREATE MATERIALIZED VIEW IF NOT EXISTS heavyflow.endpoint_hourly_mv TO heavyflow.endpoint_hourly AS
SELECT
    toStartOfHour(TimeReceived, 'UTC') AS hour,
    ExporterAddress AS exporter,
    if(src_zone = 'internet', toIPv6('::'), SrcAddr) AS src,
    if(dst_zone = 'internet', toIPv6('::'), DstAddr) AS dst,
    if(src_zone = 'internet', SrcAS, 0) AS src_as,
    if(dst_zone = 'internet', DstAS, 0) AS dst_as,
    src_zone,
    dst_zone,
    toUInt8(Proto) AS proto,
    service_port,
    service_side,
    counted,
    sum(Bytes * SamplingRate) AS bytes,
    sum(Packets * SamplingRate) AS packets,
    count() AS records,
    max(SamplingRate) AS max_rate
FROM heavyflow.flows_in
GROUP BY hour, exporter, src, dst, src_as, dst_as, src_zone, dst_zone, proto, service_port, service_side, counted;

CREATE MATERIALIZED VIEW IF NOT EXISTS heavyflow.zone_hourly_mv TO heavyflow.zone_hourly AS
SELECT
    toStartOfHour(TimeReceived, 'UTC') AS hour,
    ExporterAddress AS exporter,
    src_zone,
    dst_zone,
    toUInt8(Proto) AS proto,
    counted,
    sum(Bytes * SamplingRate) AS bytes,
    sum(Packets * SamplingRate) AS packets,
    count() AS records,
    max(SamplingRate) AS max_rate
FROM heavyflow.flows_in
GROUP BY hour, exporter, src_zone, dst_zone, proto, counted;

CREATE MATERIALIZED VIEW IF NOT EXISTS heavyflow.exporter_hourly_mv TO heavyflow.exporter_hourly AS
SELECT
    toStartOfHour(TimeReceived, 'UTC') AS hour,
    ExporterAddress AS exporter,
    min(TimeReceived) AS first_flow,
    max(TimeReceived) AS last_flow,
    count() AS records
FROM heavyflow.flows_in
GROUP BY hour, exporter;

CREATE MATERIALIZED VIEW IF NOT EXISTS heavyflow.flows_counted_mv TO heavyflow.flows_counted AS
SELECT
    TimeReceived,
    ExporterAddress AS exporter,
    SrcAddr AS src,
    DstAddr AS dst,
    if(src_zone = 'internet', SrcAS, 0) AS src_as,
    if(dst_zone = 'internet', DstAS, 0) AS dst_as,
    src_zone,
    dst_zone,
    toUInt8(Proto) AS proto,
    service_port,
    service_side,
    multiIf(service_side = 'source', DstPort, service_side = 'destination', SrcPort, 0) AS client_port,
    Bytes * SamplingRate AS bytes,
    Packets * SamplingRate AS packets,
    SamplingRate AS max_rate
FROM heavyflow.flows_in
WHERE counted;

-- Attach to Akvorado last, once everything behind it exists. From here on, an
-- error in any view above makes Akvorado's insert fail and retry.
CREATE MATERIALIZED VIEW IF NOT EXISTS heavyflow.flows_tap TO heavyflow.flows_in AS
SELECT
    TimeReceived, SamplingRate, CAST(ExporterAddress, 'IPv6') AS ExporterAddress, ExporterRole, EType, Proto,
    SrcAddr, DstAddr, SrcPort, DstPort, SrcAS, DstAS,
    SrcNetName, DstNetName, SrcNetRole, DstNetRole, Bytes, Packets, FlowDirection
FROM default.flows;
