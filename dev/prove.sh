#!/usr/bin/env bash
# Build the rollups on a throwaway ClickHouse, fill them with synthetic flows and
# check them. Exits non-zero when a check fails.
#
#   CLICKHOUSE=/path/to/clickhouse dev/prove.sh
#
# DAYS=2       synthetic days to generate (30 for the numbers in docs/how-it-works.md)
# SWITCH=1300000 GATEWAY=2000000 PEERS=40000    flows per day, see dev/synth.sql
# YEAR=0       1 copies the generated days 11 times into the past, for the year query (use DAYS=30)
# WORK=...     data directory, must not exist yet; removed at the end unless KEEP=1
set -euo pipefail
cd "$(dirname "$0")/.."
: "${CLICKHOUSE:?set it to a ClickHouse 26.8 binary}"
CLICKHOUSE=$(realpath "$CLICKHOUSE")
DAYS=${DAYS:-2} SWITCH=${SWITCH:-1300000} GATEWAY=${GATEWAY:-2000000} PEERS=${PEERS:-40000} YEAR=${YEAR:-0} KEEP=${KEEP:-0}
WORK=${WORK:-${RUNNER_TEMP:-${TMPDIR:-/tmp}}/heavy-flow-prove.$$}

# Default client settings, as in production. Only the test flow schema turns on
# allow_suspicious_low_cardinality_types, matching Akvorado's ExporterAddress type.
ch() { "$CLICKHOUSE" client --port 19000 "$@"; }
# Commands in docs/external.md are run as written there.
clickhouse-client() { ch "$@"; }
doc() { awk -v h="$1" '/^###? / { on = ($0 == "## " h || $0 == "### " h) } /^```/ { code = !code; next } on && code' docs/external.md | grep . || { echo "exit 1"; fail "no commands under '$1' in docs/external.md"; }; }  # eval "$(doc ...)" then stops too
say() { printf '\n== %s\n' "$*"; }
fail() { echo "FAILED: $*" >&2; exit 1; }
same() { [[ $2 == "$3" ]] || fail "$1"$'\n'"got:"$'\n'"$2"$'\n'"expected:"$'\n'"$3"; }
ROLLUPS="heavyflow.endpoint_hourly heavyflow.zone_hourly heavyflow.exporter_hourly"
counts() { ch -q "SELECT (SELECT count() FROM default.flows), (SELECT sum(records) FROM heavyflow.endpoint_hourly), (SELECT sum(records) FROM heavyflow.zone_hourly), (SELECT sum(records) FROM heavyflow.exporter_hourly), (SELECT count() FROM heavyflow.flows_counted)"; }
empty_tables() { for t in default.flows $ROLLUPS heavyflow.flows_counted; do ch -q "TRUNCATE TABLE $t"; done; }
merge() { for t in $ROLLUPS heavyflow.flows_counted; do ch -q "OPTIMIZE TABLE $t FINAL"; done; }
# The API's raw view and flows_counted must classify every flow like the rollup did.
same_rules() { local out; out=$(ch --param_from="$1" --param_to="$2" --queries-file dev/view.sql); [[ -z $out ]] || { echo "$out"; fail "heavyflow.flows_classified or flows_counted differs from the rollup"; }; }
check() { local out; out=$(hf --param_from="$from" --param_to="$to" < sql/check.sql); [[ -z $out ]] || { echo "$out" | head; fail "$1"; }; }

mkdir "$WORK"
cleanup() {
    local rc=$?
    trap - EXIT INT TERM
    [[ -z ${server:-} ]] || { kill "$server"; wait "$server"; } 2>/dev/null || true
    [[ $rc == 0 ]] || grep -E "<(Error|Fatal)>" "$WORK/server.log" | tail -n 5 | cut -c 1-300 >&2 || true
    [[ $KEEP == 1 ]] || rm -rf "$WORK"
    exit $rc
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
cp dev/clickhouse.xml "$WORK/"
! ch -q "SELECT 1" >/dev/null 2>&1 || fail "something already listens on port 19000"
(cd "$WORK" && exec "$CLICKHOUSE" server --config-file=clickhouse.xml >server.log 2>&1) &
server=$!
for _ in {1..60}; do ch -q "SELECT 1" >/dev/null 2>&1 && break; sleep 1; done

say "ClickHouse $(ch -q 'SELECT version()'): install and check as documented"
ch --queries-file dev/flows.sql
eval "$(doc Install)"
eval "$(doc Check)"
eval "$(doc 'Raw view for the API')"
same "the test flow was not cleaned up" "$(counts)" $'0\t0\t0\t0\t0'
[[ $(ch -q "SELECT engine_full FROM system.tables WHERE database = 'heavyflow' AND name = 'flows_counted'") == *"TTL TimeReceived + toIntervalDay(30)"* ]] || fail "flows_counted has no 30-day TTL"
ch -q "SYSTEM STOP TTL MERGES"    # synthetic days may be older than the limits
ch -q "ALTER TABLE heavyflow.flows_counted REMOVE TTL"    # mutations apply TTL even when TTL merges are stopped

# The commands under "Counting a gateway" and "Counting hypervisors", with other times.
start_gateway() { eval "$(doc 'Counting a gateway' | sed "s/2027-02-01 00:00:00/$1/")"; }
stop_gateway() { eval "$(doc 'Stopping gateway counting' | sed "s/2027-02-01 00:00:00/$1/; s/2027-03-01 00:00:00/$2/")"; }
start_hypervisors() { eval "$(doc 'Counting hypervisors' | sed "s/2027-02-01 00:00:00/$1/")"; }
stop_hypervisors() { eval "$(doc 'Stopping hypervisor counting' | sed "s/2027-02-01 00:00:00/$1/; s/2027-03-01 00:00:00/$2/")"; }
rules() { local out; out=$(ch --param_gateway="$1" --param_hypervisors="$2" --queries-file dev/rules.sql); [[ -z $out ]] || { echo "$out"; fail "rules, gateway=$1 hypervisors=$2"; }
    same_rules "$(date -u -d '3 days ago' '+%F %T')" "$(date -u '+%F %T')"; empty_tables; }

# Insert like Akvorado: into its raw table (stores nothing), then flows, then our views.
RAW="TimeReceived, SamplingRate, ExporterAddress, ExporterRole, SrcAddr, DstAddr, SrcNetName, DstNetName, SrcNetRole, DstNetRole, EType, Proto, SrcPort, DstPort, Bytes, Packets"
day=$(date -u -d yesterday +%F)
# Akvorado resends a whole batch until ClickHouse confirms it. batch HOST FIRST_PORT [ROWS] [FILE]
batch() { ch -q "SELECT toStartOfHour(now()), 1, '192.0.2.1', 'switch', '10.200.0.$1', '10.200.0.9', '', '', '', '', 2048, 6, $2 + number, 443, 100, 1 FROM numbers(${3:-1000})" >"${4:-$WORK/batch.tsv}"; }
send() { ch --async_insert "${async:-0}" --wait_for_async_insert 1 -q "INSERT INTO default.flows_test_raw ($RAW) FORMAT TSV" <"${1:-$WORK/batch.tsv}"; }

say "classification rules: switches only, then with the gateway trusted, then with hypervisors too"
# A server with an older list of ports gets the new one as documented.
older=$(sed -n '/^    ranks Array(UInt8) MATERIALIZED/,/DstPort\]),$/p' sql/rollup.sql | sed '/port = 41641/d; $ s/,$//')
ch -q "ALTER TABLE heavyflow.flows_in MODIFY COLUMN $older"
! (rules 0 0) >"$WORK/older" 2>&1 || fail "the older list of ports passed"
grep -q "Tailscale" "$WORK/older" || fail "the older list of ports failed for another reason"
empty_tables
eval "$(doc 'Naming a service port')"
rules 0 0
start_hypervisors '2000-01-01 00:00:00'
rules 0 1
start_gateway '2000-01-01 00:00:00'
rules 1 1
start_hypervisors '2100-01-01 00:00:00'
rules 1 0
echo ok

# flow TIME EXPORTER_ROLE ROLE_OF_C RATE BYTES COUNT [SRC SRC_NET DST DST_NET SPORT DPORT], default from a host in network c to one in b
flow() {
    ch -q "SELECT toDateTime('$day $1', 'UTC'), $4, if('$2' = 'gateway', '192.0.2.1', '192.0.2.2'), '$2', '${7:-10.200.6.5}', '${9:-10.200.1.5}', '${8-c}', '${10-b}',
        if('${8-c}' = 'c', '$3', 'switch'), 'switch', 2048, 6, ${11:-51000}, ${12:-443}, $5, 1, if('$2' = 'hypervisor', 'egress', 'undefined') FROM numbers($6)" |
    ch -q "INSERT INTO default.flows_test_raw ($RAW, FlowDirection) FORMAT TSV"
}

say "start and stop trusting the gateway"
expect() { same "$1" "$(ch -q "SELECT arrayStringConcat(groupArray(x), ' ') FROM (SELECT toString(toHour(hour)) || '=' || if(exporter = toIPv6('192.0.2.1'), 'gateway', 'switch') AS x
    FROM heavyflow.endpoint_hourly WHERE counted GROUP BY hour, exporter ORDER BY hour, exporter)")" "$2"; echo "$1: $2"; }
fix_day() { hf --param_from="$day 10:00:00" --param_to="$day 12:00:00" < sql/repair.sql; }
start_gateway '2100-01-01 00:00:00'
for t in 10:15:00 10:45:00 11:15:00 11:45:00; do for r in switch gateway; do flow $t $r gateway 1 100 1; done; done
expect "never" "10=switch 11=switch"
start_gateway "$day 11:00:00"
expect "start at 11:00, stored rows" "10=switch 11=switch"
fix_day; expect "start at 11:00, repaired" "10=switch 11=gateway"
start_gateway "$day 11:30:00"
fix_day; expect "start at 11:30, hours stay whole" "10=switch 11=switch"
stop_gateway "$day 10:00:00" "$day 11:00:00"
fix_day; expect "stop at 11:00" "10=gateway 11=switch"
stop_gateway "$day 10:00:00" "$day 11:30:00"
fix_day; expect "stop at 11:30, hours stay whole" "10=gateway 11=gateway"

say "repair refuses bad bounds"
rows=$(ch -q "SELECT * FROM heavyflow.endpoint_hourly ORDER BY ALL")
for b in "10:30:00 12:00:00" "10:00:00 11:30:00" "12:00:00 10:00:00" "11:00:00 11:00:00"; do
    ! hf --param_from="$day ${b% *}" --param_to="$day ${b#* }" < sql/repair.sql 2>"$WORK/err" || fail "repair accepted $b"
    grep -q "Nothing was changed" "$WORK/err" || fail "repair failed for another reason: $(cat "$WORK/err")"
    same "a refused repair changed data" "$(ch -q "SELECT * FROM heavyflow.endpoint_hourly ORDER BY ALL")" "$rows"
done
now=$(date -u +'%F %H:00:00')
! hf --param_from="$now" --param_to="$(date -u -d "$now UTC +1 hour" +'%F %H:00:00')" < sql/repair.sql 2>"$WORK/err" || fail "repair accepted the open hour"
grep -q "Nothing was changed" "$WORK/err" || fail "repair failed for another reason: $(cat "$WORK/err")"
twice() { ch -q "INSERT INTO heavyflow.endpoint_hourly SELECT * FROM heavyflow.endpoint_hourly WHERE hour = toDateTime('$day 10:00:00', 'UTC') SETTINGS insert_deduplicate = 0, deduplicate_insert = 'disable', deduplicate_insert_select = 'disable'"; }
twice; fix_day    # a rollup with too much can be repaired
same "a repair of an hour that was stored twice" "$(ch -q "SELECT * FROM heavyflow.endpoint_hourly ORDER BY ALL")" "$rows"
# Raw expires from the oldest flow on: first a part of the hour, then all of it.
first=$(ch -q "SELECT min(TimeReceived) FROM default.flows WHERE TimeReceived >= toDateTime('$day 10:00:00', 'UTC')")
for gone in "TimeReceived <= '$first'" "toStartOfHour(TimeReceived, 'UTC') = toDateTime('$day 10:00:00', 'UTC')"; do
    ch -q "ALTER TABLE default.flows DELETE WHERE $gone SETTINGS mutations_sync = 2"
    ! fix_day 2>"$WORK/err" || fail "repair accepted an hour that raw no longer holds: $gone"
    grep -q "a repair would lose history" "$WORK/err" || fail "repair failed for another reason: $(cat "$WORK/err")"
    same "a refused repair changed data" "$(ch -q "SELECT * FROM heavyflow.endpoint_hourly ORDER BY ALL")" "$rows"
done
hf --param_from="$day 11:00:00" --param_to="$day 12:00:00" < sql/repair.sql    # the hour it still holds
same "a repair of the other hour changed data" "$(ch -q "SELECT * FROM heavyflow.endpoint_hourly ORDER BY ALL")" "$rows"
echo ok
empty_tables

say "stop counting hypervisors: a repair keeps the hours in which they counted"
start_hypervisors "$day 10:00:00"
for t in 10:15:00 11:15:00; do flow $t hypervisor switch 1 100 1 10.200.0.5 Docker 10.200.0.6 Docker; done
hv() { ch -q "SELECT arrayStringConcat(groupArray(toString(toHour(hour)) || '=' || toString(counted)), ' ') FROM (SELECT hour, counted FROM heavyflow.endpoint_hourly GROUP BY ALL ORDER BY hour)"; }
same "while counting" "$(hv)" "10=1 11=1"
stop_hypervisors "$day 10:00:00" "$day 11:00:00"
same "stored rows after the stop" "$(hv)" "10=1 11=1"
fix_day; same "after a repair" "$(hv)" "10=1 11=0"
start_hypervisors '2100-01-01 00:00:00'
echo ok
empty_tables

say "query results before and after merging, with a role change at 10:30"
start_gateway "$day 00:00:00"
ch -q "SYSTEM STOP MERGES"
for port in 51000 51001; do flow 10:15:00 switch switch 4096 1000 2 10.200.6.5 c 10.200.1.5 b $port; done    # counted, in two parts
flow 10:15:00 gateway switch 1 10000 100
flow 10:45:00 switch gateway 4096 1000 4
flow 10:45:00 gateway gateway 1 10000 100                          # counted
flow 11:15:00 switch switch 4096 1000 1 10.200.1.5 b 10.200.1.5 b 51000 22    # to itself
flow 11:15:00 switch switch 4096 1000 9 198.51.100.9 '' 10.200.1.5 b 443 51000
results() { for f in top_talkers host_year vlan_matrix coverage; do echo "$f"; hf --param_day="$day" --param_month="${day%-*}-01" --param_host=::ffff:10.200.1.5 < "sql/queries/$f.sql"; done; }
silent=0,1,2,3,4,5,6,7,8,9
expected="top_talkers
::ffff:10.200.1.5	3.91 MiB	55.64 MiB	14	52.4
::ffff:10.200.6.5	16.58 MiB	0.00 B	4	98
host_year
${day%-*}-01	6	443	0.00 B	51.73 MiB	113
${day%-*}-01	6	22	3.91 MiB	3.91 MiB	1
vlan_matrix
internet	b	inbound	35.16 MiB	0	9
c	b	internal	16.58 MiB	0	104
b	b	internal	3.91 MiB	0	1
coverage
::ffff:192.0.2.1	200	$day 10:15:00	$day 10:45:00	[$silent,11,12,13,14,15,16,17,18,19,20,21,22,23]	$day 10:45:00
::ffff:192.0.2.2	18	$day 10:15:00	$day 11:15:00	[$silent,12,13,14,15,16,17,18,19,20,21,22,23]	$day 11:15:00"
same "queries on unmerged parts" "$(results)" "$expected"
rows=$(ch -q "SELECT count() FROM heavyflow.endpoint_hourly")
ch -q "SYSTEM START MERGES"
merge
[[ $(ch -q "SELECT count() FROM heavyflow.endpoint_hourly") -lt $rows ]] || fail "nothing was merged, so the comparison proves nothing"
same "queries on merged parts" "$(results)" "$expected"
echo ok
ch -q "SYSTEM STOP TTL MERGES"
start_gateway '2100-01-01 00:00:00'
empty_tables

say "generate $DAYS days of $SWITCH switch and $GATEWAY gateway flows"
first=$(date -u -d "$(date -u +%Y-%m-01) -1 month" +%F)
from="$first 00:00:00" to="$(date -u -d "$first +$DAYS days" +%F) 00:00:00"
for ((d = 0; d < DAYS; d++)); do
    ch --param_day="$(date -u -d "$first +$d days" +%F)" --param_switch="$SWITCH" --param_gateway="$GATEWAY" --param_peers="$PEERS" \
        --param_db=default --param_table=flows --max_insert_threads 2 --queries-file dev/synth.sql
done
check "rollup sums differ from raw"
same_rules "$from" "$(date -u -d "$first +1 day" +%F) 00:00:00"
echo "raw, endpoint, zone, exporter and counted records: $(counts); bytes, packets and records equal for every hour and exporter"
[[ $(ch -q "SELECT count() FROM (SELECT toStartOfHour(TimeReceived, 'UTC') AS hour, toIPv6(ExporterAddress) AS exporter, min(TimeReceived) AS a, max(TimeReceived) AS b FROM default.flows GROUP BY ALL) AS r
    FULL JOIN (SELECT hour, exporter, min(first_flow) AS a, max(last_flow) AS b FROM heavyflow.exporter_hourly GROUP BY ALL) AS e USING (hour, exporter) WHERE r.a != e.a OR r.b != e.b") == 0 ]] || fail "first or last flow time differs from raw"

say "repair"
ch -q "ALTER TABLE heavyflow.endpoint_hourly DELETE WHERE hour = toDateTime('$first 03:00:00', 'UTC') SETTINGS mutations_sync = 2"
[[ -n $(hf --param_from="$from" --param_to="$to" < sql/check.sql) ]] || fail "check.sql missed a deleted hour"
hf --param_from="$first 03:00:00" --param_to="$first 04:00:00" < sql/repair.sql
check "repair did not restore the hour"
ch -q "ALTER TABLE heavyflow.flows_counted DELETE WHERE TimeReceived >= toDateTime('$first 04:00:00', 'UTC') AND TimeReceived < toDateTime('$first 05:00:00', 'UTC') SETTINGS mutations_sync = 2"
[[ -n $(hf --param_from="$from" --param_to="$to" < sql/check.sql) ]] || fail "check.sql missed a deleted hour in flows_counted"
hf --param_from="$first 04:00:00" --param_to="$first 05:00:00" < sql/repair.sql
check "repair did not restore flows_counted"
echo ok

say "install and backfill flows_counted on a running rollup, as documented"
cutover="$(date -u -d "$to UTC +1 hour" +'%F %T')" after="$(date -u -d "$to UTC +2 hours" +'%F %T')"
# Flows before and after the install inside the cutover hour, and after cutover: none may be lost or doubled.
seam() { ch -q "INSERT INTO default.flows_test_raw ($RAW) SELECT toDateTime('$1', 'UTC'), 1, toIPv6(if(role = 'switch', '192.0.2.2', '192.0.2.1')), role,
    toIPv6('10.200.0.5'), toIPv6('10.200.1.5'), 'a', 'b', 'switch', 'switch', 2048, 6, 51000 + number, 443, 100, 1
    FROM numbers(5) ARRAY JOIN ['switch', 'gateway'] AS role"; }
ch -q "DROP VIEW heavyflow.flows_counted_mv; DROP TABLE heavyflow.flows_counted SYNC"
seam "$(date -u -d "$to UTC +10 minutes" +'%F %T')"
eval "$(doc 'Adding flows_counted')"
ch -q "SYSTEM STOP TTL MERGES"
ch -q "ALTER TABLE heavyflow.flows_counted REMOVE TTL"
seam "$(date -u -d "$to UTC +30 minutes" +'%F %T')"
seam "$(date -u -d "$cutover UTC +15 minutes" +'%F %T')"
eval "$(doc 'Backfilling flows_counted' | sed "s/2027-02-01 00:00:00/$cutover/")"
out=$(hf --param_from="$from" --param_to="$after" < sql/check.sql)
[[ -z $out ]] || { echo "$out" | head; fail "backfilled flows_counted differs from raw"; }
same_rules "$from" "$after"
# Running the backfill again with the same cutover leaves no double rows.
eval "$(doc 'Backfilling flows_counted' | sed "s/2027-02-01 00:00:00/$cutover/")"
same_rules "$from" "$after"
for t in default.flows $ROLLUPS heavyflow.flows_counted; do
    col=$([[ $t == *hourly ]] && echo hour || echo TimeReceived)
    ch -q "ALTER TABLE $t DELETE WHERE $col >= toDateTime('$to', 'UTC') SETTINGS mutations_sync = 2"
done
echo ok

say "restore a backup into a new rollup, as documented"
hourly() { for t in $ROLLUPS; do ch -q "SELECT * FROM $t FINAL ORDER BY ALL FORMAT TSVRaw" | sha256sum; done; }
before=$(hourly)
mkdir "$WORK/backup"
for t in $ROLLUPS; do    # like the nightly job
    ch -q "SELECT * FROM $t FORMAT Native" | gzip > "$WORK/backup/${t#*.}.native.gz"
    ch -q "SELECT '${t#*.}', toUInt32(intDiv(toUnixTimestamp(hour), 86400)) AS day, sum(records) FROM $t GROUP BY day ORDER BY day" >> "$WORK/backup/days.tsv"
done
eval "$(doc Remove)"
eval "$(doc Install)"
load=$(doc 'Load a backup')
said=$(cd "$WORK/backup" && eval "$load")
same "loading the backup" "$said" ""
ch -q "SYSTEM STOP TTL MERGES"    # still wanted here, see above
ch -q "ALTER TABLE heavyflow.flows_counted REMOVE TTL"
same "the restored rollup" "$(hourly)" "$before"
echo ok

say "size on disk, rollups fully merged (synthetic)"
merge
ch -f PrettyCompactMonoBlock -q "
    SELECT database || '.' || table AS name, sum(rows) AS row_count, round(row_count / $DAYS) AS rows_per_day,
        round(sum(bytes_on_disk) / row_count, 2) AS bytes_per_row, formatReadableSize(sum(bytes_on_disk) / $DAYS) AS size_per_day
    FROM system.parts WHERE active AND (name = 'default.flows' OR name LIKE 'heavyflow.%') GROUP BY name ORDER BY name"

if [[ $YEAR == 1 ]]; then
    # Filter in a subquery: WHERE next to REPLACE would test the shifted hour.
    for t in endpoint_hourly zone_hourly; do
        month=$(ch -q "SELECT sum(records), sum(bytes) FROM heavyflow.$t")
        for m in {1..11}; do
            ch -q "INSERT INTO heavyflow.$t SELECT * REPLACE (hour - toIntervalDay($DAYS * $m) AS hour)
                FROM (SELECT * FROM heavyflow.$t WHERE hour >= '$from' AND hour < '$to')"
        done
        ch -q "OPTIMIZE TABLE heavyflow.$t FINAL"
        read -r r b <<<"$month"
        [[ $(ch -q "SELECT sum(records) = 12 * $r AND sum(bytes) = 12 * $b FROM heavyflow.$t") == 1 ]] || fail "the year copy of $t is not 12 times the month"
    done
    say "one year on disk (synthetic, 12 copies of $DAYS days)"
    ch -f PrettyCompactMonoBlock -q "SELECT table, sum(rows) AS row_count, formatReadableSize(sum(bytes_on_disk)) AS size, uniq(partition) AS partitions
        FROM system.parts WHERE active AND database = 'heavyflow' AND table NOT IN ('exporter_hourly', 'flows_counted') GROUP BY table ORDER BY table"
fi

say "query time, best of 3, page cache warm"
host=$(ch -q "SELECT src FROM heavyflow.endpoint_hourly WHERE counted AND src != toIPv6('::') GROUP BY src ORDER BY sum(records) DESC LIMIT 1")
for f in top_talkers host_year vlan_matrix coverage; do
    best=$(for _ in 1 2 3; do ch --param_day="$first" --param_month="$first" --param_host="$host" --time --format Null < "sql/queries/$f.sql" 2>&1; done | sort -n | head -1)
    echo "$f: $best s"
done

window() { for t in default.flows $ROLLUPS heavyflow.flows_counted; do ch -q "ALTER TABLE $t MODIFY SETTING non_replicated_deduplication_window = $1"; done; }
break_rollup() { ch -q "ALTER TABLE heavyflow.endpoint_hourly ADD CONSTRAINT broken CHECK records = 0"; }

say "batches of 1000 flows: raw, endpoint, zone, exporter and counted records"
for async in 0 1; do for w in 1000 0; do
    window $w; empty_tables
    batch 1 40000; send; send
    twice=$(counts)
    empty_tables
    batch 2 40000
    break_rollup
    for _ in 1 2 3; do ! send 2>/dev/null || fail "insert into a broken view succeeded"; done
    ch -q "ALTER TABLE heavyflow.endpoint_hourly DROP CONSTRAINT broken"
    send
    failed=$(counts)
    empty_tables
    batch 3 40000; send; batch 3 50000; send    # other client ports, same hourly row
    alike=$(counts)
    printf 'async=%s window=%-4s  sent twice: %-24s  three failures, then success: %-24s  two alike: %s\n' $async $w "${twice//$'\t'/ }" "${failed//$'\t'/ }" "${alike//$'\t'/ }"
    [[ $w == 0 || "$twice $failed" == $'1000\t1000\t1000\t1000\t1000 1000\t1000\t1000\t1000\t1000' ]] || fail "a resent batch was counted more than once"
    same "two different batches with the same hourly row" "$alike" $'2000\t2000\t2000\t2000\t2000'
done; done

say "remove as documented, while the rollup blocks Akvorado"
break_rollup
batch 4 40000
! send 2>/dev/null || fail "insert into a broken view succeeded"
eval "$(doc Remove)"
send
same "after removal" "$(ch -q "SELECT count() FROM system.databases WHERE name = 'heavyflow'")" 0
echo ok

say "all checks passed"
