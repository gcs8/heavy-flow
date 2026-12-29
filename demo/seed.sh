#!/bin/bash
# Sourced by the ClickHouse image on an empty tmpfs. Keep its shell settings local.
(
    set -euo pipefail
    ch() { clickhouse client --max_threads=1 --max_insert_threads=1 "$@"; }
    ch < /flows.sql
    ch < /schema/rollup.sql
    ch < /schema/classified.sql | ch
    ch -q "
        CREATE DICTIONARY default.asns (asn UInt64, name String) PRIMARY KEY asn
        SOURCE(CLICKHOUSE(QUERY 'SELECT * FROM values(\'asn UInt64, name String\',
            (64512, \'Kite Video\'), (64513, \'Pond Hosting\'), (64514, \'Paper Cloud\'))'))
        LIFETIME(0) LAYOUT(HASHED());
        CREATE USER heavyflow_reader IDENTIFIED WITH no_password SETTINGS readonly=2, max_threads=1;
        GRANT SELECT ON heavyflow.* TO heavyflow_reader;
        GRANT SELECT ON default.flows TO heavyflow_reader;
        GRANT dictGet ON default.asns TO heavyflow_reader;
        ALTER TABLE default.flows MODIFY TTL TimeReceived + INTERVAL 8 DAY;
        DETACH TABLE heavyflow.flows_counted_mv SYNC;"
    # As in tests/benchmark.py, keep only totals for the older hours.
    now=$(date +%s)
    ch --param_now="$now" --param_db=heavyflow --param_table=flows_in --param_first=193 --param_hours=8568 < /traffic.sql
    ch -q 'ATTACH TABLE heavyflow.flows_counted_mv'
    ch --param_now="$now" --param_db=default --param_table=flows --param_first=0 --param_hours=193 < /traffic.sql
)
