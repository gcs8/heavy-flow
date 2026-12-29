-- Raw flows with the rollup's own classification, for the API. This prints a CREATE VIEW
-- statement; pipe it back in to apply it:
--
--   (set -o pipefail; hf < sql/classified.sql | hf)        (hf: see docs/external.md)
--
-- The rules are not written here. They are read from heavyflow.flows_in on the server, so the
-- view follows the rollup exactly, including a changed trust_gateway. Run it again after every
-- change to flows_in. dev/view.sql compares the two on data. The view stores nothing.
--
-- Columns are named like endpoint_hourly, except that internet addresses are kept.
--
-- Each rule is one nested SELECT. Written as one long SELECT, every rule would repeat the text of
-- the rules it uses, and ClickHouse needed 30 seconds just to analyse a query with many hosts.
SELECT 'CREATE OR REPLACE VIEW heavyflow.flows_classified AS
SELECT
    TimeReceived,
    CAST(ExporterAddress, \'IPv6\') AS exporter,
    SrcAddr AS src,
    DstAddr AS dst,
    if(src_zone = \'internet\', SrcAS, 0) AS src_as,
    if(dst_zone = \'internet\', DstAS, 0) AS dst_as,
    src_zone,
    dst_zone,
    toUInt8(Proto) AS proto,
    service_port,
    service_side,
    multiIf(service_side = \'source\', DstPort, service_side = \'destination\', SrcPort, 0) AS client_port,
    counted,
    Bytes * SamplingRate AS bytes,
    Packets * SamplingRate AS packets,
    toUInt64(1) AS records,
    SamplingRate AS max_rate
FROM '
    || arrayStringConcat(arrayMap(x -> '(SELECT *, ' || x.2 || ' FROM\n', arrayReverseSort(groupArray((position, rule)))))
    || 'default.flows' || repeat(')', count())
FROM
(
    SELECT position, 'CAST((' || default_expression || '), \'' || replaceAll(type, '\'', '\\\'') || '\') AS ' || name AS rule
    FROM system.columns
    WHERE database = 'heavyflow' AND table = 'flows_in' AND default_kind = 'MATERIALIZED'
)
HAVING throwIf(count() = 0, 'heavyflow.flows_in is not installed: run sql/rollup.sql first') = 0
FORMAT TSVRaw;
