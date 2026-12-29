-- Is the rollup installed, and does a flow reach every table? Prints "ok" or fails.
-- Sends two 1-byte flows from the test address 192.0.2.254 through default.flows (one
-- uncounted and one counted), checks every table, then deletes them.
SELECT throwIf(count() != 10, 'Expected 10 objects in the heavyflow database') FROM system.tables
WHERE database = 'heavyflow' AND name IN ('flows_in', 'flows_tap', 'endpoint_hourly', 'endpoint_hourly_mv',
    'zone_hourly', 'zone_hourly_mv', 'exporter_hourly', 'exporter_hourly_mv', 'flows_counted', 'flows_counted_mv') FORMAT Null;
SELECT throwIf(count() != 1, 'Deduplication in views is off: ClickHouse 26.2 or newer defaults are needed') FROM system.settings
WHERE name = 'deduplicate_blocks_in_dependent_materialized_views' AND value = '1' FORMAT Null;

CREATE TEMPORARY TABLE smoke_before AS
SELECT
    now() AS at,
    toStartOfHour(at, 'UTC') AS h,
    (SELECT count() FROM default.flows WHERE ExporterAddress = toIPv6('192.0.2.254') AND TimeReceived = at) AS flows,
    (SELECT sum(records) FROM heavyflow.endpoint_hourly WHERE exporter = toIPv6('192.0.2.254') AND hour = h) AS endpoint,
    (SELECT sum(records) FROM heavyflow.zone_hourly WHERE exporter = toIPv6('192.0.2.254') AND hour = h) AS zone,
    (SELECT sum(records) FROM heavyflow.exporter_hourly WHERE exporter = toIPv6('192.0.2.254') AND hour = h) AS exporter,
    (SELECT count() FROM heavyflow.flows_counted WHERE exporter = toIPv6('192.0.2.254') AND TimeReceived = at) AS counted;

INSERT INTO default.flows (TimeReceived, SamplingRate, ExporterAddress, ExporterName, ExporterRole, SrcAddr, DstAddr, EType, Proto, SrcPort, DstPort, Bytes, Packets)
SELECT at, 1, toIPv6('192.0.2.254'), 'rollup-test', role, toIPv6('192.0.2.254'), toIPv6('192.0.2.253'), 2048, 17, 49152 + rand() % 16384, 9, 1, 1
FROM smoke_before ARRAY JOIN ['test', 'switch'] AS role;

SELECT
    throwIf((SELECT count() FROM default.flows WHERE ExporterAddress = toIPv6('192.0.2.254') AND TimeReceived = at) != flows + 2, 'The test flows are not in default.flows'),
    throwIf((SELECT sum(records) FROM heavyflow.endpoint_hourly WHERE exporter = toIPv6('192.0.2.254') AND hour = h) != endpoint + 2, 'The test flows are not in endpoint_hourly'),
    throwIf((SELECT sum(records) FROM heavyflow.zone_hourly WHERE exporter = toIPv6('192.0.2.254') AND hour = h) != zone + 2, 'The test flows are not in zone_hourly'),
    throwIf((SELECT sum(records) FROM heavyflow.exporter_hourly WHERE exporter = toIPv6('192.0.2.254') AND hour = h) != exporter + 2, 'The test flows are not in exporter_hourly'),
    throwIf((SELECT count() FROM heavyflow.flows_counted WHERE exporter = toIPv6('192.0.2.254') AND TimeReceived = at) != counted + 1, 'flows_counted must get only the counted test flow')
FROM smoke_before
FORMAT Null;

ALTER TABLE default.flows DELETE WHERE ExporterAddress = toIPv6('192.0.2.254') AND TimeReceived >= now() - INTERVAL 1 HOUR SETTINGS mutations_sync = 2;
ALTER TABLE heavyflow.endpoint_hourly DELETE WHERE exporter = toIPv6('192.0.2.254') AND hour >= toStartOfHour(now(), 'UTC') - INTERVAL 1 HOUR SETTINGS mutations_sync = 2;
ALTER TABLE heavyflow.zone_hourly DELETE WHERE exporter = toIPv6('192.0.2.254') AND hour >= toStartOfHour(now(), 'UTC') - INTERVAL 1 HOUR SETTINGS mutations_sync = 2;
ALTER TABLE heavyflow.exporter_hourly DELETE WHERE exporter = toIPv6('192.0.2.254') AND hour >= toStartOfHour(now(), 'UTC') - INTERVAL 1 HOUR SETTINGS mutations_sync = 2;
ALTER TABLE heavyflow.flows_counted DELETE WHERE exporter = toIPv6('192.0.2.254') AND TimeReceived >= now() - INTERVAL 1 HOUR SETTINGS mutations_sync = 2;
SELECT 'ok';
