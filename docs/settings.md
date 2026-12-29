# Settings reference

In a managed install (`HEAVY_FLOW_STATE_DIR` set, which `compose.yaml` does by default), every runtime setting can be changed in **Admin** or through the [Admin API](admin-api.md).

You can also lock any runtime setting from the environment. An environment variable always wins over a saved setting and shows as locked in **Admin**. To derive the variable name from a setting path, add `HEAVY_FLOW_`, make it uppercase, and replace `.` with `__`. String settings take plain text; booleans, numbers, lists, and objects take JSON. Restart Heavy Flow after changing an environment variable.

Run `python3 scripts/check_settings_docs.py` to check that every setting in `app/store.py`, `app/config.py`, and `compose.yaml` is listed here.

## Managed runtime settings (`app/store.py`)

### General and query limits

| Setting | Environment variable | Default | Meaning |
| --- | --- | --- | --- |
| `timezone` | `HEAVY_FLOW_TIMEZONE` | `"UTC"` | IANA time zone for day boundaries, charts, and nightly backups (`America/New_York` in standalone external mode; setup adopts your browser's time zone on first run). |
| `max_seconds` | `HEAVY_FLOW_MAX_SECONDS` | `30` | Maximum seconds one ClickHouse query may run (`1` to `60`). |
| `max_memory_bytes` | `HEAVY_FLOW_MAX_MEMORY_BYTES` | `800000000` (`350000000` locked in `compose.yaml`) | Maximum memory in bytes for one ClickHouse query (`50000000` to `1500000000`). |
| `max_queries` | `HEAVY_FLOW_MAX_QUERIES` | `3` (`2` locked in `compose.yaml`) | Maximum ClickHouse queries that run at the same time (`2` to `6`). |

### Sessions and sign-in limits

All durations are in seconds. Changing any sign-in or session setting signs everyone out.

| Setting | Environment variable | Default | Meaning |
| --- | --- | --- | --- |
| `session.idle` | `HEAVY_FLOW_SESSION__IDLE` | `1800` | Seconds of inactivity before a browser session expires (`60` to `86400`, must not exceed `session.max`). |
| `session.max` | `HEAVY_FLOW_SESSION__MAX` | `43200` | Maximum lifetime in seconds of a local session (`60` to `604800`). |
| `session.external_max` | `HEAVY_FLOW_SESSION__EXTERNAL_MAX` | `3600` | Maximum lifetime in seconds of an OIDC or trusted-proxy session (`60` to `86400`). |
| `login.failures` | `HEAVY_FLOW_LOGIN__FAILURES` | `5` | Failed password tries before sign-in delays begin (`1` to `20`). |
| `login.window` | `HEAVY_FLOW_LOGIN__WINDOW` | `900` | Seconds before failed try counts expire (`60` to `3600`). |
| `login.max_delay` | `HEAVY_FLOW_LOGIN__MAX_DELAY` | `900` | Longest wait in seconds after repeated wrong passwords (`1` to `900`). |

### Trusted proxy sign-in

Requires HTTPS (`HEAVY_FLOW_WEB__ORIGIN` starting with `https://`).

| Setting | Environment variable | Default | Meaning |
| --- | --- | --- | --- |
| `proxy.enabled` | `HEAVY_FLOW_PROXY__ENABLED` | `false` | Turn on trusted reverse-proxy header sign-in. |
| `proxy.trusted_peer` | `HEAVY_FLOW_PROXY__TRUSTED_PEER` | `[]` | JSON list of exact proxy IP addresses whose identity header Heavy Flow trusts. Default gateways are rejected. |
| `proxy.user_header` | `HEAVY_FLOW_PROXY__USER_HEADER` | `"X-Authentik-Username"` | Dedicated `X-...` header carrying the signed-in user name (cannot start with `X-Forwarded-` or `X-CSRF-`). |
| `proxy.admins` | `HEAVY_FLOW_PROXY__ADMINS` | `[]` | JSON list of proxy user names granted Admin. All other authenticated proxy users get Viewer. |

### OIDC sign-in

Requires HTTPS. Test the provider in **Admin > OIDC** before turning `oidc.enabled` on.

| Setting | Environment variable | Default | Meaning |
| --- | --- | --- | --- |
| `oidc.enabled` | `HEAVY_FLOW_OIDC__ENABLED` | `false` | Turn on OIDC single sign-on. |
| `oidc.issuer` | `HEAVY_FLOW_OIDC__ISSUER` | `""` | Exact HTTPS issuer URL of the OIDC provider. |
| `oidc.client_id` | `HEAVY_FLOW_OIDC__CLIENT_ID` | `""` | OIDC client ID registered at the provider. |
| `oidc.secret` | `HEAVY_FLOW_OIDC__SECRET` | `""` | Optional OIDC client secret (masked in answers and logs; leave empty for a public PKCE client). |
| `oidc.groups_claim` | `HEAVY_FLOW_OIDC__GROUPS_CLAIM` | `"groups"` | **Groups claim** in **Admin > OIDC**. Name of the ID token claim that holds group names. |
| `oidc.admin_groups` | `HEAVY_FLOW_OIDC__ADMIN_GROUPS` | `[]` | JSON list of group names granted Admin (wins over viewer). |
| `oidc.viewer_groups` | `HEAVY_FLOW_OIDC__VIEWER_GROUPS` | `[]` | JSON list of group names granted Viewer. |

### Networks, devices, hosts, and counting

| Setting | Environment variable | Default | Meaning |
| --- | --- | --- | --- |
| `networks` | `HEAVY_FLOW_NETWORKS` | `[]` | JSON list of networks: `{id, name, cidrs, site, kind}` (`kind` is `"normal"`, `"vms"`, or `"pods"`). The most specific range wins. Each exact prefix can occur only once. |
| `devices` | `HEAVY_FLOW_DEVICES` | `[]` | JSON list of exporters: `{id, address, name, role, enabled, rate_mode, rate}` (`role`: `"switch"`, `"gateway"`, `"hypervisor"`; `rate_mode`: `"reported"`, `"fallback"`, `"override"`). |
| `hosts` | `HEAVY_FLOW_HOSTS` | `[]` | JSON list of named machines: `{name, addresses, network}` (`network` is a network ID or `null`). |
| `counting.main` | `HEAVY_FLOW_COUNTING__MAIN` | `[]` | JSON list of `{device, from}` entries (switches or gateways) that count main traffic, with whole UTC hour start times. |
| `counting.separate` | `HEAVY_FLOW_COUNTING__SEPARATE` | `false` | Must be `true` when more than one device is in `counting.main`, confirming they see separate traffic. |
| `counting.internet` | `HEAVY_FLOW_COUNTING__INTERNET` | `null` | `null` (main counts internet) or one `{device, from}` gateway that counts internet traffic instead of `counting.main`. |
| `counting.inside` | `HEAVY_FLOW_COUNTING__INSIDE` | `[]` | JSON list of `{device, from, networks}` hypervisor entries counting same-host `egress` traffic for listed VM or pod network IDs. Hosts can share networks and start at different hours. |

### Retention, backups, names, alerts, and updates

| Setting | Environment variable | Default | Meaning |
| --- | --- | --- | --- |
| `keep.raw_days` | `HEAVY_FLOW_KEEP__RAW_DAYS` | `30` | Days to keep raw flows (`default.flows` and `heavyflow.flows_counted`). Must not exceed `keep.endpoint_days`. |
| `keep.endpoint_days` | `HEAVY_FLOW_KEEP__ENDPOINT_DAYS` | `365` | Days to keep hourly host-to-host history (`heavyflow.endpoint_hourly`). Must be between `keep.raw_days` and `keep.zone_days`. |
| `keep.zone_days` | `HEAVY_FLOW_KEEP__ZONE_DAYS` | `1825` | Days to keep network and exporter hourly totals (`heavyflow.zone_hourly` and `heavyflow.exporter_hourly`, max `18250`). |
| `backup.enabled` | `HEAVY_FLOW_BACKUP__ENABLED` | `true` | Turn nightly verified backups on or off. |
| `backup.at` | `HEAVY_FLOW_BACKUP__AT` | `"04:20"` | Daily backup time in `HH:MM` (24-hour site time). |
| `backup.keep` | `HEAVY_FLOW_BACKUP__KEEP` | `14` | Number of good nightly backups to keep (`1` to `100`). |
| `names.providers` | `HEAVY_FLOW_NAMES__PROVIDERS` | `true` | Check every day for the monthly DB-IP Lite ASN list of internet provider names. |
| `alerts.url` | `HEAVY_FLOW_ALERTS__URL` | `""` | Secret HTTPS webhook URL that receives JSON alert POSTs (masked after save). |
| `alerts.kinds` | `HEAVY_FLOW_ALERTS__KINDS` | `[]` | JSON list of alert kinds to send: `"silent"`, `"empty"`, `"disk"`, `"backup"`, `"new_device"`, `"rate"`. `"silent"` and `"empty"` wait 15 minutes without flows from one device or all devices, respectively. `"rate"` flags a suspect NetFlow v5 sampling rate. |
| `updates.check` | `HEAVY_FLOW_UPDATES__CHECK` | `false` | Ask GitHub once a day for the latest Heavy Flow release tag. Off until switched on. |

## Compose `.env` settings (`compose.yaml`)

Put these in a `.env` file in the same folder as `compose.yaml`, then run `sudo docker compose up -d --force-recreate --wait`.

| Variable | Default | Meaning |
| --- | --- | --- |
| `COMPOSE_PROJECT_NAME` | Folder name | Docker Compose project name used to prefix volumes. Keep it constant across upgrades. |
| `HF_CONFIG` | `./install/akvorado.yaml` | Path to the base Akvorado config mounted into `prepare`. |
| `COMPOSE_PROFILES` | empty | `https` starts the built-in Caddy. Needs `HF_SITE_NAME` too. See [Turn on HTTPS](sign-in.md#turn-on-https). |
| `HF_SITE_NAME` | empty (HTTP) | Name of the site for HTTPS, without `https://` or a port. Sets the origin and the trusted helper, opens ports 80 and 443 and closes `HF_WEB_PORT`. |
| `HF_CA_FILE` | empty | Certificate file (PEM) of a private authority to trust for OIDC and alerts, besides the public ones. |
| `HF_NETWORK` | `10.231.183` | First three numbers of the private Docker network (a `/28`) between Caddy and the site. Used only with HTTPS. |
| `HF_WEB_BIND` | empty (all interfaces) | Host IP to bind the web port to, with a trailing colon (for example `192.168.1.10:` or `127.0.0.1:`). With `HF_SITE_NAME` it applies to ports 80 and 443. |
| `HF_WEB_PORT` | `8080` | Host TCP port published for the web UI and API over HTTP. |
| `HF_WEB_ORIGIN` | empty (private LAN HTTP) | Passed into `HEAVY_FLOW_WEB__ORIGIN` for both `web` and `worker`. Set to `https://flow.example.com` behind your own reverse proxy, or for a custom host name. Ignored with `HF_SITE_NAME`. |
| `HF_UDP_BIND` | empty (all interfaces) | Host IP to bind the UDP collector ports to, with a trailing colon (for example `192.168.1.10:`). |
| `HF_NETFLOW_PORT` | `2055` | Host UDP port for NetFlow (`v5`, `v9`). |
| `HF_IPFIX_PORT` | `4739` | Host UDP port for IPFIX (`v10`). |
| `HF_SFLOW_PORT` | `6343` | Host UDP port for sFlow. |

## Boot and standalone environment variables

These are read only at container startup (they cannot be edited from **Admin**).

| Variable | Default | Meaning |
| --- | --- | --- |
| `HEAVY_FLOW_STATE_DIR` | unset (`/state` in `compose.yaml`) | Directory for managed SQLite state (`heavy-flow.sqlite3`). Leaving it unset runs Heavy Flow in external read-only mode with no login. |
| `HEAVY_FLOW_WEB__ORIGIN` | `""` | Exact allowed origin (`scheme://host[:port]`, no trailing slash). Required for HTTPS or names outside `.local`, `.lan`, `.home.arpa`, single-word names, and private IPs. |
| `HEAVY_FLOW_WEB__TLS_HELPER` | `[]` | JSON list of exact reverse-proxy IP strings allowed to supply `X-Forwarded-Proto: https` and `X-Forwarded-For`. Requires an `https://` origin. Default gateways are ignored. |
| `HF_VALIDATOR_VOLUME` | Project-specific | Name of the disposable validator volume, for recovery instructions. |
| `HF_VALIDATOR_AMD64`, `HF_VALIDATOR_ARM64` | Pinned in `compose.yaml` | Allowed SHA-256 hashes for the official collector binaries. Do not override. |
| `HF_BRIDGES` | unset (`/reader/bridges` in `compose.yaml`) | File listing Docker bridge subnets blocked from outbound OIDC and alert requests. |
| `HEAVY_FLOW_HOSTS_FILE` | `""` | Optional host-file JSON path for external mode (overrides managed host names if set). |
| `HEAVY_FLOW_METRICS_PORT` | unset (off) | Plain HTTP port (`1` to `65535`, typically `9102`) for Prometheus `/metrics`. Binds to `127.0.0.1` inside the container in managed mode. |
| `HEAVY_FLOW_COMMIT` | `"unknown"` | Release tag (or commit for a private build) baked into the container image and reported in `heavyflow_build_info` and **Admin > Updates and about**. |
| `CLICKHOUSE_URL` | `http://127.0.0.1:8123` (`http://clickhouse:8123` in `compose.yaml`) | ClickHouse HTTP URL read by the web service. |
| `CLICKHOUSE_USER` | `heavyflow_reader` | Read-only ClickHouse account used by the web service. |
| `CLICKHOUSE_PASSWORD_FILE` | `""` (`/reader/password` in `compose.yaml`) | File containing the ClickHouse password. Wins over `CLICKHOUSE_PASSWORD`. |
| `CLICKHOUSE_PASSWORD` | `""` | ClickHouse password string when `CLICKHOUSE_PASSWORD_FILE` is not set. |
| `CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT` | `1` (set on `clickhouse` in `compose.yaml`) | Enables ClickHouse SQL user management so `provision` can create the restricted `orchestrator`, `outlet`, and `heavyflow_reader` accounts. |
