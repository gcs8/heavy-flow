-- One host, by month and service, for the last year: --param_host=::ffff:10.200.0.10
-- Only what the exporters saw, not all traffic: see docs/how-it-works.md.
SELECT
    toStartOfMonth(hour) AS month,
    proto,
    service_port,
    formatReadableSize(sum(tx)) AS seen_sent,
    formatReadableSize(sum(rx)) AS seen_received,
    sum(n) AS records
FROM
(
    SELECT hour, proto, service_port, bytes AS tx, 0 AS rx, records AS n FROM heavyflow.endpoint_hourly
    WHERE counted AND src = {host:IPv6} AND hour >= now() - INTERVAL 1 YEAR
    UNION ALL
    -- A host talking to itself is in both halves; count its records once.
    SELECT hour, proto, service_port, 0, bytes, if(src = dst, 0, records) FROM heavyflow.endpoint_hourly
    WHERE counted AND dst = {host:IPv6} AND hour >= now() - INTERVAL 1 YEAR
)
GROUP BY month, proto, service_port
ORDER BY month, sum(tx) + sum(rx) DESC
LIMIT 5 BY month;
