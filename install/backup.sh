#!/bin/bash
# Nightly copy of the hourly history. Restore: docs/compose.md.
# Raw flows are not in it. Good backups are named by their UTC time.
set -euo pipefail
umask 077
cd /backup
exec 9>.lock
flock -n 9
export CLICKHOUSE_PASSWORD
CLICKHOUSE_PASSWORD=$(</bootstrap/password)
[[ $1 =~ ^20[0-9]{6}T[0-9]{6}Z$ && $2 =~ ^[0-9]+$ && $3 =~ ^[0-9]+$ ]]
declare -A kept_days=([endpoint_hourly]="$2" [zone_hourly]="$3" [exporter_hourly]="$3")
work=$(mktemp -d "/backup/.partial-$1/check.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
ch() { clickhouse client --host clickhouse --readonly 1 "$@"; }

name=$1 tmp=.partial-$1
last=$(find . -maxdepth 1 -type d -name '20*Z' ! -exec test -e '{}/safety' \; -printf '%f\n' | sort | tail -n 1)
end=$(ch -q "SELECT toStartOfHour(now('UTC') - INTERVAL 15 MINUTE, 'UTC')")    # whole hours, with time for late flows
find . -maxdepth 1 -type d -name '.partial-20*Z' -mmin +120 -exec rm -r {} +    # of a run that was killed
test -s "$tmp/settings.db"
ch -q "SELECT create_table_query || ';' FROM system.tables WHERE database = 'heavyflow' ORDER BY name FORMAT TSVRaw" > "$tmp/schema.sql"
grep -q trust_hypervisors "$tmp/schema.sql"
for t in "${!kept_days[@]}"; do
    where="hour < toDateTime('$end', 'UTC')"
    ch -q "SELECT * FROM heavyflow.$t WHERE $where FORMAT Native" | gzip > "$tmp/$t.native.gz"
    # Rows merge in the background, so compare what they add up to: records per UTC day.
    extra=
    if [[ $t == zone_hourly ]]; then extra=", uniqExact(hour), sumIf(bytes, counted)"; fi
    days="SELECT '$t', toUInt32(intDiv(toUnixTimestamp(hour), 86400)) AS day, sum(records)$extra FROM"
    ch -q "$days heavyflow.$t WHERE $where GROUP BY day ORDER BY day" > "$work/stored"
    # Keep the gzip integrity check, but avoid buffering Native input from a pipe.
    gzip -t "$tmp/$t.native.gz"
    if [[ -s $work/stored ]]; then
        # Prefer killing this verifier, never its supervising worker, under pressure.
        ( printf '1000\n' > /proc/self/oom_score_adj
          exec clickhouse local --max_threads 1 --max_memory_usage 128000000 --max_block_size 8192 --path "$work/$t" --param_copy="$PWD/$tmp/$t.native.gz" \
            -q "$days file({copy:String}, Native) GROUP BY day ORDER BY day" ) > "$work/written"
    else
        # Native encodes an empty result as zero bytes, without a schema.
        gzip -dc "$tmp/$t.native.gz" | cmp - /dev/null
        : > "$work/written"
    fi
    if ! cmp "$work/stored" "$work/written"; then
        echo "$t: the copy differs from the table" >&2
        exit 1
    fi
    # Keep the three-column daily counts compatible with existing restores.
    cut -f1-3 "$work/stored" >> "$tmp/days.tsv"
    if [[ $t == zone_hourly ]]; then
        awk 'BEGIN {OFS="\t"} {print "history",$4,$5}' "$work/stored" >> "$tmp/days.tsv"
    fi
done

# A day with fewer records than in the last good backup lost history, unless it is old enough to
# expire. Then set this copy aside, delete no good one and fail, every night, until someone has
# looked. If the loss is accepted, move the older backups away by hand.
if [[ ${4:-} != safety && -n $last ]]; then
    lost=$(for t in "${!kept_days[@]}"; do
        awk -v t="$t" -v from=$(($(date +%s) / 86400 - kept_days[$t])) '
            $1 != t { next }
            FILENAME == ARGV[1] { now[$2] = $3; next }
            $2 > from && $3 > now[$2] + 0 { print t, "day", $2, "had", $3, "records, now", now[$2] + 0 }' "$tmp/days.tsv" "$last/days.tsv"
    done)
    if [[ -n $lost ]]; then
        [[ ! -d suspect ]] || rm -r suspect
        mv "$tmp" suspect
        printf 'history is missing since %s. No good backup deleted, this copy is in suspect/\n%s\n' "$last" "$lost" >&2
        exit 1
    fi
fi
# The worker checksums and publishes the whole directory before pruning.
