-- Minimal ClickHouse flow table for local tests and benchmarks.
-- Holds only the columns that Heavy Flow's SQL and test generators read or write.
-- In production, Akvorado creates default.flows.
SET allow_suspicious_low_cardinality_types = 1;

CREATE TABLE default.flows
(
    TimeReceived DateTime,
    SamplingRate UInt64,
    ExporterAddress LowCardinality(IPv6),
    ExporterName LowCardinality(String),
    ExporterGroup LowCardinality(String),
    ExporterRole LowCardinality(String),
    ExporterSite LowCardinality(String),
    SrcAddr IPv6,
    DstAddr IPv6,
    SrcNetMask UInt8,
    DstNetMask UInt8,
    SrcAS UInt32,
    DstAS UInt32,
    SrcNetName LowCardinality(String),
    DstNetName LowCardinality(String),
    SrcNetRole LowCardinality(String),
    DstNetRole LowCardinality(String),
    SrcCountry FixedString(2),
    DstCountry FixedString(2),
    InIfName LowCardinality(String),
    OutIfName LowCardinality(String),
    InIfDescription LowCardinality(String),
    OutIfDescription LowCardinality(String),
    InIfSpeed UInt32,
    OutIfSpeed UInt32,
    InIfBoundary LowCardinality(String),
    OutIfBoundary LowCardinality(String),
    EType UInt32,
    Proto UInt32,
    SrcPort UInt16,
    DstPort UInt16,
    Bytes UInt64,
    Packets UInt64,
    FlowDirection Enum8('undefined' = 0, 'ingress' = 1, 'egress' = 2)
)
ENGINE = MergeTree
PARTITION BY toDate(TimeReceived)
ORDER BY (TimeReceived, ExporterAddress)
SETTINGS non_replicated_deduplication_window = 1000, ttl_only_drop_parts = 1;

CREATE TABLE default.flows_test_raw AS default.flows
ENGINE = Null;

CREATE MATERIALIZED VIEW default.flows_test_raw_consumer TO default.flows AS
SELECT * FROM default.flows_test_raw;
