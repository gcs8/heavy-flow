# Metrics

Prometheus text metrics (0.0.4) for the site and its queries.

## Port and path

- **Setting:** `HEAVY_FLOW_METRICS_PORT` (off when unset). Set it to a port such as `9102` to turn it on.
- **Endpoint:** plain HTTP `GET /metrics` on that port.
- Nothing else is served on that port (other paths return 404, other methods return 405).
- `/metrics` is never served on the main web port (`8080`).
- Restrict the metrics port to your Prometheus scraper. In managed mode, it binds to `127.0.0.1` inside the container.

## Metrics

Labels never carry addresses, host names, network names or questions.

| Metric | Type | Labels | What it records |
| --- | --- | --- | --- |
| `heavyflow_question_seconds` | histogram | `view`, `source` | Question duration in seconds. Buckets: `0.1`, `0.25`, `0.5`, `1`, `2`, `3`, `5`, `10`, `20`, `30`, `60`. |
| `heavyflow_question_slowest_seconds` | gauge | `view`, `source` | Slowest question in the last 10 minutes, in seconds. |
| `heavyflow_question_rows_read_total` | counter | `view`, `source` | ClickHouse rows read by questions (`X-ClickHouse-Summary`). |
| `heavyflow_question_memory_bytes_max` | gauge | `source` | Highest single-query peak memory in the last 10 minutes (`X-ClickHouse-Summary`). |
| `heavyflow_question_failures_total` | counter | `code` | Refused or failed questions. |
| `heavyflow_slot_wait_seconds_total` | counter | none | Seconds questions spent waiting for a ClickHouse slot. |
| `heavyflow_slot_wait_count` | counter | none | Times a question had to wait for a ClickHouse slot. |
| `heavyflow_page_seconds` | histogram | `view`, `device` | Browser load time as felt, in seconds. Buckets: `0.25`, `0.5`, `1`, `2`, `5`, `10`, `20`. |
| `heavyflow_table_rows` | gauge | `table` | Rows stored in each ClickHouse table (`system.tables`). |
| `heavyflow_table_bytes` | gauge | `table` | Bytes on disk for each ClickHouse table (`system.tables`). |
| `heavyflow_table_parts` | gauge | `table` | Active parts in each ClickHouse table (`system.tables`). |
| `heavyflow_newest_flow_timestamp_seconds` | gauge | none | Unix timestamp of the newest flow in `heavyflow.exporter_hourly` (`0` if empty). |
| `heavyflow_refresh_ok` | gauge | none | `1` when the last background table refresh succeeded, `0` when stale. |
| `heavyflow_refresh_timestamp_seconds` | gauge | none | Unix timestamp of the last successful table refresh (`0` before the first). |
| `heavyflow_build_info` | gauge | `commit` | Always `1`. `commit` is baked into the image by `COMMIT` in `Dockerfile` (`unknown` outside an image build). |

### Label values

- Question `view`: `overview`, `year`, `host`, `explore`, `suggest`, `status`, `talkers`, `edges`.
- Question `source`: `raw`, `hourly`, `zone`.
- Failure `code`: `timeout`, `busy`, `too_much_memory`, `too_many_rows`, `unreachable`, `refused`, `other`. Client cancellations are not counted as failures. A failed question is not in `heavyflow_question_seconds`: look at both, or timeouts make the times look good.
- Page `view`: `mix`, `explore`, `host`, `year`.
- Page `device`: `phone` (viewport width <= 736 px) or `wide`.
- `table`: `default.flows`, `heavyflow.endpoint_hourly`, `heavyflow.zone_hourly`, `heavyflow.exporter_hourly` (and any other MergeTree table in `heavyflow` that `heavyflow_reader` can read).

## Refresh and staleness

When `HEAVY_FLOW_METRICS_PORT` is set, the app refreshes table sizes and the newest flow timestamp in the background at most once every 60 seconds, with a 5-second timeout. A scrape of `/metrics` only reads memory and never runs a ClickHouse query.

If a refresh fails, the site keeps working, `heavyflow_refresh_ok` becomes `0`, and `heavyflow_refresh_timestamp_seconds` stops moving. Before the first successful refresh, table and newest-flow series are omitted instead of reporting zero.

## Page time

After the first drawing of a view, the page sends one `GET /api/felt?view=...&device=...&ms=...` request with `view`, `device` (`phone` or `wide`) and integer `ms` (`0` to `300000`). Anything else is refused with 422. Valid requests return 204 and never touch ClickHouse. The page ignores any error from `/api/felt` so it never delays or breaks a view.
