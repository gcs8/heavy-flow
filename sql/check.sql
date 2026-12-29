-- Compare raw flows with the rollup tables and flows_counted, per hour and exporter. No output means
-- they agree. Use closed hours that raw still holds in full. Needs the raw view for the API,
-- which classifies raw flows by the same rules, to compare what is counted as well.
--
--   hf --param_from='2026-01-02 00:00:00' --param_to='2026-01-03 00:00:00' < sql/check.sql        (hf: see docs/external.md)
--
-- This finds gaps and partial inserts. It cannot find a batch that was stored
-- twice, because raw and rollups then grow together.
SELECT
    hour, exporter,
    sumIf(b, t = 'raw') AS raw_bytes, sumIf(b, t = 'endpoint') AS endpoint_bytes, sumIf(b, t = 'zone') AS zone_bytes,
    sumIf(p, t = 'raw') AS raw_packets, sumIf(p, t = 'endpoint') AS endpoint_packets, sumIf(p, t = 'zone') AS zone_packets,
    sumIf(r, t = 'raw') AS raw_records, sumIf(r, t = 'endpoint') AS endpoint_records, sumIf(r, t = 'zone') AS zone_records,
    sumIf(r, t = 'exporter') AS exporter_records,
    sumIf(c, t = 'raw') AS raw_counted, sumIf(c, t = 'endpoint') AS endpoint_counted, sumIf(c, t = 'zone') AS zone_counted,
    sumIf(c, t = 'counted') AS counted_bytes,
    sumIf(cp, t = 'raw') AS raw_counted_packets, sumIf(cp, t = 'counted') AS counted_packets,
    sumIf(cr, t = 'raw') AS raw_counted_records, sumIf(cr, t = 'counted') AS counted_records
FROM
(
    SELECT 'raw' AS t, toStartOfHour(TimeReceived, 'UTC') AS hour, exporter,
        sum(bytes) AS b, sum(packets) AS p, count() AS r, sumIf(bytes, counted) AS c, sumIf(packets, counted) AS cp, countIf(counted) AS cr
    FROM heavyflow.flows_classified WHERE TimeReceived >= {from:DateTime('UTC')} AND TimeReceived < {to:DateTime('UTC')} GROUP BY hour, exporter
    UNION ALL
    SELECT 'endpoint', hour, exporter, sum(bytes), sum(packets), sum(records), sumIf(bytes, counted), 0, 0
    FROM heavyflow.endpoint_hourly WHERE hour >= {from:DateTime('UTC')} AND hour < {to:DateTime('UTC')} GROUP BY hour, exporter
    UNION ALL
    SELECT 'zone', hour, exporter, sum(bytes), sum(packets), sum(records), sumIf(bytes, counted), 0, 0
    FROM heavyflow.zone_hourly WHERE hour >= {from:DateTime('UTC')} AND hour < {to:DateTime('UTC')} GROUP BY hour, exporter
    UNION ALL
    SELECT 'exporter', hour, exporter, 0, 0, sum(records), 0, 0, 0
    FROM heavyflow.exporter_hourly WHERE hour >= {from:DateTime('UTC')} AND hour < {to:DateTime('UTC')} GROUP BY hour, exporter
    UNION ALL
    SELECT 'counted', toStartOfHour(TimeReceived, 'UTC') AS hour, exporter, 0, 0, 0, sum(bytes), sum(packets), count()
    FROM heavyflow.flows_counted WHERE TimeReceived >= {from:DateTime('UTC')} AND TimeReceived < {to:DateTime('UTC')} GROUP BY hour, exporter
)
GROUP BY hour, exporter
HAVING raw_bytes != endpoint_bytes OR raw_bytes != zone_bytes OR raw_packets != endpoint_packets OR raw_packets != zone_packets
    OR raw_records != endpoint_records OR raw_records != zone_records OR raw_records != exporter_records
    OR raw_counted != endpoint_counted OR raw_counted != zone_counted OR raw_counted != counted_bytes
    OR raw_counted_packets != counted_packets OR raw_counted_records != counted_records
ORDER BY hour, exporter;
