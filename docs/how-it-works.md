# How the hourly tables work

Raw flow records grow fast and are kept for days. Heavy Flow turns them into hourly tables in ClickHouse so a year or more of traffic fits in a few gigabytes and answers stay fast.

Everything Heavy Flow owns lives in its own ClickHouse database, `heavyflow`, fed by materialized views from Akvorado's `default.flows` table.

## Tables and retention

| Table | One row per | Default retention |
| --- | --- | --- |
| `endpoint_hourly` | hour, exporter, source, destination, AS numbers, zones, protocol, service port | 1 year |
| `zone_hourly` | hour, exporter, source zone, destination zone, protocol | 5 years |
| `exporter_hourly` | hour, exporter (first flow, last flow, record count) | 5 years |
| `flows_counted` | counted raw flow, already classified (keeps client ports and internet IPs) | 30 days (follows `default.flows`) |

`bytes` and `packets` are already multiplied by the exporter's sampling rate. `records` is how many raw flow records sit behind the row, and `max_rate = 1` means every packet was counted rather than sampled.

## What is kept and what is folded

- **Zones:** Each address gets the network name configured for its prefix. Without a name, the address decides: `internet`, `multicast`, `link-local`, `unmapped` (other private or special addresses), or `non-ip`.
- **Service ports:** Hourly tables keep the server side of a conversation and drop ephemeral client ports. A port on the known-service list in `sql/rollup.sql` wins first, then a port below `1024`, then (between internal hosts only) a port below `32768`. With an internet peer, an unlisted port from `1024` up is never kept as a service port. If neither side stands out, the service port is `0`. Individual client ports stay in `flows_counted` for the raw retention window.
- **Internet peers:** In `endpoint_hourly`, internet IP addresses are replaced with `::` plus their AS number so port scans and wide internet traffic cannot make the table grow without limit. Akvorado fills the AS number from DB-IP Lite; an unknown provider is `AS 0`. Full internet addresses stay in `flows_counted` while raw retention holds them.
- **Counted vs watched:** Every flow is stored, and `counted` is part of the table key so counted and uncounted rows never merge. Totals sum rows where `counted = 1`. Uncounted devices can still be inspected on their own in Explore.

## What cannot be known

- **No row means no data, not zero traffic.** `exporter_hourly` records when each exporter sent flows. A silent hour leaves no row.
- **A quiet device and a broken device look the same.** Flows alone cannot tell apart a device with no traffic, a crashed exporter, a blocked UDP path, or packets the collector rejected.
- **Sampled data misses small conversations.** At 1 packet in 4,096, large transfers average out close to the true volume, while short or small flows are often missed. Absence from sampled totals never proves two machines did not talk.
- **Traffic that never crosses a reporting device is unseen.** Two machines on an unmanaged switch, VMs talking inside one hypervisor whose port group does not export, or containers talking inside one VM never reach the collector.
- **Some topologies can count a packet twice.** Traffic between two local hosts in different VLANs routed by an external router crosses the switch twice (out to the router and back on the uplink). A VPN tunnel and the inner traffic inside it both count if both cross a counting switch. Hairpinning to a local server through a public address counts once as internet and once as internal.
- **Sampling error is a lower bound on hourly tables.** Merged hourly rows lose per-packet size spread, so the reported 95% sampling margin is a lower estimate and covers sampling luck only, not missing devices.
- **Other limits:** Public IPv6 addresses on a LAN show up as `internet` unless their prefix is named as a network. Unlisted private addresses share `unmapped` (or one catch-all name if configured). After a collector crash, Kafka can resend flows grouped into different batches that block deduplication does not catch.

## Synthetic scale

Measured on synthetic traffic (`DAYS=30 YEAR=1 dev/prove.sh`) on ClickHouse 26.8 with 4 GiB of RAM: 3.3 million raw flows a day (1.3 million switch samples at 1 in 4,096 plus 2 million unsampled gateway flows across 40,000 internet addresses in ~3,000 ASNs).

| Table | Rows per day | Compressed size per day | One year |
| --- | --- | --- | --- |
| `default.flows` (raw) | 3,300,000 | 58.3 MiB | not kept |
| `endpoint_hourly` | 990,369 | 4.9 MiB | 1.71 GiB (357M rows) |
| `zone_hourly` | 9,331 | 51.7 KiB | 4.98 MiB (3.4M rows) |

`exporter_hourly` adds at most 24 rows per exporter per day. Real sizes depend on traffic mix and how many columns your collector fills.
