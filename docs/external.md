# External mode (without managed setup)

When `HEAVY_FLOW_STATE_DIR` is not set, Heavy Flow runs as a read-only web UI and API over an existing ClickHouse database. There is no setup screen, no Admin UI, no SQLite store, and no built-in sign-in.

**Put an authenticating reverse proxy or private network boundary in front of external mode.** Anyone who can reach its HTTP port can read every traffic view and API route.

## How it differs from managed mode

- Settings come from environment variables and an optional JSON host file (`HEAVY_FLOW_HOSTS_FILE`; see [docs/api.md](api.md#host-file)).
- Akvorado, ClickHouse, and backups are managed outside Heavy Flow (for example in Kubernetes or your own Compose stack).
- The ClickHouse rollup tables, views, and read-only user are installed with the SQL files in [`sql/`](../sql).
- If an authenticating proxy sets `X-Authentik-Username`, Heavy Flow uses that name only to share ClickHouse query slots fairly across callers.

## Prerequisites

- ClickHouse 26.2 or newer (defaults deduplicate blocks across dependent materialized views).
- Akvorado has already created `default.flows`, with `non_replicated_deduplication_window: 1000` so resent batches are not counted twice.
- Run commands below from the root of this repository. Wrap `clickhouse-client` in `docker exec -i ...` or `kubectl exec -i ...` if ClickHouse runs in a container or cluster.

## Install

```sh
hf() { clickhouse-client "$@"; }
hf < sql/rollup.sql
```

No output means success. Running it again is safe. The last statement attaches `heavyflow.flows_tap` to `default.flows`. From that point on, an error in any rollup view makes Akvorado's inserts fail and retry from Kafka.

## Check

```sh
hf < sql/smoke.sql
```

`sql/smoke.sql` checks that all 10 objects exist, sends two 1-byte test flows from `192.0.2.254` (one counted, one not), checks every table, deletes the test rows, and prints `ok`.

Confirm Akvorado is still writing and has no insert errors:

- `hf -q "SELECT max(TimeReceived), now() FROM default.flows"`
- `hf -q "SELECT event_time, left(exception, 300) FROM system.query_log WHERE exception != '' AND query_kind IN ('Insert', 'AsyncInsertFlush') AND event_time > now() - INTERVAL 15 MINUTE ORDER BY event_time DESC LIMIT 5"`

## Raw view for the API

The API reads counted raw flows from `heavyflow.flows_counted` when it covers the requested period, and falls back to `heavyflow.flows_classified` (for example when querying an uncounted exporter). `sql/classified.sql` generates the view from `heavyflow.flows_in` so the rules are never written twice.

```sh
(set -o pipefail; hf < sql/classified.sql | hf)
```

Run this again after every change to `heavyflow.flows_in`.

## Reader account

Create the read-only ClickHouse account (`heavyflow_reader`). ClickHouse receives only the SHA-256 hash of the password:

```sh
umask 077
openssl rand -hex 32 | tr -d '\n' > heavyflow-reader.password
hf --param_password_sha256="$(sha256sum < heavyflow-reader.password | cut -d' ' -f1)" < sql/reader.sql
```

Mount that password file into the web container as `CLICKHOUSE_PASSWORD_FILE` (along with `CLICKHOUSE_URL` and `CLICKHOUSE_USER=heavyflow_reader`), then delete the local copy. Verify with `hf -q "SHOW GRANTS FOR heavyflow_reader"`.

## Counting rules

By default in `sql/rollup.sql`, exporters with role `switch` count, while `trust_gateway` and `trust_hypervisors` start in year `2100` (off). Existing hours never change unless you repair them.

### Counting a gateway

When a gateway should count inter-network traffic touching networks with role `gateway`, set a whole UTC start hour and rebuild `flows_classified`:

```sh
hf -q "ALTER TABLE heavyflow.flows_in MODIFY COLUMN trust_gateway UInt8 MATERIALIZED
    toStartOfHour(TimeReceived, 'UTC') >= toDateTime('2027-02-01 00:00:00', 'UTC')"
(set -o pipefail; hf < sql/classified.sql | hf)
```

Verify from stored flows that the gateway actually exports every direction covered by `SrcNetRole = 'gateway' OR DstNetRole = 'gateway'` before turning this on, or traffic the gateway does not export will drop to zero.

### Stopping gateway counting

Add an exclusive UTC end hour so older hours keep their rule if repaired later:

```sh
hf -q "ALTER TABLE heavyflow.flows_in MODIFY COLUMN trust_gateway UInt8 MATERIALIZED
    toStartOfHour(TimeReceived, 'UTC') >= toDateTime('2027-02-01 00:00:00', 'UTC')
    AND toStartOfHour(TimeReceived, 'UTC') < toDateTime('2027-03-01 00:00:00', 'UTC')"
(set -o pipefail; hf < sql/classified.sql | hf)
```

### Counting hypervisors

Hypervisor hosts (`ExporterRole = 'hypervisor'`) count same-host `egress` flows between the VM and pod networks listed in `counted` in `sql/rollup.sql` (excluding multicast and `.255` broadcast, so list only `/24` IPv4 networks). Name the networks in Akvorado first, update the network list in `counted` if needed, then set a whole UTC start hour:

```sh
hf -q "ALTER TABLE heavyflow.flows_in MODIFY COLUMN trust_hypervisors UInt8 MATERIALIZED
    toStartOfHour(TimeReceived, 'UTC') >= toDateTime('2027-02-01 00:00:00', 'UTC')"
(set -o pipefail; hf < sql/classified.sql | hf)
```

### Stopping hypervisor counting

Add an exclusive UTC end hour instead of dropping the column:

```sh
hf -q "ALTER TABLE heavyflow.flows_in MODIFY COLUMN trust_hypervisors UInt8 MATERIALIZED
    toStartOfHour(TimeReceived, 'UTC') >= toDateTime('2027-02-01 00:00:00', 'UTC')
    AND toStartOfHour(TimeReceived, 'UTC') < toDateTime('2027-03-01 00:00:00', 'UTC')"
(set -o pipefail; hf < sql/classified.sql | hf)
```

### Naming a service port

After adding a port to `ranks` in `sql/rollup.sql` and `app/services.py`, update `heavyflow.flows_in` while Akvorado keeps writing:

```sh
ranks=$(sed -n '/^    ranks Array(UInt8) MATERIALIZED/,/DstPort\]),$/p' sql/rollup.sql | sed '$ s/,$//')
hf -q "ALTER TABLE heavyflow.flows_in MODIFY COLUMN ${ranks:?}"
(set -o pipefail; hf < sql/classified.sql | hf)
```

Repair recent hours once the current hour has been closed for 15 minutes if you want the new port name on earlier retained flows.

## Adding and backfilling `flows_counted`

### Adding flows_counted

To add `flows_counted` to an existing rollup without stopping Akvorado:

```sh
hf < sql/rollup.sql
(set -o pipefail; hf < sql/classified.sql | hf)
```

Wait until at least 15 minutes past the next whole UTC hour so every flow from that hour onward arrived through `flows_counted_mv`.

### Backfilling flows_counted

Set `cutover` to that whole UTC hour, clear partial rows before it, and fill backwards one day at a time:

```sh
cutover='2027-02-01 00:00:00'
first=$(hf -q "SELECT if(min(TimeReceived) = toDateTime(0), '', toString(toDate(min(TimeReceived), 'UTC'))) FROM default.flows")
hf -q "ALTER TABLE heavyflow.flows_counted DELETE WHERE TimeReceived < toDateTime('$cutover', 'UTC') SETTINGS mutations_sync = 2"
day=$(date -u -d "$cutover UTC -1 second" +%F)
while [[ -n $first && ! $day < $first ]]; do
    hf --param_from="$day 00:00:00" --param_to="$(date -u -d "$day +1 day" +%F) 00:00:00" --param_cut="$cutover" -q "
        INSERT INTO heavyflow.flows_counted (
            TimeReceived, exporter, src, dst, src_as, dst_as, src_zone, dst_zone,
            proto, service_port, service_side, client_port, bytes, packets, max_rate)
        SELECT
            TimeReceived, exporter, src, dst, src_as, dst_as, src_zone, dst_zone,
            proto, service_port, service_side, client_port, bytes, packets, max_rate
        FROM heavyflow.flows_classified
        WHERE counted AND TimeReceived >= {from:DateTime('UTC')} AND TimeReceived < least({to:DateTime('UTC')}, {cut:DateTime('UTC')})
        SETTINGS insert_deduplicate = 0, deduplicate_insert = 'disable', deduplicate_insert_select = 'disable'"
    day=$(date -u -d "$day -1 day" +%F)
done
```

Grant `SELECT ON heavyflow.flows_counted TO heavyflow_reader` if the reader account predates `flows_counted`.

## Checking and repairing

`sql/check.sql` compares `default.flows` (through `flows_classified`) against all three hourly tables and `flows_counted`. No output means they match. `sql/repair.sql` deletes and rebuilds whole closed UTC hours that ended at least 15 minutes ago and that `default.flows` still holds in full:

```sh
hf --param_from='2026-01-02 00:00:00' --param_to='2026-01-03 00:00:00' < sql/check.sql
hf --param_from='2026-01-02 00:00:00' --param_to='2026-01-03 00:00:00' < sql/repair.sql
```

Sample SQL queries live in [`sql/queries/`](../sql/queries) (`top_talkers.sql`, `host_year.sql`, `vlan_matrix.sql`, `coverage.sql`).

## Backup and restore

Export the three hourly tables (`endpoint_hourly`, `zone_hourly`, `exporter_hourly`) in gzipped ClickHouse `Native` format along with per-day record counts in `days.tsv`. Raw flows (`default.flows` and `flows_counted`) are not backed up.

### Load a backup

Run inside a backup directory against empty hourly tables (after reinstalling `sql/rollup.sql` and restoring any `trust_gateway` / `trust_hypervisors` expressions):

```sh
hf -q "SYSTEM STOP TTL MERGES"
for t in endpoint_hourly zone_hourly exporter_hourly; do
    [[ $(hf -q "SELECT count() FROM heavyflow.$t") == 0 ]] || { echo "$t is not empty"; break; }
    gzip -t "$t.native.gz" || break
    gzip -dc "$t.native.gz" | hf -q "INSERT INTO heavyflow.$t SETTINGS insert_deduplicate = 0, deduplicate_insert = 'disable' FORMAT Native" || break
    hf -q "SELECT '$t', toUInt32(intDiv(toUnixTimestamp(hour), 86400)) AS day, sum(records) FROM heavyflow.$t GROUP BY day ORDER BY day" \
        | diff - <(grep "^$t" days.tsv) || { echo "$t differs from the backup"; break; }
done
hf -q "SYSTEM START TTL MERGES"
```

## Remove

If Akvorado inserts ever fail because of the rollup, the first line disconnects the rollup while keeping its tables. The second deletes the `heavyflow` database. Akvorado's own tables are untouched.

```sh
hf -q "DROP VIEW IF EXISTS heavyflow.flows_tap"
hf -q "DROP DATABASE IF EXISTS heavyflow SYNC"
```
