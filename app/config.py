from __future__ import annotations

import os
import re
from dataclasses import dataclass
from ipaddress import IPv4Address
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class Settings:
    clickhouse_url: str = "http://127.0.0.1:8123"
    clickhouse_user: str = "heavyflow_reader"
    clickhouse_password: str = ""
    hosts_file: str = ""
    timezone: str = "America/New_York"
    # Limits per query. sql/reader.sql sets the most that ClickHouse accepts.
    max_seconds: int = 30
    max_memory_bytes: int = 800_000_000
    max_queries: int = 3
    # Plain HTTP port for /metrics only. 0 (unset) leaves it off.
    metrics_port: int = 0
    network_names: tuple[tuple[str, str], ...] | None = None  # None only on the external site
    coverage: str = ""
    providers: bool = True

    def __post_init__(self) -> None:
        url = urlsplit(self.clickhouse_url)
        if url.scheme not in ("http", "https") or not url.hostname or "@" in url.netloc or url.query:
            raise ValueError("CLICKHOUSE_URL must look like http://host:8123, without a user or password")
        ZoneInfo(self.timezone)
        for name, low, high in (("max_seconds", 1, 60), ("max_memory_bytes", 50_000_000, 1_500_000_000), ("max_queries", 2, 6)):
            if not low <= getattr(self, name) <= high:
                raise ValueError(f"HEAVY_FLOW_{name.upper()} must be from {low} to {high}")
        if self.metrics_port and not 1 <= self.metrics_port <= 65535:
            raise ValueError("HEAVY_FLOW_METRICS_PORT must be from 1 to 65535")


def load_settings() -> Settings:
    env = os.environ
    password_file = env.get("CLICKHOUSE_PASSWORD_FILE", "")
    password = Path(password_file).read_text(encoding="utf-8").rstrip("\r\n") if password_file else env.get("CLICKHOUSE_PASSWORD", "")
    default = Settings()
    metrics_port = env.get("HEAVY_FLOW_METRICS_PORT", "").strip()
    return Settings(
        clickhouse_url=env.get("CLICKHOUSE_URL", default.clickhouse_url),
        clickhouse_user=env.get("CLICKHOUSE_USER", default.clickhouse_user),
        clickhouse_password=password,
        hosts_file=env.get("HEAVY_FLOW_HOSTS_FILE", ""),
        timezone=env.get("HEAVY_FLOW_TIMEZONE", default.timezone),
        max_seconds=int(env.get("HEAVY_FLOW_MAX_SECONDS", default.max_seconds)),
        max_memory_bytes=int(env.get("HEAVY_FLOW_MAX_MEMORY_BYTES", default.max_memory_bytes)),
        max_queries=int(env.get("HEAVY_FLOW_MAX_QUERIES", default.max_queries)),
        metrics_port=int(metrics_port) if metrics_port else 0,
    )


def own_authority(site: str) -> bool:
    """Whether Caddy signs for this name itself. No public authority gives out certificates for names at home."""
    if re.fullmatch(r"[0-9.]+", site):
        if not IPv4Address(site).is_private:
            raise SystemExit("HF_SITE_NAME: use a name instead of a public address.")
        return True
    label = "[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
    if len(site) > 253 or not re.fullmatch(rf"{label}(\.{label})*", site):
        raise SystemExit("HF_SITE_NAME: write only the name, in small letters, such as heavy-flow.lan. No https://, port or path.")
    return "." not in site or site.endswith((".lan", ".local", ".home.arpa", ".internal"))
