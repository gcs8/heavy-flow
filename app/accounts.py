"""Opaque browser sessions, local accounts and read-only script credentials."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import hmac
import logging
import os
import secrets
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from typing import Annotated

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from pydantic import Field

from app.store import Model, Role, Store, audit, digest, setup_code

LoginName = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.-]{1,64}$")]
Password = Annotated[str, Field(min_length=12, max_length=512)]
HASHER = PasswordHasher()
DEVICE_LIFE = 90 * 86400
logger = logging.getLogger(__name__)
DUMMY = HASHER.hash(secrets.token_urlsafe())


class Credentials(Model):
    login: LoginName
    password: Password = Field(repr=False)


class Setup(Credentials):
    code: str = Field(repr=False)


class User(Credentials):
    role: Role = "viewer"


class Edit(Model):
    role: Role | None = None
    enabled: bool | None = None
    password: Password | None = Field(None, repr=False)


class Change(Model):
    current: str = Field(max_length=512, repr=False)
    password: Password = Field(repr=False)


class Token(Model):
    name: str = Field(min_length=1, max_length=64)
    days: int = Field(90, ge=1, le=365)


class Denied(Exception):
    pass


class Busy(Exception):
    pass


@dataclass(frozen=True)
class Session:
    id: str
    csrf: str
    kind: str
    name: str
    role: str
    shown: str = ""  # A readable name for the page only. Never compare or authorize with it.
    guest_until: int = 0

    @property
    def actor(self):
        return f"{self.kind}:{self.name}"

    def require(self, db, *, admin=False, local=False, idle=None):
        # Repeat the check after waiting for a write lock or an external service.
        if self.kind == "guest":
            if admin or local or self.guest_until <= time.time():
                raise Denied
            return
        if ((admin and self.role != "admin") or (local and self.kind != "local")
                or not db.execute("""SELECT 1 FROM sessions WHERE id=? AND expires>unixepoch()
                                   AND (? IS NULL OR seen>unixepoch()-?)""", (self.id, idle, idle)).fetchone()):
            raise Denied

    def end(self, db):
        if self.kind != "guest":
            db.execute("DELETE FROM sessions WHERE id=?", (self.id,))


def guest(key, cookie):
    payload, _, signature = cookie.rpartition(".")
    if not signature.isascii() or not secrets.compare_digest(signature, hmac.digest(key, payload.encode(), "sha256").hex()):
        return None
    expiry, csrf = payload.split(".")
    if int(expiry) > time.time():
        return Session(digest(cookie), csrf, "guest", "", "", guest_until=int(expiry))


def issue(db, config, previous, kind, name, role, csrf=None, shown=""):
    if previous:
        previous.require(db)
        previous.end(db)
    now = int(time.time())
    db.execute("DELETE FROM sessions WHERE expires<=? OR seen<=?", (now, now-config.session.idle))
    if kind == "proxy":
        db.execute("""DELETE FROM sessions WHERE rowid IN (SELECT rowid FROM sessions
                      WHERE kind='proxy' AND name=? ORDER BY rowid DESC LIMIT -1 OFFSET 19)""", (name,))
    life = config.session.max if kind == "local" else min(config.session.max, config.session.external_max)
    audit(db, f"{kind}:{name}", "sign-in", admin=role == "admin")
    cookie = secrets.token_urlsafe(32)
    session = Session(digest(cookie), csrf or secrets.token_urlsafe(32), kind, name, role, shown)
    db.execute("INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?)", (session.id, session.csrf, kind, name, role, now+life, now, shown))
    return session, cookie


def browser(store, cookie, socket_peer, headers, start, get):
    with store.transaction(write=False) as db:
        _, _, config = store.current(db)
        row = db.execute("""SELECT id,csrf,kind,name,role,shown,seen FROM sessions
                            WHERE id=? AND expires>unixepoch() AND seen>unixepoch()-?""", (digest(cookie), config.session.idle)).fetchone()
        session = Session(*row[:6]) if row else guest(store.guest_key, cookie)
        setup = bool(db.execute("SELECT 1 FROM setup").fetchone())
    proxy = config.proxy
    name = None
    if proxy.enabled and socket_peer in proxy.trusted_peer and not setup:
        values = headers.getlist(proxy.user_header)
        if values:
            name = values[0]
            if len(values) != 1 or not 0 < len(name) <= 100 or not name.isprintable() or name != name.strip() or "," in name:
                raise Denied
    if session and session.kind == "proxy" and session.name != name:
        session = None
    new = None
    if get and name and (not session or session.kind == "guest"):
        # Only persist this identity once the GET actually succeeds.
        session = Session("", secrets.token_urlsafe(32), "proxy", name, "admin" if name in proxy.admins else "viewer")
    elif not session and start:
        payload = f"{int(time.time())+600}.{secrets.token_urlsafe(32)}"
        new = payload + "." + hmac.digest(store.guest_key, payload.encode(), "sha256").hex()
        session = guest(store.guest_key, new)
    # A page that only asks for news does not count as somebody being there.
    elif session and row and "x-background" not in headers:
        touch(store, session.id, row["seen"], config.session.idle)
    return session, new, setup, config


def touch(store, session_id, seen, idle):
    interval = min(60, idle / 2)
    if seen <= time.time() - interval:
        with suppress(sqlite3.OperationalError), store.transaction(timeout=0) as db:
            db.execute("UPDATE sessions SET seen=unixepoch() WHERE id=? AND seen<=unixepoch()-?", (session_id, interval))


def accept_proxy(store, session, config):
    with store.transaction() as db:
        if store.current(db)[2].proxy != config.proxy:
            raise Denied
        return issue(db, config, None, "proxy", session.name, session.role, session.csrf)[1]


def buckets(db, login, peer, device):
    pair = f"pair:{login}:"
    if device and db.execute("SELECT 1 FROM browsers WHERE login=? AND id=? AND expires>unixepoch()",
                             (login, digest(device))).fetchone():
        return (pair + "browser:" + digest(device),)
    return (pair + peer, "source:" + peer)


def check_limit(db, keys):
    if db.execute("SELECT 1 FROM attempts WHERE key IN (?,?) AND until>unixepoch() AND expires>unixepoch()",
                  (keys[0], keys[-1])).fetchone():
        raise Denied


def failed(store, keys, policy):
    with store.transaction() as db:
        now = int(time.time())
        db.execute("DELETE FROM attempts WHERE expires<=?", (now,))
        for key in keys:
            row = db.execute("SELECT failures FROM attempts WHERE key=?", (key,)).fetchone()
            n = row[0]+1 if row else 1
            delay = 0 if n < policy.failures else min(2 ** min(n-policy.failures, 10), policy.max_delay)
            db.execute("INSERT OR REPLACE INTO attempts VALUES(?,?,?,?)", (key, n, now+delay, now+policy.window))


_log_lock = threading.Lock()


def log_failure(store, peer, login):
    pair = peer, login
    with _log_lock:
        now = time.monotonic()
        recent = store.failed_log
        while recent and next(iter(recent.values())) <= now:
            recent.popitem(last=False)
        if pair in recent or len(recent) >= 4096:
            return
        if sum(address == peer and name is not None for address, name in recent) >= 20:
            pair = peer, None
            if pair in recent:
                return
        recent[pair] = now+60
    if pair[1] is None:
        logger.warning("more failures from %s", peer)
    else:
        logger.warning("Sign-in failed: address=%s account=%r", peer, login)


class Workers:
    """Two dedicated threads. Never queue several jobs for one key in the executor."""

    def __init__(self, name):
        self.pool = ThreadPoolExecutor(2, thread_name_prefix=name)
        self.lock = threading.Lock()
        self.running = set()

    async def submit(self, key, work, *args):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            with self.lock:
                if len(self.running) < 2 and key not in self.running:
                    future = self.pool.submit(work, *args)
                    self.running.add(key)
                    break
            await asyncio.sleep(0.025)
        else:
            raise Busy

        # Cancellation of the request cannot free a still-running thread.
        def release(_):
            with self.lock:
                self.running.remove(key)

        future.add_done_callback(release)
        return asyncio.wrap_future(future)

    async def run(self, key, work, *args):
        future = await self.submit(key, work, *args)
        return await future


def matches(hashed, password):
    try:
        return HASHER.verify(hashed, password)
    except VerificationError:
        return False


def precheck(store, session, login, peer, data, device):
    with store.transaction(write=False) as db:
        _, _, config = store.current(db)
        session.require(db, local=isinstance(data, Change), idle=config.session.idle)
        if isinstance(data, Setup):
            if not db.execute("SELECT 1 FROM setup WHERE digest=? AND expires>unixepoch()", (digest(data.code),)).fetchone():
                raise Denied
            return config, (), None
        keys = buckets(db, login, peer, device)
        check_limit(db, keys)
        user = db.execute("SELECT password,role,enabled FROM users WHERE login=?", (login,)).fetchone()
        return config, keys, user


def authenticate(store, session, login, peer, data, device):
    # Repeat the checks on the dedicated worker after waiting for admission.
    config, keys, user = precheck(store, session, login, peer, data, device)
    setup = isinstance(data, Setup)
    change = isinstance(data, Change)
    if not setup:
        valid = matches(user[0] if user else DUMMY, data.current if change else data.password)
        if not valid or not user or not user[2]:
            failed(store, keys, config.login)
            raise Denied
    if setup or change:
        password = HASHER.hash(data.password)
    with store.transaction() as db:
        session.require(db)
        if setup:
            if not db.execute("DELETE FROM setup WHERE digest=? AND expires>unixepoch()", (digest(data.code),)).rowcount:
                raise Denied
            db.execute("INSERT INTO users VALUES(?,?,'admin',1)", (login, password))
            audit(db, "setup", "create", login)
            role = "admin"
        else:
            if db.execute("SELECT password,role,enabled FROM users WHERE login=?", (login,)).fetchone() != user:
                raise Denied
            role = user[1]
            db.execute("DELETE FROM attempts WHERE key=?", (keys[0],))
        if change:
            reset(db, session.actor, login, password)
        remembered = secrets.token_urlsafe(32)
        db.execute("DELETE FROM browsers WHERE expires<=unixepoch() OR (login=? AND id=?)", (login, digest(device)))
        db.execute("""DELETE FROM browsers WHERE rowid IN (SELECT rowid FROM browsers
                      WHERE login=? ORDER BY rowid DESC LIMIT -1 OFFSET 19)""", (login,))
        db.execute("INSERT INTO browsers VALUES(?,?,unixepoch()+?)", (digest(remembered), login, DEVICE_LIFE))
        if change:
            return None, None, remembered
        return (*issue(db, config, session, "local", login, role), remembered)


def revoke(db, login, *, keep_tokens=False):
    db.execute("DELETE FROM sessions WHERE kind='local' AND name=?", (login,))
    if not keep_tokens:
        db.execute("DELETE FROM tokens WHERE owner=?", (login,))
    db.execute("DELETE FROM browsers WHERE login=?", (login,))
    prefix = f"pair:{login}:"
    db.execute("DELETE FROM attempts WHERE substr(key,1,?)=?", (len(prefix), prefix))


def reset(db, actor, login, password):
    db.execute("UPDATE users SET password=? WHERE login=?", (password, login))
    revoke(db, login)
    admin = db.execute("SELECT role FROM users WHERE login=?", (login,)).fetchone()[0] == "admin"
    audit(db, actor, "password", login, admin=admin)


def manage(store, session, login, edit):
    password = None
    if edit and edit.password:
        with store.transaction(write=False) as db:
            session.require(db, admin=True, idle=store.current(db)[2].session.idle)
        password = HASHER.hash(edit.password)
    with store.transaction() as db:
        session.require(db, admin=True)
        if isinstance(edit, User):
            db.execute("INSERT INTO users VALUES(?,?,?,1)", (login, password, edit.role))
            action = "create"
        else:
            if not db.execute("SELECT 1 FROM users WHERE login=?", (login,)).fetchone():
                raise ValueError
            if edit is None:
                db.execute("DELETE FROM users WHERE login=?", (login,))
                action = "delete"
            else:
                db.execute("UPDATE users SET role=coalesce(?,role),enabled=coalesce(?,enabled),password=coalesce(?,password) WHERE login=?",
                           (edit.role, edit.enabled, password, login))
                action = "update"
            if not db.execute("SELECT 1 FROM users WHERE role='admin' AND enabled").fetchone():
                raise ValueError("Keep a local admin")
            revoke(db, login, keep_tokens=edit is not None and edit.enabled is not None and not (edit.role or password))
        audit(db, session.actor, action, login)


def bearer(store, value):
    with store.transaction(write=False) as db:
        row = db.execute("SELECT owner FROM tokens JOIN users ON login=owner WHERE digest=? AND expires>unixepoch() AND enabled",
                         (digest(value),)).fetchone()
        if not row:
            raise Denied
        return Session("", "", "token", row[0], "viewer")


def recover():
    parser = argparse.ArgumentParser(description="Replace an unused setup code or reset a local admin password.")
    parser.add_argument("admin", nargs="?")
    args = parser.parse_args()
    directory = os.environ.get("HEAVY_FLOW_STATE_DIR")
    if not directory or not sys.stdin.isatty() or not sys.stdout.isatty() or not os.path.isfile(os.path.join(directory, "heavy-flow.sqlite3")):
        parser.error("Run inside the managed container with a terminal.")
    store = Store(directory)
    if args.admin:
        password = getpass.getpass("New password (12 to 512 characters): ")
        if not 12 <= len(password) <= 512 or password != getpass.getpass("Repeat: "):
            parser.error("Passwords must match and have 12 to 512 characters.")
        hashed = HASHER.hash(password)
    with store.transaction() as db:
        if args.admin:
            if not db.execute("SELECT 1 FROM users WHERE login=? AND role='admin' AND enabled", (args.admin,)).fetchone():
                parser.error("Choose an enabled local admin.")
            reset(db, "console", args.admin, hashed)
        else:
            if not db.execute("SELECT 1 FROM setup").fetchone():
                parser.error("Setup is complete. Supply an admin login.")
            code = setup_code(db)
            audit(db, "console", "replace setup code")
        db.execute("DELETE FROM attempts")
    if not args.admin:
        print(f"Heavy Flow setup code (15 minutes): {code}")


if __name__ == "__main__":
    recover()
