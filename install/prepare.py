"""Seed the private volumes and pass this image's schema to the native client."""
import hashlib
import os
from pathlib import Path
import re
import secrets


from app.collector import ACTIVE, render, replace
from app.config import own_authority
from app.store import Config


def password(path):
    if not path.exists():
        replace(path, secrets.token_hex(32).encode())
    value = path.read_bytes()
    if not re.fullmatch(rb"[a-f0-9]{64}", value):
        raise ValueError(f"invalid password file: {path}")
    return value


os.umask(0o077)
if site := os.environ.get("HF_SITE_NAME"):
    # First, so that a mistyped name stops the start before web or Caddy opens a port.
    replace(Path("/https/tls"), b"tls internal\n" if own_authority(site) else b"")
bootstrap = Path("/bootstrap")
password(bootstrap / "password")
admin = password(bootstrap / "orchestrator")
outlet = password(bootstrap / "outlet")
if not ACTIVE.exists():
    replace(ACTIVE, render(Config(), outlet.decode()))
reader = password(Path("/reader/password"))
replace(bootstrap / "reader.sha256", hashlib.sha256(reader).hexdigest().encode())
config = Path("/config/akvorado.yaml").read_bytes()
if config.count(b"@PASSWORD@") != 1:
    raise ValueError("expected @PASSWORD@ once in akvorado.yaml")
target = Path("/orchestrator/akvorado.yaml")
if target.exists():
    saved = re.search(rb"ttl: ([0-9]+h)", target.read_bytes())
    if saved:
        config = config.replace(b"ttl: 720h", b"ttl: " + saved[1])
replace(target, config.replace(b"@PASSWORD@", admin))
for name in ("rollup.sql", "classified.sql", "reader.sql"):
    replace(bootstrap / name, (Path("sql") / name).read_bytes())
