# API

A small read-only HTTP service over the [hourly tables](how-it-works.md) and the raw flows.

**Without `HEAVY_FLOW_STATE_DIR` it has no login.** Anyone who can reach its port can read who talks to whom. Keep that deployment behind an authenticating reverse proxy or on an isolated internal network. With a state directory, see [managed sign-in and settings](admin-api.md).

## Endpoints

| `GET` | Answers |
| --- | --- |
| `/api/overview` | a track per network with its busiest hosts, the total, and the change against the four weeks before |
| `/api/year` | the same tracks per day, for a year or up to five, without hosts |
| `/api/hosts/{name or address}` | one host: a track for each host and service it talks to |
| `/api/explore` | traffic between two sides, split by one thing |
| `/api/suggest` | hosts, networks, providers and services that match what is being typed |
| `/api/status` | last flow of each exporter, silent hours, collector gaps, how long data is kept |
| `/api/talkers` | busiest hosts of a network or host set, as a plain list |
| `/api/edges` | client, server and service of each conversation, as a plain list |
| `/api/felt` | records browser page load time (`view`, `device`, `ms`); returns 204 |
| `/livez`, `/readyz` | the process runs; ClickHouse answers, however busy the API is |

`/openapi.json` lists every parameter. A parameter that does not exist is refused, so a typing error cannot change an answer unnoticed.

### Time

`last=24h` or `last=7d` counts back from the last full hour. `from` and `to` take whole UTC hours, such as `2026-12-01T05:00:00Z`. The hour still running is never included. Up to 7 days come in hourly slots, longer periods in days (`HEAVY_FLOW_TIMEZONE`, Eastern by default). `slot=hour` or `slot=day` overrides that.

### Sides and filters

`a` and `b` of `/api/explore` and `/api/edges`, and `of` of `/api/talkers`, can be repeated:

| Item | Means |
| --- | --- |
| `network:Docker` | a network by its exact name; `network:internet` is all of the internet |
| `ip:192.0.2.7`, `ip:192.0.2.0/24` | an address or a range |
| `as:15169` | an internet provider |
| `host:nas` | a host from the host file, with all its addresses |
| `-network:Docker` | everything except this |
| `+network:Docker` | only if this matches as well. Of the items without a sign, one is enough; `a=network:Storage&a=%2Bhost:nas` is the NAS in Storage. In an address, `+` is written `%2B` |

| Parameter | Values |
| --- | --- |
| `direction` | `both`, `a_to_b`, `b_to_a` |
| `service` | `445`, `443/udp`, `-22`, `+22`, `0` for no clear port, `client:51000` for a client port |
| `protocol` | `tcp`, `udp`, `icmp`, `sctp` or a number |
| `exporter` | the exporter's address. One that is stored but not counted can be asked for alone, in `/api/explore`; the note `not_counted` says so |
| `by` | `service`, `protocol`, `a`, `b`, `a_ip`, `b_ip`, `pair`, `peer`, `network_pair`, `exporter`, `client_port` |
| `unit` | `bytes`, `packets` or `rate`: what the tracks hold and what is sorted by |
| `source` | `auto`, `hourly`, `raw` |

```
/api/explore?a=host:nas&b=network:Docker&last=7d&by=service
/api/talkers?of=network:Docker&last=24h&limit=10
/api/edges?a=-network:internet&b=-network:internet&last=7d
```

Every named thing in an answer has an `item` that can be sent back as a filter. The rows of `groups` plus `rest` always add up to `total`.

A service always has `name`, `port`, `protocol` and a ready `label`: `SMB (445)`, or `30080` for a port without a name. Traffic without a clear service port says so. TCP and UDP on one port are two services. All names are in [`app/services.py`](../app/services.py).

An internet provider has `as`, its `name` and a ready `label`: `Google LLC (AS15169)`, or `AS64500` with `name: null` for a number without a known name. `AS 0` means that the provider is not known. A single internet address has its provider's name in `provider`, because `name` is the name of the host. `question.providers` of `/api/explore` and `/api/hosts` names the providers in `a` and `b`. If ClickHouse cannot give names, answers still have the numbers, all names are `null`, and the note `no_provider_names` says so.

`/api/suggest` finds providers by name and by number, among the 5,000 busiest of the last 7 days. An exact number such as `as15169` always works.

## Reading an answer

| `status` | Means |
| --- | --- |
| `ok` | something was seen |
| `no_traffic` | flows were recorded in this period, and none matched |
| `no_data` | nobody was counting: a gap, or recording had not started yet |
| `cannot_see` | this traffic goes past the switches; known from the host file |
| `not_kept` | it was recorded, but the whole period is older than the table keeps |
| `query_failed` | an HTTP error (502, 503 or 504): ClickHouse did not answer |
| `refused` | an HTTP error (422 or 404): the question is wrong or too expensive |

Every answer also has:

- `complete`: every hour asked for is full (every expected exporter sent flows near its start and end; gaps inside an hour are not detected).
- `source`: raw flows, the hourly rollup or the network totals, why that one, and how far back it goes. The limit is read from the table's TTL each time.
- `period`: what was asked, what is covered, and how many hours are full, partial, without data or no longer kept. If part of the period is gone, a note says so.
- `sampling`: the 95% error of bytes and packets, and the samples behind it. `low_confidence` means fewer than 100 samples. `lower_bound` is true on hourly and network tables, where merged rows lose packet-size spread so the real error is at least this.
- `double_counting`: bytes that [may be counted twice](counting.md).
- `notes`: the same in plain sentences, with a `code` for each.

Hours before the first record are `no_data`, never `not_kept`, and the note `recording_started` says when recording began. In the overview, hosts are kept for a shorter time than networks. If a period starts before that, no hosts are listed, `host_count` is `null`, and the note `hosts_not_kept` says so.

In `/api/status`, an exporter is `expected` if it sent counted flows in the period or the week before, or if the host file lists it. Only expected exporters decide the overall status. The others have `silent_hours: null`. An exporter that began after the rollup did is not missed in the hours before its first counted flow. `silent_ranges` are the hours without a flow since the first one ever, for every exporter, missed or not.

In a track, `null` means nobody counted and `0` means none was seen.

Limits of these numbers:

- The error covers sampling luck only, not devices that are missing. From rollup tables it is a lower estimate (`lower_bound: true`), because packets of different sizes share a row.
- An hour counts as full when every expected exporter sent flows near its start and end (within 5 minutes, or in the neighbouring hour), not that nothing was missing in between. It counts as partial when an exporter went silent more than 5 minutes before its end, or began more than 5 minutes after its start. A quiet exporter looks the same as a broken one.
- Without a host file, the API does not know which exporters to expect. It then expects those that sent something in the week before the period.

## Questions it refuses

A question is **narrow** if one side is only hosts and ranges of at most 256 addresses together. Everything else is broad: networks, larger ranges, and also providers, because one provider can be most of the internet.

| Broad question | Longest period |
| --- | --- |
| raw flows, such as every client port | 2 days |
| edges, or hosts per network in the overview | 31 days |
| host pairs, peers or top talkers | 92 days |

Narrow questions, and other broad ones on the rollup, only have the time and memory limits below.

## Host file

Optional JSON, named by `HEAVY_FLOW_HOSTS_FILE` and read at start. Without it, hosts are shown by address, `cannot_see` is only reported for internet to internet, and traffic between any two networks is marked as possibly double.

```json
{
  "hosts": [
    {"name": "nas", "kind": "File storage", "addresses": ["192.0.2.13", "198.51.100.13"], "network": "Storage"}
  ],
  "networks": {
    "Storage": {"behind": "switch", "routed_by": "switch", "cidrs": ["192.0.2.0/24"]},
    "Guest": {"behind": "gateway", "routed_by": "gateway"}
  },
  "exporters": {
    "192.0.2.2": {"name": "Switch A"},
    "192.0.2.1": {"name": "Gateway", "exports": false}
  }
}
```

- A host with several addresses is one host in every split except `a_ip` and `b_ip`.
- `behind`: where the devices are connected. Set `gateway` on a network only if that is true for **every** device in it. Leave it out when mixed, and set it on single hosts instead. Remove all of them once the gateway [exports and counts](external.md#counting-a-gateway).
- `routed_by`: who routes the network. Traffic between two networks with `switch` is never marked as possibly double.
- `exporters`: who should be sending. One with `"exports": false` is not missed.

Unknown fields and contradictions stop the service at start.

## Running it

| Variable | Default |
| --- | --- |
| `CLICKHOUSE_URL` | `http://127.0.0.1:8123` |
| `CLICKHOUSE_USER` | `heavyflow_reader` |
| `CLICKHOUSE_PASSWORD_FILE` or `CLICKHOUSE_PASSWORD` | empty |
| `HEAVY_FLOW_HOSTS_FILE` | none |
| `HEAVY_FLOW_TIMEZONE` | `America/New_York` |
| `HEAVY_FLOW_MAX_SECONDS`, `HEAVY_FLOW_MAX_MEMORY_BYTES` | 30, 800000000 per query |
| `HEAVY_FLOW_MAX_QUERIES` | 3 at once, from 2 to 6 |
| `HEAVY_FLOW_METRICS_PORT` | off (unset); set to `9102` for `/metrics` on its own plain port ([metrics.md](metrics.md)) |

The image runs as user 10001 and writes nothing, so give it a read-only root filesystem.

**Sharing.** One request runs one query at a time. One caller can use all but one of the slots, so slow questions never lock others out. Up to 12 requests of one caller and 24 in all may wait, for up to 20 seconds. The rest get 503. A caller is the user name that Authentik sends (`X-authentik-username`), or else the client address. It is only used for sharing. When a client goes away, its query is stopped in ClickHouse too.

### Install on the live ClickHouse

ClickHouse only ever gets the SHA-256 of the password. The password itself is in no command line, process list, audit log or query log. Run this in bash from the root of this repo, with `hf` from [external.md](external.md#install):

```
set -o pipefail
hf < sql/classified.sql | hf

umask 077
openssl rand -hex 32 | tr -d '\n' > heavyflow-reader.password
hf --param_password_sha256="$(sha256sum < heavyflow-reader.password | cut -d' ' -f1)" < sql/reader.sql
```

Then put the file into the secret that `CLICKHOUSE_PASSWORD_FILE` is mounted from, and delete it. With kubectl that is `--from-file=password=heavyflow-reader.password`, never `--from-literal`.

To check, both should succeed and the second should print 7 lines:

```
hf -q "SELECT count() FROM heavyflow.flows_classified WHERE TimeReceived > now() - INTERVAL 1 HOUR"
hf -q "SHOW GRANTS FOR heavyflow_reader"
```

The last three commands of the first block also change the password. The account keeps its rights meanwhile, but the API needs the new password at once.

This needs a user that may manage access. The `default` user of the stock ClickHouse image may, and accounts are stored on the data volume. That is from its source, not checked live.

The account can read five Heavy Flow tables and `default.flows`, look up names in the dictionary `default.asns` (`dictGet`), and nothing else. Every query is sent with `readonly = 2` and limits on time, memory and result size. The account's own maximums also hold it to 2 threads. Values are always bound parameters, never part of the SQL.

## Provider data

AS numbers: [IP Geolocation by DB-IP](https://db-ip.com). Its licence asks for this link wherever the data is shown.

The collector stores the AS number with each flow. The names come from `default.asns`, a dictionary that Akvorado creates from its built-in [list of AS names](https://github.com/vincentbernat/asn2org). The API looks them up when the rest of an answer is ready. That holds the answer back for at most 2 seconds, waiting for a free slot included. After a failed lookup it waits a minute before it tries again. If only the slots were taken, the next answer tries again.

## Speed

Synthetic data: 39 million raw flows over 30 days and a year of rollup (117 million rows). ClickHouse 26.8.73.10 held to 2 CPUs and 4 GB of RAM on a shared VM. Best of 2 for the short questions, one run for the long ones, over HTTP, one question at a time.

| Question | Time |
| --- | --- |
| overview, 1 day / 7 days | 1.1 s / 2.2 s |
| year | 0.8 s |
| one host, 7 days | 0.9 s |
| host to network by service, 7 days / 1 year | 0.6 s / 3.5 s |
| everything by service, 7 days / 1 year | 0.9 s / 18.1 s |
| everything by host, 1 year | 15.4 s |
| every host pair, 30 / 92 days | 2.2 s / 5.2 s |
| top talkers of a network, 1 day / of everything, 92 days | 0.4 s / 5.4 s |
| edges, 1 day / 31 days | 0.6 s / 3.1 s |
| raw: one host by client port, 30 days | 24.2 s |
| raw: a busy internet address, 30 days | 18.9 s |
| raw: a /24 by internet address, 30 days | 31.3 s |
| raw: every client port, 2 days | 4.4 s |
| suggestions / status | 0.6 s / 0.4 s |

The long questions are several queries, each well under the 30 second limit when alone. Several long questions at once share the 2 CPUs and can run into it; the answer is then `query_failed` with the code `timeout`.

Memory, at 800 MB per query: a /24 that talked to 3 million internet addresses in 30 days, split by address with hourly slots, needed at most 412 MB.

### Release benchmark

CI runs [12 API questions](../tests/benchmark.py) against the same [synthetic year](../dev/benchmark.sql) on every PR and on `main`. The last four days have 1.2 million raw flows. Of each 100, 82 are hypervisor records (only five egress copies count), 14 are switch samples and four are gateway records. Earlier days have only hourly totals.

Each question runs three times. CI fails if the rows read differ from [the baseline](../dev/benchmark.json) by more than 1%, up or down. The counts are the same on every run and machine, so more means extra reading, and less means a gain to record or a question that no longer finds its data. Median time over three seconds only warns: runners share CPUs.

With the [development setup](#development), run `CLICKHOUSE=/path/to/clickhouse .venv/bin/python -m pytest -qs tests/benchmark.py`. To replace the baseline after an intentional change, run the following and explain the diff in the PR:

```
UPDATE_BENCHMARK=1 CLICKHOUSE=/path/to/clickhouse .venv/bin/python -m pytest -qs tests/benchmark.py
```

## Development

```
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python --require-hashes -r requirements-dev.lock
CLICKHOUSE=$(dev/fetch-clickhouse.sh /path/to/new-directory) .venv/bin/python -m pytest
```

The tests start a real ClickHouse with synthetic flows and compare answers with a count over the raw flows in plain Python. After changing `requirements*.txt`, run `python scripts/dependency_locks.py update`.
