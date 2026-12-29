-- Rebuild all four tables from raw flows, for whole hours that raw still holds in full.
-- Use it to backfill after install, after a gap in heavyflow.flows_tap, or when
-- sql/check.sql reports a difference. Safe to run again.
--
--   hf --param_from='2026-01-02 00:00:00' --param_to='2026-01-03 00:00:00' < sql/repair.sql        (hf: see docs/external.md)
--
-- Times are whole UTC hours, [from, to), and the last one must have ended 15 minutes ago: a
-- late flow that arrives while this runs is counted twice. Anything else is refused before
-- the first delete. After an outage, also wait until Akvorado has caught up.

SELECT throwIf(
    toStartOfHour({from:DateTime('UTC')}, 'UTC') != {from:DateTime('UTC')} OR toStartOfHour({to:DateTime('UTC')}, 'UTC') != {to:DateTime('UTC')}
        OR {from:DateTime('UTC')} >= {to:DateTime('UTC')} OR {to:DateTime('UTC')} > now('UTC') - INTERVAL 15 MINUTE,
    'Nothing was changed: from and to must be whole UTC hours, from before to, and to at least 15 minutes ago') FORMAT Null;
SELECT throwIf(count() = 0, 'Nothing was changed: this rollup has no flow direction yet, update heavyflow.flows_in from sql/rollup.sql first') FROM system.columns
WHERE database = 'heavyflow' AND table = 'flows_in' AND name = 'FlowDirection' FORMAT Null;
-- Raw flows are kept for days, the rollups for years. What raw no longer holds could not be rebuilt. Raw
-- expires from the oldest flow on, so it must reach as far back, and as far on, as the rollup saw flows.
SELECT throwIf(count() > 0, 'Nothing was changed: raw flows no longer hold all of these hours, so a repair would lose history')
FROM
(
    SELECT hour, exporter, min(a) AS first, max(z) AS last
    FROM
    (
        SELECT hour, exporter, first_flow AS a, last_flow AS z FROM heavyflow.exporter_hourly WHERE hour >= {from:DateTime('UTC')} AND hour < {to:DateTime('UTC')}
        UNION ALL
        -- Without its row above, any raw flow of the hour has to do.
        SELECT DISTINCT hour, exporter, hour + INTERVAL 1 HOUR AS a, hour AS z FROM heavyflow.endpoint_hourly WHERE hour >= {from:DateTime('UTC')} AND hour < {to:DateTime('UTC')}
        UNION ALL
        SELECT DISTINCT hour, exporter, hour + INTERVAL 1 HOUR AS a, hour AS z FROM heavyflow.zone_hourly WHERE hour >= {from:DateTime('UTC')} AND hour < {to:DateTime('UTC')}
        UNION ALL
        SELECT toStartOfHour(TimeReceived, 'UTC') AS hour, exporter, min(TimeReceived) AS a, max(TimeReceived) AS z
        FROM heavyflow.flows_counted WHERE TimeReceived >= {from:DateTime('UTC')} AND TimeReceived < {to:DateTime('UTC')} GROUP BY hour, exporter
    )
    GROUP BY hour, exporter
) AS rollup
LEFT JOIN
(
    SELECT toStartOfHour(TimeReceived, 'UTC') AS hour, CAST(ExporterAddress, 'IPv6') AS exporter, count() AS held, min(TimeReceived) AS first, max(TimeReceived) AS last
    FROM default.flows WHERE TimeReceived >= {from:DateTime('UTC')} AND TimeReceived < {to:DateTime('UTC')} GROUP BY hour, exporter
) AS raw USING (hour, exporter)
WHERE raw.held = 0 OR raw.first > rollup.first OR raw.last < rollup.last FORMAT Null;

ALTER TABLE heavyflow.endpoint_hourly DELETE WHERE hour >= {from:DateTime('UTC')} AND hour < {to:DateTime('UTC')} SETTINGS mutations_sync = 2;
ALTER TABLE heavyflow.zone_hourly DELETE WHERE hour >= {from:DateTime('UTC')} AND hour < {to:DateTime('UTC')} SETTINGS mutations_sync = 2;
ALTER TABLE heavyflow.exporter_hourly DELETE WHERE hour >= {from:DateTime('UTC')} AND hour < {to:DateTime('UTC')} SETTINGS mutations_sync = 2;
ALTER TABLE heavyflow.flows_counted DELETE WHERE TimeReceived >= {from:DateTime('UTC')} AND TimeReceived < {to:DateTime('UTC')} SETTINGS mutations_sync = 2;

-- Deduplication must be off here. It remembers blocks that were deleted above
-- and would silently drop them.
INSERT INTO heavyflow.flows_in (
    TimeReceived, SamplingRate, ExporterAddress, ExporterRole, EType, Proto,
    SrcAddr, DstAddr, SrcPort, DstPort, SrcAS, DstAS,
    SrcNetName, DstNetName, SrcNetRole, DstNetRole, Bytes, Packets, FlowDirection)
SELECT
    TimeReceived, SamplingRate, ExporterAddress, ExporterRole, EType, Proto,
    SrcAddr, DstAddr, SrcPort, DstPort, SrcAS, DstAS,
    SrcNetName, DstNetName, SrcNetRole, DstNetRole, Bytes, Packets, FlowDirection
FROM default.flows
WHERE TimeReceived >= {from:DateTime('UTC')} AND TimeReceived < {to:DateTime('UTC')}
SETTINGS deduplicate_insert = 'disable', deduplicate_insert_select = 'disable', insert_deduplicate = 0;
