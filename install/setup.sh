#!/bin/bash
set -euo pipefail
cd /bootstrap
export CLICKHOUSE_PASSWORD
CLICKHOUSE_PASSWORD=$(<password)
ch() { clickhouse client --host clickhouse "$@"; }

for _ in {1..90}; do
    if [[ $(ch -q 'EXISTS TABLE default.flows') == 1 ]]; then break; fi
    sleep 2
done
[[ $(ch -q 'EXISTS TABLE default.flows') == 1 ]] || { echo 'Still waiting for Akvorado' >&2; exit 1; }

# Tie the receipt to this install, the reader password and this image's SQL.
version=$({
    sha256sum rollup.sql classified.sql reader.sql reader.sha256
    ch -q "SELECT uuid FROM system.tables WHERE database='default' AND name='flows'"
} | sha256sum)
if [[ ! -f /backup/.schema || $(</backup/.schema) != "$version" ]]; then
    ch < rollup.sql
    # Never replace a live managed view with the external, unadjusted one.
    if [[ $(ch -q 'EXISTS TABLE heavyflow.flows_classified') == 0 ]]; then
        ch < classified.sql | ch
    fi
    ch --param_password_sha256="$(<reader.sha256)" < reader.sql
    echo 'Installed schema and reader'
else
    echo 'Schema unchanged'
fi
ch -q "SELECT throwIf(count() != 11, 'Incomplete rollup') FROM system.tables WHERE database = 'heavyflow'
    AND name IN ('flows_in','flows_tap','flows_classified','flows_counted','flows_counted_mv',
    'endpoint_hourly','zone_hourly','exporter_hourly','endpoint_hourly_mv','zone_hourly_mv','exporter_hourly_mv') FORMAT Null"
CLICKHOUSE_PASSWORD=$(</reader/password) ch --user heavyflow_reader -q "SELECT * FROM heavyflow.flows_classified LIMIT 0"
cd /app
printf '%s\n' "$version" | python -c 'import sys; from pathlib import Path; from app.collector import replace; replace(Path("/backup/.schema"), sys.stdin.buffer.read())'
