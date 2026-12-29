# Changelog

## [0.1.0] - 2026-12-29

Initial public release of Heavy Flow.

- Docker Compose stack running unmodified Akvorado, Apache Kafka, ClickHouse, and Heavy Flow (`compose.yaml`).
- Browser-based first-run setup with one-time console code, device discovery, and network naming.
- Local accounts, optional OIDC sign-in (PKCE S256), optional trusted-proxy sign-in, and read-only API tokens.
- Mix, Explore, Host, and Year views backed by hourly ClickHouse rollups (`endpoint_hourly`, `zone_hourly`, `exporter_hourly`) and classified raw flows (`flows_counted`).
- Explicit counting rules for switches, routers, and hypervisors to avoid silent double-counting, plus honest missing-data and sampling-error reporting.
- Verified nightly backups, browser restore with automatic safety backup, and hour-by-hour history rebuilds.
- External read-only mode kept when `HEAVY_FLOW_STATE_DIR` is unset, with standalone SQL scripts in `sql/`.
- Optional HTTPS with Caddy, turned on with two lines in `.env`.
- A read-only demo with a year of made-up traffic (`demo.yaml`).

Not tried yet:

- A real ARM machine such as a Raspberry Pi. The arm64 images were only started in an emulator, where adding a device did not finish.
- A certificate from Let's Encrypt itself. It was tested against a local test server.
- The steps for trusting a home certificate on Windows, macOS, iPhone, and Android.
- Every device marked "From the maker's documentation" in `docs/devices.md`.
