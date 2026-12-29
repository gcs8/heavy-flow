-- Zone to zone totals for one month: --param_month=2026-01-01
-- Only what the exporters saw, not all traffic: see docs/how-it-works.md.
SELECT
    src_zone, dst_zone, any(scope) AS scope,
    formatReadableSize(sum(bytes)) AS seen_total,
    round(sum(bytes) * 8 / dateDiff('second', {month:Date}, {month:Date} + INTERVAL 1 MONTH) / 1e6, 1) AS seen_avg_mbit_s,
    sum(records) AS records
FROM heavyflow.zone_hourly
WHERE counted AND hour >= {month:Date} AND hour < {month:Date} + INTERVAL 1 MONTH
GROUP BY src_zone, dst_zone
ORDER BY sum(bytes) DESC;
