"""Local state for one web process. Only explicit settings go into revisions."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import secrets
import sqlite3
from collections import OrderedDict
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.config import Settings
from app.hosts import parse_address, plain_name


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True, allow_inf_nan=False)


Name = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[^\s,\x00-\x1f]+$")]
Role = Literal["admin", "viewer"]


class FieldError(ValueError):
    """A safe message at a known path. Never include rejected input."""

    def __init__(self, path, message):
        self.path = path
        super().__init__(message)


def label(value):
    if not plain_name(value):
        raise ValueError("Invalid name")
    return value


def address(value):
    return str(parse_address(value))


Label = Annotated[str, AfterValidator(label)]
Address = Annotated[str, AfterValidator(address)]


def network_key(identifier):
    return "hf:" + digest(identifier)[:32]


class Network(Model):
    id: Name
    name: Label
    cidrs: list[str] = []
    site: str = Field("", max_length=100, pattern=r"^[^\x00-\x1f]*$")
    kind: Literal["vms", "pods", "normal"] = "normal"

    @property
    def key(self):
        return network_key(self.id)


class Device(Model):
    id: Name
    address: Address
    name: Label
    role: Literal["switch", "gateway", "hypervisor"]
    enabled: bool = False
    rate_mode: Literal["reported", "fallback", "override"] = "reported"
    rate: int | None = Field(None, ge=1, le=4294967295)


class Host(Model):
    name: Label
    addresses: list[Address] = Field(min_length=1)
    network: Name | None = None


class Owner(Model):
    device: Name
    start: str = Field(alias="from", pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:00:00Z$")

    @field_validator("start")
    @classmethod
    def hour(cls, value):
        datetime.fromisoformat(value)
        return value


class Inside(Owner):
    networks: list[Name] = Field(min_length=1)


class Counting(Model):
    main: list[Owner] = []
    separate: bool = False
    internet: Owner | None = None
    inside: list[Inside] = []

    def entries(self):
        for i, owner in enumerate(self.main):
            yield f"counting.main.{i}", owner, ("switch", "gateway")
        if self.internet:
            yield "counting.internet", self.internet, ("gateway",)
        for i, owner in enumerate(self.inside):
            yield f"counting.inside.{i}", owner, ("hypervisor",)

    def check(self, devices, networks):
        owners = set()
        for path, owner, roles in self.entries():
            device = devices.get(owner.device)
            if not device or not device.enabled:
                raise FieldError(path + ".device", "Choose a device that is enabled.")
            if owner.device in owners:
                raise FieldError(path + ".device", "This device already counts traffic. Do not count it twice.")
            owners.add(owner.device)
            if device.role not in roles:
                raise FieldError(path + ".device", "This traffic needs a " + " or ".join(roles) + ".")
            if isinstance(owner, Inside):
                if len(set(owner.networks)) != len(owner.networks):
                    raise FieldError(path + ".networks", "Count each network only once on this host.")
                for i, key in enumerate(owner.networks):
                    if key not in networks or networks[key].kind not in ("vms", "pods"):
                        raise FieldError(f"{path}.networks.{i}", "Choose an existing VM or pod network.")
        if len(self.main) > 1 and not self.separate:
            raise FieldError("counting.separate", "These devices could count the same packet twice. Confirm they see separate traffic.")

    def check_starts(self, previous, now):
        # Old rules must remain readable after the hour passes, including on restart.
        old = {(roles, entry.device): entry for _, entry, roles in previous.entries()}
        hour = now.replace(minute=0, second=0, microsecond=0)
        # The first device counts from the current hour, and so does one that takes over from it within that hour.
        first = "main" not in previous.model_fields_set or (
            previous.main and all(datetime.fromisoformat(x.start) == hour for x in previous.main))
        # Owners already on duty can keep their original start. All new or
        # still scheduled main owners must take over as a group.
        starts = {x.start for x in self.main if x not in previous.main or datetime.fromisoformat(x.start) > hour}
        if self.main != previous.main and len(starts) > 1:
            raise FieldError("counting.main", "Use one handover hour for all new main devices.")
        for path, entry, roles in self.entries():
            earliest = hour if first and path.startswith("counting.main.") else now
            if entry != old.get((roles, entry.device)) and datetime.fromisoformat(entry.start) < earliest:
                raise FieldError(path + ".from", "Start a new rule at the next full UTC hour or later.")


class Keep(Model):
    raw_days: int = Field(30, ge=1)
    endpoint_days: int = Field(365, ge=1)
    zone_days: int = Field(1825, ge=1, le=18250)


class Backup(Model):
    enabled: bool = True
    at: str = Field("04:20", pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    keep: int = Field(14, ge=1, le=100)


class Names(Model):
    providers: bool = True


class Alerts(Model):
    url: str = Field("", repr=False)
    kinds: list[Literal["silent", "empty", "disk", "backup", "new_device", "rate"]] = []

    @field_validator("url")
    @classmethod
    def webhook(cls, value):
        if value:
            parts = split_url(value)
            if (parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.fragment
                    or parts.port == 0 or "\\" in value or " " in value or not value.isascii() or not value.isprintable()):
                raise ValueError("Invalid webhook")
        return value


class Updates(Model):
    check: bool = False


class Session(Model):
    idle: int = Field(1800, ge=60, le=86400)
    max: int = Field(43200, ge=60, le=604800)
    external_max: int = Field(3600, ge=60, le=86400)


class Login(Model):
    failures: int = Field(5, ge=1, le=20)
    window: int = Field(900, ge=60, le=3600)
    max_delay: int = Field(900, ge=1, le=900)


class Proxy(Model):
    enabled: bool = False
    trusted_peer: list[Address] = []
    user_header: str = Field("X-Authentik-Username", pattern=r"^[Xx]-[a-zA-Z0-9-]{1,80}$")
    admins: list[Name] = []


class OIDC(Model):
    enabled: bool = False
    issuer: str = ""
    client_id: str = ""
    secret: str = Field("", repr=False)
    groups_claim: Name = "groups"
    admin_groups: list[Label] = []
    viewer_groups: list[Label] = []

    def ready(self):
        return self.issuer and self.client_id and (self.admin_groups or self.viewer_groups)

    def fingerprint(self):
        return digest(self.model_dump_json(exclude={"enabled"}))


def split_url(value):
    parts = urlsplit(value)
    if "[" in parts.netloc:
        ipaddress.IPv6Address(parts.hostname)
    return parts


def url(value):
    parts = split_url(value)
    if (not parts.hostname or parts.username is not None or parts.query or parts.fragment
            or not value.isascii() or any(c in value for c in "\\?#") or not value.isprintable()
            or " " in value or parts.port == 0):
        raise ValueError("Invalid URL")
    return parts


class Config(Model):
    _labels: dict[str, str] = {}  # Last names, not settings or active ranges.
    timezone: str = "UTC"
    max_seconds: int = Field(30, ge=1, le=60)
    max_memory_bytes: int = Field(800_000_000, ge=50_000_000, le=1_500_000_000)
    max_queries: int = Field(3, ge=2, le=6)
    session: Session = Session()
    login: Login = Login()
    proxy: Proxy = Proxy()
    oidc: OIDC = OIDC()
    networks: list[Network] = []
    devices: list[Device] = []
    hosts: list[Host] = []
    counting: Counting = Counting()
    keep: Keep = Keep()
    backup: Backup = Backup()
    names: Names = Names()
    alerts: Alerts = Alerts()
    updates: Updates = Updates()

    @field_validator("timezone")
    @classmethod
    def zone(cls, value):
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError:
            raise ValueError("Unknown time zone") from None
        return value

    @model_validator(mode="after")
    def consistent(self):
        if self.session.idle > self.session.max:
            raise FieldError("session.idle", "Idle timeout exceeds session life.")
        try:
            if self.oidc.issuer and url(self.oidc.issuer).scheme != "https":
                raise ValueError
        except ValueError:
            raise FieldError("oidc.issuer", "Use an HTTPS issuer URL.") from None
        if self.oidc.enabled and not self.oidc.ready():
            raise FieldError("oidc.enabled", "Supply an issuer, client id and at least one group.")
        peers = self.proxy.trusted_peer
        if len(peers) != len(set(peers)) or (self.proxy.enabled and not peers):
            raise FieldError("proxy.trusted_peer", "List the proxy addresses once each.")
        if self.proxy.user_header.lower().startswith(("x-forwarded-", "x-csrf-")):
            raise FieldError("proxy.user_header", "Use a dedicated identity header.")
        if self.keep.raw_days > self.keep.endpoint_days or self.keep.endpoint_days > self.keep.zone_days:
            raise FieldError("keep.endpoint_days", "Keep hourly history at least as long as flows and no longer than network totals.")
        if len(set(self.alerts.kinds)) != len(self.alerts.kinds):
            raise FieldError("alerts.kinds", "Select each alert only once.")
        self.inventory()
        return self

    def inventory(self):
        def unique(items, key, path):
            if key in items:
                raise FieldError(path, "This value is already in use.")
            items.add(key)

        networks, devices = {}, {}
        names, device_names, addresses, exporters = set(), set(), set(), set()
        ranges = set()
        for i, network in enumerate(self.networks):
            path = f"networks.{i}"
            if network.id in networks:
                raise FieldError(path + ".id", "Each network needs its own id.")
            if network.name.casefold() in {"internet", "non-ip", "link-local", "multicast", "unmapped"}:
                raise FieldError(path + ".name", "Choose a name that is not a built-in traffic class.")
            networks[network.id] = network
            unique(names, network.name.casefold(), path + ".name")
            for j, text in enumerate(network.cidrs):
                field = f"{path}.cidrs.{j}"
                try:
                    if "/" not in text or "%" in text:
                        raise ValueError
                    prefix = ipaddress.ip_network(text)
                    if getattr(prefix.network_address, "ipv4_mapped", None):
                        raise ValueError
                except ValueError:
                    raise FieldError(field, "Enter a network address and prefix length, such as 192.0.2.0/24.") from None
                if prefix in ranges:
                    raise FieldError(field, "This exact range already has a network.")
                ranges.add(prefix)
        for i, device in enumerate(self.devices):
            path = f"devices.{i}"
            if device.id in devices:
                raise FieldError(path + ".id", "Each device needs its own id.")
            devices[device.id] = device
            unique(device_names, device.name.casefold(), path + ".name")
            unique(exporters, device.address, path + ".address")
            if (device.rate_mode == "reported") != (device.rate is None):
                raise FieldError(path + ".rate", "Leave the reported rate blank. For fallback or override, enter a positive rate.")
        for i, host in enumerate(self.hosts):
            unique(names, host.name.casefold(), f"hosts.{i}.name")
            if host.network and host.network not in networks:
                raise FieldError(f"hosts.{i}.network", "Choose an existing network.")
            for j, addr in enumerate(host.addresses):
                unique(addresses, addr, f"hosts.{i}.addresses.{j}")
        self.counting.check(devices, networks)
        self.host_file()

    def host_file(self):
        from app.hosts import parse_host_file

        names = {n.id: n.name for n in self.networks}
        return parse_host_file({
            "hosts": [dict(name=h.name, addresses=h.addresses, network=names.get(h.network, "")) for h in self.hosts],
            "networks": {n.name: dict(cidrs=n.cidrs) for n in self.networks},
            "exporters": {d.address: dict(name=d.name, exports=d.enabled) for d in self.devices},
        })

    def coverage(self):
        names = {d.id: d.name for d in self.devices}
        rules = self.counting
        parts = []
        if rules.main:
            parts.append("Main traffic: " + ", ".join(names[r.device] for r in rules.main))
        if rules.internet:
            parts.append("Internet: " + names[rules.internet.device])
        if rules.inside:
            parts.append("Within hosts: " + ", ".join(names[r.device] for r in rules.inside))
        if not parts:
            return "No device is set to count traffic."
        return "Current counting rules: " + "; ".join(parts) + ". Traffic these devices miss is not counted."

    def remember_names(self, db, archive=None):
        if archive:
            db.executemany("INSERT OR IGNORE INTO network_labels VALUES(?,?)", archive._labels.items())
        if self.networks:
            db.executemany("INSERT OR REPLACE INTO network_labels VALUES(?,?)", ((n.id, n.name) for n in self.networks))

    def apply(self, settings: Settings) -> Settings:
        labels = {n.key: n.name for n in self.networks}
        for identifier, name in self._labels.items():
            key = network_key(identifier)
            if key not in labels:
                # Reusing a name must not merge two tracks.
                if name in labels.values():
                    name = f"{name[:76]} (retired {key[3:11]})"
                labels[key] = name
        return replace(settings, timezone=self.timezone, max_seconds=self.max_seconds,
                       network_names=tuple(labels.items()),
                       providers=self.names.providers, coverage=self.coverage(),
                       max_memory_bytes=self.max_memory_bytes, max_queries=self.max_queries)


def flat(config):
    values = {}
    for key, value in config.model_dump(by_alias=True).items():
        if isinstance(value, dict):
            values.update({f"{key}.{k}": v for k, v in value.items()})
        else:
            values[key] = value
    return values


DEFAULTS = flat(Config())
MASK = "********"
SECRETS = {"oidc.secret", "alerts.url"}
HTTPS_ONLY = ("oidc.enabled", "proxy.enabled")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def enqueue(db, kind, version, args):
    prerequisite = None
    if kind == "rebuild":
        # Two consecutive POSTs can straddle completion (even failure) of the
        # backup. Bind by id, not by whether it happens to be running now.
        last = db.execute("""SELECT id,kind FROM jobs WHERE version=? AND kind IN ('backup','rebuild','restore')
                             AND json_extract(args,'$.scheduled') IS NULL ORDER BY id DESC LIMIT 1""", (version,)).fetchone()
        prerequisite = last[0] if last and last[1] == "backup" else enqueue(db, "backup", version, {})
    return db.execute("INSERT INTO jobs(kind,version,args,prerequisite) VALUES(?,?,?,?)",
                      (kind, version, json.dumps(args), prerequisite)).lastrowid


def audit(db, actor, action, target="", *, admin=True):
    db.execute("INSERT INTO audit(created,actor,action,target,admin) VALUES(unixepoch(),?,?,?,?)", (actor, action, target, admin))


def setup_code(db):
    code = secrets.token_urlsafe(16)
    db.execute("DELETE FROM setup")
    db.execute("INSERT INTO setup VALUES(?,unixepoch()+900)", (digest(code),))
    return code


MIGRATIONS = ["""
CREATE TABLE migration(version INTEGER PRIMARY KEY, checksum TEXT NOT NULL, schema_hash TEXT NOT NULL);
CREATE TABLE config(version INTEGER PRIMARY KEY, created INTEGER, actor TEXT, document TEXT NOT NULL);
INSERT INTO config VALUES(1,unixepoch(),'system','{}');
CREATE TABLE audit(created INTEGER, actor TEXT, action TEXT, target TEXT);
CREATE TABLE setup(digest TEXT PRIMARY KEY, expires INTEGER);
CREATE TABLE users(login TEXT PRIMARY KEY, password TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('admin','viewer')), enabled INTEGER NOT NULL CHECK(enabled IN (0,1)));
CREATE TABLE sessions(id TEXT PRIMARY KEY, csrf TEXT, kind TEXT, name TEXT, role TEXT, expires INTEGER, seen INTEGER);
CREATE TABLE tokens(id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT REFERENCES users(login) ON DELETE CASCADE, name TEXT, digest TEXT UNIQUE, expires INTEGER);
CREATE TABLE attempts(key TEXT PRIMARY KEY, failures INTEGER, until INTEGER, expires INTEGER);
CREATE TABLE pending(state TEXT PRIMARY KEY, browser TEXT UNIQUE REFERENCES sessions(id) ON DELETE CASCADE, nonce TEXT, verifier TEXT, version INTEGER, testing INTEGER, expires INTEGER);
CREATE TABLE policy(id INTEGER PRIMARY KEY, binding TEXT, tested TEXT);
INSERT INTO policy VALUES(1,'','');
""", """
CREATE TABLE browsers(id TEXT PRIMARY KEY, login TEXT REFERENCES users(login) ON DELETE CASCADE, expires INTEGER);
ALTER TABLE audit ADD COLUMN admin INTEGER NOT NULL DEFAULT 1;
CREATE INDEX audit_role ON audit(admin);
CREATE INDEX sessions_identity ON sessions(kind,name);
DELETE FROM attempts;
UPDATE config SET document=json_remove(document,'$."oidc.secret"','$."alerts.url"') WHERE version<(SELECT max(version) FROM config);
""", """
DROP TABLE pending;
DELETE FROM sessions WHERE kind='guest';
CREATE TABLE pending(state TEXT PRIMARY KEY, browser TEXT NOT NULL, nonce TEXT, verifier TEXT, version INTEGER, testing INTEGER, expires INTEGER);
CREATE INDEX pending_browser ON pending(browser);
""", """
ALTER TABLE sessions ADD COLUMN shown TEXT NOT NULL DEFAULT '';
""", """
CREATE TABLE jobs(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, version INTEGER, args TEXT,
    state TEXT DEFAULT 'waiting', step TEXT DEFAULT '', percent INTEGER, started INTEGER, error TEXT);
CREATE TABLE worker(id INTEGER PRIMARY KEY, updated INTEGER, snapshot TEXT);
INSERT INTO worker VALUES(1,0,'{}');
ALTER TABLE jobs ADD COLUMN tries INTEGER NOT NULL DEFAULT 0;
ALTER TABLE jobs ADD COLUMN retry_at INTEGER;
ALTER TABLE jobs ADD COLUMN safety TEXT;
ALTER TABLE jobs ADD COLUMN prerequisite INTEGER;
""", """
DROP TABLE pending;
CREATE TABLE oidc_used(state TEXT PRIMARY KEY, expires INTEGER NOT NULL);
""", """
CREATE TABLE network_labels(id TEXT PRIMARY KEY, name TEXT NOT NULL);
INSERT OR REPLACE INTO network_labels
SELECT json_extract(n.value,'$.id'),json_extract(n.value,'$.name')
FROM config c,json_each(c.document,'$.networks') n ORDER BY c.version;
"""]


def guest_key(path):
    # Store startup holds the database write lock across key creation and repair.
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise RuntimeError("Invalid guest key")
    if path.exists() and path.stat().st_size == 32:
        path.chmod(0o600)
        return path.read_bytes()
    key = secrets.token_bytes(32)
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            file.write(key)
            file.flush()
            os.fsync(file.fileno())
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
    return key


def schema_hash(db):
    rows = db.execute("SELECT name,sql FROM sqlite_schema WHERE sql IS NOT NULL ORDER BY name")
    return digest(json.dumps([tuple(row) for row in rows]))


def default_gateways():
    """On a Docker bridge the default router may stand for every remote client."""
    result = set()
    for name in ("route", "ipv6_route"):
        path = Path("/proc/net") / name
        if not path.exists():
            continue
        for line in path.read_text().splitlines():
            parts = line.split()
            if name == "route" and parts[1] == "00000000" and int(parts[3], 16) & 2:
                result.add(str(ipaddress.ip_address(bytes.fromhex(parts[2])[::-1])))
            if name == "ipv6_route" and parts[1] == "00" and int(parts[4], 16):
                result.add(str(ipaddress.ip_address(bytes.fromhex(parts[4]))))
    return result


class Store:
    def __init__(self, directory: str):
        folder = Path(directory)
        self.path = folder / "heavy-flow.sqlite3"
        self.origin = os.environ.get("HEAVY_FLOW_WEB__ORIGIN", "")
        self.locks, self.env = {}, {}
        self.failed_log = OrderedDict()
        self.gateways = default_gateways()
        try:
            parts = url(self.origin) if self.origin else None
            self.tls = bool(parts and parts.scheme == "https")
            if parts and (parts.path or parts.scheme not in ("https", "http")):
                raise ValueError
            self.host = parts.netloc if parts else None
            helpers = json.loads(os.environ.get("HEAVY_FLOW_WEB__TLS_HELPER", "[]"))
            if not isinstance(helpers, list) or not all(isinstance(p, str) for p in helpers):
                raise ValueError
            self.helpers = {address(p) for p in helpers}
            self.warned_gateway = self.warned_http = False
            if self.helpers & self.gateways:
                self.ignore_gateway()
                self.helpers -= self.gateways
            if self.helpers and not self.tls:
                raise ValueError
            for key, default in DEFAULTS.items():
                var = "HEAVY_FLOW_" + key.replace(".", "__").upper()
                if var in os.environ:
                    raw = os.environ[var]
                    self.env[key] = raw if isinstance(default, str) else json.loads(raw)
                    self.locks[key] = var
        except ValueError:
            raise RuntimeError("Invalid managed environment or web origin") from None
        if folder.is_symlink() or not str(directory).strip() or folder.resolve() in (Path.cwd(), Path("/")):
            raise RuntimeError("Use a dedicated local state directory")
        folder.mkdir(mode=0o700, exist_ok=True)
        marker = folder / ".installed"
        fresh = not self.path.exists()
        if fresh:
            if marker.exists() or any(folder.glob(self.path.name + "-*")):
                raise RuntimeError("Missing managed database. Restore the state directory.")
            if any(folder.iterdir()):
                raise RuntimeError("Use an empty directory for new managed state")
            try:
                config = self.resolve({})
                if config.oidc.enabled:
                    raise ValueError
            except ValueError:
                raise RuntimeError("Invalid managed environment") from None
            folder.chmod(0o700)
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        elif self.path.is_symlink() or not self.path.is_file() or not self.path.stat().st_size:
            raise RuntimeError("Damaged managed database. Restore the state directory.")
        if not fresh and marker.is_file() and not marker.is_symlink():
            folder.chmod(0o700)
            marker.chmod(0o600)
        for file in (self.path, *folder.glob(self.path.name + "-*")):
            if file.is_symlink() or not file.is_file() or file.stat().st_nlink != 1:
                raise RuntimeError("Unsafe managed database file")
            file.chmod(0o600)
        try:
            with closing(self.connect()) as db:
                preview = False
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version > len(MIGRATIONS):
                    raise RuntimeError("Managed database is newer than this version of Heavy Flow")
                if not fresh:
                    if not version or not marker.is_file() or marker.is_symlink() or db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise ValueError
                    if db.execute("PRAGMA foreign_key_check").fetchone():
                        raise ValueError
                    if db.execute("SELECT schema_hash FROM migration WHERE version=?", (version,)).fetchone()[0] != schema_hash(db):
                        raise ValueError
                    checks = [tuple(row) for row in db.execute("SELECT version,checksum FROM migration ORDER BY version")]
                    # Collector previews put jobs at v2 and then v3. Move only
                    # those exact schemas, never an unrecognized migration.
                    jobs = MIGRATIONS[4]
                    preview = (checks == [(1, digest(MIGRATIONS[0])), (2, digest(jobs.split("ALTER TABLE jobs", 1)[0]))]
                               or checks == [(1, digest(MIGRATIONS[0])), (2, digest(MIGRATIONS[1])), (3, digest(jobs))])
                    if not preview and checks != [(i+1, digest(sql)) for i, sql in enumerate(MIGRATIONS[:version])]:
                        raise ValueError
            with self.transaction() as db:
                if version != db.execute("PRAGMA user_version").fetchone()[0]:
                    raise RuntimeError("State changed during startup. Retry.")
                if preview:
                    db.execute("DELETE FROM migration WHERE version=?", (version,))
                    version -= 1
                    for table in ("jobs", "worker"):
                        db.execute(f"CREATE TEMP TABLE old_{table} AS SELECT * FROM {table}")
                        db.execute(f"DROP TABLE {table}")
                for i, sql in enumerate(MIGRATIONS[version:], version + 1):
                    for statement in sql.strip().split(";\n"):
                        db.execute(statement)
                    db.execute("INSERT INTO migration VALUES(?,?,?)", (i, digest(sql), schema_hash(db)))
                    db.execute(f"PRAGMA user_version={i}")
                if preview:
                    db.execute("DELETE FROM worker")
                    db.execute("INSERT INTO worker SELECT * FROM old_worker")
                    if version == 1:
                        db.execute("INSERT INTO jobs(id,kind,version,args,state,step,percent,started,error) SELECT * FROM old_jobs")
                    else:
                        db.execute("INSERT INTO jobs SELECT * FROM old_jobs")
                code = setup_code(db) if fresh else None
                admins = db.execute("SELECT count(*) FROM users WHERE role='admin' AND enabled").fetchone()[0]
                setup = db.execute("SELECT count(*) FROM setup").fetchone()[0]
                if setup != int(not admins) or (setup and db.execute("SELECT 1 FROM users").fetchone()):
                    raise ValueError
                rows = db.execute("SELECT version,document FROM config ORDER BY version")
                for index, (number, document) in enumerate(rows, 1):
                    if number != index:
                        raise ValueError
                    self.validate(json.loads(document))
                _, _, config = self.current(db)
                config.remember_names(db)  # Includes networks supplied by the environment.
                self.policy(db, config)
                self.guest_key = guest_key(folder / "guest.key")
            with closing(self.connect()) as db:
                if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                    raise ValueError
            if fresh:
                marker.touch(mode=0o600, exist_ok=False)
                print(f"Heavy Flow setup code (15 minutes): {code}", flush=True)
        except (sqlite3.Error, ValueError, TypeError, KeyError):
            raise RuntimeError("Damaged managed database or invalid settings. Check environment and restore if needed.") from None

    def connect(self, timeout=3):
        db = sqlite3.connect(self.path.absolute().as_uri() + "?mode=rw", uri=True, timeout=timeout, isolation_level=None)
        db.row_factory = sqlite3.Row
        return db

    @contextmanager
    def transaction(self, write=True, *, timeout=3):
        with closing(self.connect(timeout)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    @staticmethod
    def validate(values):
        if not isinstance(values, dict):
            raise ValueError("Invalid settings document")
        nested = {}
        for key, value in values.items():
            if key not in DEFAULTS:
                raise ValueError("Unknown setting")
            parent, _, child = key.partition(".")
            if child:
                nested.setdefault(parent, {})[child] = value
            else:
                nested[key] = value
        # An explicit value may rely on a companion supplied by the environment.
        return nested

    def ignore_gateway(self):
        if not self.warned_gateway:
            logging.getLogger(__name__).warning("Ignoring default gateway in trusted addresses: it can represent every client.")
            self.warned_gateway = True

    def resolve(self, stored, *, saving=False):
        config = Config.model_validate(self.validate(stored | self.env))
        if self.gateways.intersection(config.proxy.trusted_peer):
            if saving:
                raise FieldError("proxy.trusted_peer", "The default gateway can represent every client. Choose the proxy's own address.")
            self.ignore_gateway()
            config.proxy.trusted_peer = [peer for peer in config.proxy.trusted_peer if peer not in self.gateways]
            if not config.proxy.trusted_peer:
                config.proxy.enabled = False
        if not self.tls and (config.proxy.enabled or config.oidc.enabled):
            # HTTPS was turned off, or a backup came from a site that had it. Local accounts must still get in.
            if not self.warned_http:
                logging.getLogger(__name__).warning("Single sign-on is off: it requires HTTPS.")
                self.warned_http = True
            config.proxy.enabled = config.oidc.enabled = False
        return config

    def current(self, db):
        version, document = db.execute("SELECT version,document FROM config ORDER BY version DESC LIMIT 1").fetchone()
        stored = json.loads(document)
        config = self.resolve(stored)
        if db.execute("PRAGMA user_version").fetchone()[0] >= 7:
            config._labels = dict(db.execute("SELECT id,name FROM network_labels"))
        else:  # Backups made before the label registry.
            config._labels = dict(db.execute("""SELECT json_extract(n.value,'$.id'),json_extract(n.value,'$.name')
                                                FROM config c,json_each(c.document,'$.networks') n ORDER BY c.version"""))
        return version, stored, config

    def policy(self, db, config, preview=False):
        binding = digest(self.origin + json.dumps(sorted(self.helpers)) + config.model_dump_json(include={"login", "session", "proxy", "oidc"}))
        old, tested = db.execute("SELECT binding,tested FROM policy WHERE id=1").fetchone()
        if config.oidc.enabled and tested != config.oidc.fingerprint():
            raise FieldError("oidc.enabled", "Test the provider before enabling it.")
        if old != binding and not preview:
            db.execute("DELETE FROM sessions")
            db.execute("UPDATE policy SET binding=?", (binding,))

    def describe(self, stored):
        result = {}
        for key, value in flat(self.resolve(stored)).items():
            lock = self.locks.get(key)
            result[key] = {"value": MASK if key in SECRETS and value else value,
                           "source": "environment" if lock else "stored" if key in stored else "default",
                           "locked": bool(lock), "variable": lock}
        return result

    def save(self, db, actor, version, changes, preview):
        current, stored, before = self.current(db)
        if version != current:
            raise Conflict
        if not changes or changes.keys() - DEFAULTS.keys():
            raise FieldError("changes", "Choose one or more known settings.")
        for key in changes:
            if key in self.locks:
                raise FieldError(key, "This setting is locked by the environment.")
            if key in SECRETS and changes[key] in (MASK, ""):
                raise FieldError(key, "Omit an unchanged secret. Use null to clear it.")
        candidate = {k: v for k, v in (stored | changes).items() if v is not None}
        if not self.tls:
            for key in HTTPS_ONLY:
                if changes.get(key) is True:
                    raise FieldError(key, "Single sign-on requires HTTPS.")
                if key not in changes:
                    candidate.pop(key, None)  # Save it as Admin shows it. The provider may change before HTTPS returns.
        after = self.resolve(candidate, saving="proxy.trusted_peer" in changes or "proxy.enabled" in changes)
        now = datetime.now(timezone.utc)
        # Bootstrap only the first confirmed observer. Removing an owner must
        # never silently promote another device, even on an unrelated edit.
        eligible = [d for d in after.devices if d.enabled and d.role != "hypervisor"]
        first = (len(eligible) == 1 and not before.counting.main and not after.counting.internet
                 and "counting.main" not in stored and "counting.main" not in self.locks
                 and not any(d.enabled and d.role != "hypervisor" for d in before.devices))
        after.counting.check_starts(before.counting, now)
        if first and not after.counting.main:
            start = now.strftime("%Y-%m-%dT%H:00:00Z")
            candidate["counting.main"] = [{"device": eligible[0].id, "from": start}]
            changes = changes | {"counting.main": candidate["counting.main"]}
            after = self.resolve(candidate)
        provider_changed = (before.oidc.issuer, before.oidc.client_id) != (after.oidc.issuer, after.oidc.client_id)
        if provider_changed and before.oidc.secret and "oidc.secret" not in changes:
            raise FieldError("oidc.secret", "Replace or clear the secret when changing provider.")
        self.policy(db, after, preview)
        if not preview:
            for key in SECRETS.intersection(changes):
                if candidate.get(key) != stored.get(key):
                    db.execute("UPDATE config SET document=json_remove(document,?) WHERE json_type(document,?) IS NOT NULL",
                               (f'$."{key}"', f'$."{key}"'))
            db.execute("INSERT INTO config VALUES(?,?,?,?)", (version+1, int(now.timestamp()), actor, json.dumps(candidate)))
            after.remember_names(db)
            enqueue(db, "apply", version+1, {})
            audit(db, actor, "config", str(version+1))
        response = {"version": version + int(not preview), "settings": self.describe(candidate)}
        if preview:
            old = self.describe(stored)
            response["diff"] = {k: {"before": old[k], "after": response["settings"][k]} for k in changes}
        return response


class Conflict(Exception):
    pass
