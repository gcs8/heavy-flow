-- Internal hosts by traffic for one day: --param_day=2026-01-02
-- Only what the exporters saw, not all traffic: see docs/how-it-works.md.
SELECT
    host,
    formatReadableSize(sum(tx)) AS seen_sent,
    formatReadableSize(sum(rx)) AS seen_received,
    -- Only sampled records carry an error. Unsampled ones are exact.
    sumIf(records, max_rate > 1) AS sampled_records,
    -- 95% error of the packet estimate for the sampled part. Bytes are a little less certain.
    if(sampled_records = 0, 0, round(196 / sqrt(sampled_records), 1)) AS sampled_error_percent
FROM
(
    SELECT src AS host, bytes AS tx, 0 AS rx, records, max_rate FROM heavyflow.endpoint_hourly
    WHERE counted AND hour >= {day:Date} AND hour < {day:Date} + 1
    UNION ALL
    -- A host talking to itself is in both halves; count its records once.
    SELECT dst, 0, bytes, if(src = dst, 0, records), max_rate FROM heavyflow.endpoint_hourly
    WHERE counted AND hour >= {day:Date} AND hour < {day:Date} + 1
)
WHERE host != toIPv6('::')
GROUP BY host
ORDER BY sum(tx) + sum(rx) DESC
LIMIT 20;
