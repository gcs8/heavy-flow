-- Does heavyflow.flows_classified follow the same rules as the rollup, and does
-- heavyflow.flows_counted match its counted rows? No output means they agree.
-- For the hours from --param_from up to --param_to, both in UTC.
WITH
    a AS (SELECT hour, exporter, if(src_zone = 'internet', toIPv6('::'), src) AS s, if(dst_zone = 'internet', toIPv6('::'), dst) AS d, src_as, dst_as,
            src_zone, dst_zone, proto, service_port, service_side, counted,
            sum(bytes) AS b, sum(packets) AS p, sum(records) AS r, max(max_rate) AS m
        FROM (SELECT toStartOfHour(TimeReceived, 'UTC') AS hour, * FROM heavyflow.flows_classified
            WHERE TimeReceived >= {from:DateTime('UTC')} AND TimeReceived < {to:DateTime('UTC')}) GROUP BY ALL),
    e AS (SELECT hour, exporter, src AS s, dst AS d, src_as, dst_as, src_zone, dst_zone, proto, service_port, service_side, counted,
            sum(bytes) AS b, sum(packets) AS p, sum(records) AS r, max(max_rate) AS m
        FROM heavyflow.endpoint_hourly WHERE hour >= {from:DateTime('UTC')} AND hour < {to:DateTime('UTC')} GROUP BY ALL)
SELECT 'only in the view', * FROM (SELECT * FROM a EXCEPT SELECT * FROM e) LIMIT 10
UNION ALL
SELECT 'only in the rollup', * FROM (SELECT * FROM e EXCEPT SELECT * FROM a) LIMIT 10;

WITH
    v AS (SELECT TimeReceived, exporter, src, dst, src_as, dst_as, src_zone, dst_zone, proto, service_port, service_side, client_port, counted, bytes, packets, records, max_rate, count() AS n
        FROM heavyflow.flows_classified WHERE counted AND TimeReceived >= {from:DateTime('UTC')} AND TimeReceived < {to:DateTime('UTC')} GROUP BY ALL),
    t AS (SELECT TimeReceived, exporter, src, dst, src_as, dst_as, src_zone, dst_zone, proto, service_port, service_side, client_port, counted, bytes, packets, records, max_rate, count() AS n
        FROM heavyflow.flows_counted WHERE TimeReceived >= {from:DateTime('UTC')} AND TimeReceived < {to:DateTime('UTC')} GROUP BY ALL)
SELECT 'only in flows_classified', * FROM (SELECT * FROM v EXCEPT SELECT * FROM t) LIMIT 10
UNION ALL
SELECT 'only in flows_counted', * FROM (SELECT * FROM t EXCEPT SELECT * FROM v) LIMIT 10;
