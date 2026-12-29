-- Did each exporter send flows on one UTC day? --param_day=2026-01-02
-- A silent hour means no data, which is not the same as no traffic. An exporter
-- that never sent a flow is not listed. The hour still running is not judged.
SELECT
    exporter,
    sumIf(records, toDate(hour) = {day:Date}) AS records_that_day,
    minOrNullIf(first_flow, toDate(hour) = {day:Date}) AS first_that_day,
    maxOrNullIf(last_flow, toDate(hour) = {day:Date}) AS last_that_day,
    arrayFilter(h -> NOT has(groupUniqArrayIf(toHour(hour), toDate(hour) = {day:Date}), h),
        range(toUInt8(greatest(0, least(24, dateDiff('hour', toDateTime({day:Date}, 'UTC'), now('UTC'))))))) AS silent_hours,
    max(last_flow) AS last_seen
FROM heavyflow.exporter_hourly
GROUP BY exporter
ORDER BY exporter;
