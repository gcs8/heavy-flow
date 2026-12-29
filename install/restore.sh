#!/bin/bash
# Check all three copies before the worker changes retention or replaces any hours.
set -euo pipefail
cd /backup
exec 9>.lock
flock -n 9
[[ ${1:-} =~ ^20[0-9]{6}T[0-9]{6}Z$ ]] || { echo 'Pass a backup name' >&2; exit 1; }
cd "$1"
export CLICKHOUSE_PASSWORD
CLICKHOUSE_PASSWORD=$(</bootstrap/password)
ch() { clickhouse client --host clickhouse -q "$1"; }
tables=(endpoint_hourly zone_hourly exporter_hourly)
[[ $2 == stage || $2 == import ]] && [[ $3 =~ ^[0-9]+$ && $4 =~ ^[0-9]+$ ]] || exit 1
declare -A keep=([endpoint_hourly]="$3" [zone_hourly]="$4" [exporter_hourly]="$4")
for t in "${tables[@]}"; do
    copy=heavyflow.restore_$t
    days="SELECT '$t', toUInt32(intDiv(toUnixTimestamp(hour), 86400)) AS day, sum(records) FROM"
    if [[ $2 == stage ]]; then
        ch "DROP TABLE IF EXISTS $copy SYNC"
        ch "CREATE TABLE $copy AS heavyflow.$t"
        ch "ALTER TABLE $copy REMOVE TTL"
        if grep -q "^$t" days.tsv; then
            gzip -dc "$t.native.gz" | ch "INSERT INTO $copy SETTINGS insert_deduplicate=0, deduplicate_insert='disable' FORMAT Native"
            ch "$days $copy GROUP BY day ORDER BY day" | diff - <(grep "^$t" days.tsv)
        else
            gzip -dc "$t.native.gz" | cmp - /dev/null
        fi
        continue
    fi
    # Keep newer traffic. Only complete days inside retention can be compared:
    # ClickHouse may expire older parts as soon as the insert finishes.
    hours="hour IN (SELECT DISTINCT hour FROM $copy)"
    ch "ALTER TABLE heavyflow.$t DELETE WHERE $hours SETTINGS mutations_sync=2"
    ch "INSERT INTO heavyflow.$t SELECT * FROM $copy SETTINGS insert_deduplicate=0, deduplicate_insert_select='disable', deduplicate_insert='disable'"
    cutoff=$(($(date +%s) / 86400 - keep[$t]))
    ch "$days heavyflow.$t WHERE $hours GROUP BY day HAVING day > $cutoff ORDER BY day" |
        diff - <(awk -v t="$t" -v d="$cutoff" '$1 == t && $2 > d' days.tsv)
    echo "$t restored and checked"
done
