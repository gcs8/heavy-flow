"""Single writer for a managed install. The web process owns first-run setup."""

import fcntl
import hashlib
import http.client
import json
import os
import platform
import re
import sqlite3
import subprocess
import time
import urllib.request
from datetime import datetime, timedelta
from ipaddress import ip_address, ip_network
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from app import backup, counting
from app.collector import ACTIVE, ROOT, boot, digest, read, render, replace
from app.discovery import refresh
from app.oidc import https
from app.store import Keep, Store, enqueue


def ch(sql, **params):
    cmd = ["clickhouse", "client", "--host", "clickhouse", "--multiquery"]
    cmd.extend(f"--param_{k}={v}" for k, v in params.items())
    try:
        result = subprocess.run(cmd, input=sql, text=True, capture_output=True, timeout=180,
                                env={**os.environ, "CLICKHOUSE_PASSWORD": Path("/bootstrap/password").read_text()})
    except subprocess.TimeoutExpired:
        raise TimeoutError("Database operation timed out") from None
    if result.returncode:
        # The command can contain a password hash. Never print arguments or SQL.
        raise subprocess.CalledProcessError(result.returncode, "clickhouse client")
    return result.stdout.strip()


def claim(db):
    # A running job is ours after a restart: the process lock excludes a second worker.
    db.execute("""UPDATE jobs SET retry_at=NULL WHERE kind='apply' AND version<(SELECT max(version) FROM config)
                  AND state IN ('waiting','running')""")
    # A future hour does not own the writer. A running, interrupted or
    # manually retried operation still goes first, even if an older job is due.
    now = time.time()
    row = db.execute("""SELECT id,state,retry_at FROM jobs WHERE state IN ('running','waiting','attention')
                        AND NOT (state='waiting' AND tries=0 AND coalesce(retry_at,0)>?)
                        ORDER BY (state!='waiting' OR tries>0 OR (step!='' AND retry_at IS NULL)) DESC,id LIMIT 1""",
                     (now,)).fetchone()
    if row and row[1] != "attention" and not (now < (row[2] or 0) <= now + 300):
        return db.execute("""UPDATE jobs SET state='running',retry_at=NULL,started=coalesce(started,unixepoch())
                             WHERE id=? RETURNING *""", (row[0],)).fetchone()


def schedule(db, version, config, state):
    now = datetime.now(ZoneInfo(config.timezone))
    today = now.date().isoformat()
    state["backup_next"] = None
    for kind, enabled, at in [("providers", config.names.providers, "00:00"),
                              ("backup", config.backup.enabled, config.backup.at),
                              ("check_update", config.updates.check, "00:00")]:
        if kind == "backup" and db.execute("SELECT 1 FROM setup").fetchone():
            continue
        if enabled and now.strftime("%H:%M") >= at and state.get(kind + "_day") != today:
            enqueue(db, kind, version, {"scheduled": True})
            state[kind + "_day"] = today
        if kind == "backup" and enabled:
            hour, minute = map(int, at.split(":"))
            due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if state.get("backup_day") == today:
                due += timedelta(days=1)
            # In a spring-forward gap the scheduler runs at the first valid minute.
            while datetime.fromtimestamp(due.timestamp(), now.tzinfo) != due:
                due += timedelta(minutes=1)
            state["backup_next"] = int(due.timestamp())


def bridges():
    # Only the one-shot provisioner joins both bridges. Share their connected
    # routes without putting web on the collector network or fixing subnets.
    networks = set()
    for line in Path("/proc/net/route").read_text().splitlines()[1:]:
        fields = line.split()
        if fields[2] == "00000000" and fields[7] != "00000000":
            address, mask = (ip_address(bytes.fromhex(fields[i])[::-1]) for i in (1, 7))
            networks.add(str(ip_network(f"{address}/{mask}")))
    for line in Path("/proc/net/ipv6_route").read_text().splitlines():
        fields = line.split()
        if fields[-1] != "lo" and int(fields[1], 16) and not int(fields[4], 16):
            address = ip_address(bytes.fromhex(fields[0]))
            networks.add(str(ip_network((address, int(fields[1], 16)))))
    if sum(":" not in net for net in networks) < 2:
        raise ValueError("Missing container network")
    return "\n".join(sorted(networks)).encode()


def provision():
    os.umask(0o077)
    replace(Path("/reader/bridges"), bridges())
    for name in ("orchestrator", "outlet"):
        password_hash = digest((Path("/bootstrap") / name).read_bytes()).decode()
        ch(f"CREATE USER IF NOT EXISTS {name} IDENTIFIED WITH sha256_hash BY {{hash:String}}", hash=password_hash)
    ch("""GRANT SELECT, INSERT, CREATE TABLE, CREATE VIEW, CREATE DICTIONARY, ALTER, DROP TABLE,
           DROP VIEW, DROP DICTIONARY, TRUNCATE, dictGet ON default.* TO orchestrator;
           GRANT SELECT ON system.data_skipping_indices TO orchestrator;
           GRANT SELECT ON system.dictionaries TO orchestrator;
           GRANT SELECT ON default.flows* TO outlet;
           GRANT SELECT ON heavyflow.flows_in TO outlet;
           GRANT INSERT ON default.flows_* TO outlet;
           GRANT INSERT ON default.exporters TO outlet;""")


def healthy():
    try:
        with urllib.request.urlopen("http://outlet:8080/api/v0/healthcheck", timeout=2) as response:
            return json.loads(response.read(65536))["status"] == "ok"
    except (ValueError, OSError, KeyError, http.client.HTTPException):
        return False


def activate(data):
    replace(ACTIVE, data)
    prefix = boot() + b":"
    cutoff = int(time.clock_gettime(time.CLOCK_BOOTTIME) * os.sysconf("SC_CLK_TCK"))
    replace(ROOT / "stop", prefix + str(cutoff).encode())
    for _ in range(45):
        current = read(ROOT / "generation")
        if current.startswith(prefix) and int(current.split(b":")[-1]) > cutoff and healthy():
            return True
        time.sleep(1)
    return False


def apply(store, job, config, state):
    target = render(config, Path("/bootstrap/outlet").read_text())
    last = ROOT / "good.yaml"
    if not last.exists():
        replace(last, ACTIVE.read_bytes())
    previous = last.read_bytes()
    old = state.get("history", [])
    with store.transaction(write=False) as db:
        saved = db.execute("SELECT created FROM config WHERE version=?", (job["version"],)).fetchone()[0]
    corrections = state.get("corrections", [])
    restart = target != previous or read(ACTIVE) != previous or job["step"] == "restart"
    if restart:
        candidate = Path("/tmp/candidate.yaml")
        replace(candidate, target)
        try:
            subprocess.run(["/validator/akvorado", "outlet", candidate, "--check"], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        finally:
            candidate.unlink(missing_ok=True)
        state["collector"] = "restarting"
        with store.transaction() as db:
            db.execute("UPDATE jobs SET step='restart' WHERE id=?", (job["id"],))
            publish(db, state)
    now = int(time.time())
    # A restored snapshot or a changed environment is not a new edit at the
    # date of an old revision. Keep all decisions up to this activation.
    reapply = state.get("applied_version") == job["version"] or json.loads(job["args"]).get("restored")
    history = counting.timeline(old, config, now if reapply else saved, now)
    if restart or history != old or not state.get("applied_version"):
        counting.install(ch, history, corrections)
    if restart and not activate(target):
        raise TimeoutError("Outlet did not restart")
    if state.get("keep") != config.keep.model_dump():
        retention(config.keep)
    if restart:
        replace(last, target)
    state.update(keep=config.keep.model_dump(), history=history, applied_version=job["version"])


FAILURES = (ValueError, OSError, sqlite3.Error, http.client.HTTPException, subprocess.SubprocessError)


def rollback(state):
    previous = read(ROOT / "good.yaml")
    ok = True
    try:
        if previous and previous != read(ACTIVE):
            ok = activate(previous)
        counting.install(ch, state.get("history", []), state.get("corrections", []))
        if state.get("keep"):
            retention(Keep(**state["keep"]))
    except FAILURES:
        ok = False
    if not ok:
        return "Apply failed. Could not verify the previous settings. Check the outlet and database."
    return "Apply failed. The previous settings are back."


def retention(keep):
    # Match the orchestrator on restart, not just today's raw table.
    path = Path("/orchestrator/akvorado.yaml")
    original = path.read_bytes()
    updated = re.sub(rb"ttl: [0-9]+h", f"ttl: {keep.raw_days * 24}h".encode(), original)
    if updated != original:
        replace(path, updated)
    for table, days in [("default.flows", keep.raw_days), ("heavyflow.flows_counted", keep.raw_days),
                        ("heavyflow.endpoint_hourly", keep.endpoint_days), ("heavyflow.zone_hourly", keep.zone_days),
                        ("heavyflow.exporter_hourly", keep.zone_days)]:
        column = "TimeReceived" if table in ("default.flows", "heavyflow.flows_counted") else "hour"
        seconds = int(days) * 86400
        query = "SELECT engine_full FROM system.tables WHERE concat(database,'.',name)={table:String}"
        ttl = f"TTL {column} + toIntervalSecond({seconds})"
        if ttl not in ch(query, table=table):
            ch(f"ALTER TABLE {table} MODIFY {ttl} SETTINGS materialize_ttl_after_modify=0")
            if ttl not in ch(query, table=table):
                raise ValueError("Retention not applied")


def notify(config, kinds, text="Heavy Flow: this is a test message."):
    if not config.alerts.url:
        raise ValueError("No alert destination")
    url = urlsplit(config.alerts.url)
    conn = https(url)
    try:
        path = (url.path or "/") + ("?" + url.query if url.query else "")
        payload = {"service": "Heavy Flow", "alerts": kinds, "content": text, "text": text,
                   "allowed_mentions": {"parse": []}}
        conn.request("POST", path, json.dumps(payload),
                     {"Content-Type": "application/json"})
        if not 200 <= conn.getresponse().status < 300:
            raise ValueError("Alert refused")
    finally:
        conn.close()


def monitor(config, state):
    now = int(time.time())
    state["backup"] = backup.inventory() | {"last_error": state.get("backup_error")}
    path = Path("/asn/asn.mmdb")
    age = int((now - path.stat().st_mtime) / 86400) if path.exists() else None
    state["providers"] = dict(age_days=age, error=state.get("providers_error"))
    state["version"] = dict(running=os.getenv("HEAVY_FLOW_COMMIT"), latest=state.get("latest"))
    state["disk"] = None
    conditions = {}
    try:
        free, total, daily = map(int, ch("""SELECT free_space,total_space,
            (SELECT sum(bytes_on_disk) FROM system.parts WHERE active AND database IN ('default','heavyflow')
             AND modification_time >= now()-INTERVAL 1 DAY) FROM system.disks WHERE name='default'""").split())
        state["disk"] = dict(used=total-free, total=total, per_day=daily or None,
                             days_left=free//daily if daily else None)
        conditions["disk"] = "Less than 10% of disk space remains." if free < total / 10 else None
    except (ValueError, OSError, subprocess.SubprocessError):
        pass
    conditions["backup"] = f"Backup {state.get('backup_name', '')} failed." if state.get("backup_error") else None
    if state.get("unknown") is not None:
        senders = ", ".join(item["address"] for item in state["unknown"][:5])
        conditions["new_device"] = f"New senders: {senders}." if senders else None
    if not any(d.enabled for d in config.devices):
        conditions["rate"] = None
    elif state.get("devices") is not None and state.get("high_rates") is not None and not state["truncated"]:
        hints = [f"{d.name}: {hint['from']} instead of {hint['to']}" for d, row in zip(config.devices, state["devices"])
                 if (hint := row.get("rate_hint"))]
        conditions["rate"] = "Check the NetFlow v5 sampling rate on " + ", ".join(hints)[:800] + "." if hints else None
    if config.devices and state.get("history_ok"):
        if now < state.get("watching", now):
            state.pop("watching")
        if now - state.setdefault("watching", now) >= 900:
            devices = [(d.name, state["last"].get(d.address)) for d in config.devices if d.enabled]
            quiet = [name for name, last in devices if not last or last < now - 900]
            conditions.update(empty=None, silent=None)
            if quiet:
                kind = "empty" if len(quiet) == len(devices) else "silent"
                conditions[kind] = "No flows for 15 minutes from " + ", ".join(quiet)[:800] + "."
    else:
        state.pop("watching", None)
    alerts(config, state, conditions, now)


def alerts(config, state, conditions, now):
    if not config.alerts.url:
        return
    sent = state.setdefault("sent", {})
    for kind in config.alerts.kinds:
        if kind not in conditions:  # An unreadable metric is not a recovery.
            continue
        message = conditions[kind]
        previous = sent.get(kind, {})
        if bool(message) == bool(previous.get("message")):
            continue
        if previous and 0 <= now - previous["at"] < 6 * 3600:
            continue
        text = message or "Recovered. Previous alert: " + previous["message"]
        try:
            notify(config, [kind], "Heavy Flow: " + text)
        except (OSError, ValueError, http.client.HTTPException):
            continue
        sent[kind] = dict(at=now, message=message)


def execute(store, job, config, state):
    if job["kind"] == "apply":
        return apply(store, job, config, state)
    if job["kind"] == "rebuild":
        if not job["step"] and job["prerequisite"]:
            with store.transaction(write=False) as db:
                if not db.execute("SELECT 1 FROM jobs WHERE id=? AND kind='backup' AND state='done' AND version=?",
                                  (job["prerequisite"], job["version"])).fetchone():
                    return "Backup failed. Nothing was rebuilt."
        if not job["step"] and state.get("applied_version") != job["version"]:
            return "Apply settings before rebuilding."
        return counting.rebuild(ch, store, job, state, config)
    if job["kind"] == "backup":
        backup.save(store, config, job)
    elif job["kind"] == "restore_counted":
        return backup.follow_up(ch, store, state, job, config.keep.raw_days)
    elif job["kind"] == "restore":
        error = backup.restore(ch, store, config, job, state, retention)
        if error and job["step"]:  # A retry can no longer claim that nothing changed.
            raise ValueError(error)
        return error
    elif job["kind"] == "test_alert":
        notify(config, ["test"])
    elif job["kind"] == "check_update":
        url = "https://api.github.com/repos/gcs8/heavy-flow/releases/latest"
        with urllib.request.urlopen(url, timeout=5) as response:
            tag = json.loads(response.read(262144)).get("tag_name")
            if not isinstance(tag, str) or len(tag) > 100:
                raise ValueError("No release found")
            state["latest"] = tag
    elif job["kind"] == "providers":
        subprocess.run(["python", "asn_refresh.py"], check=True, timeout=180)
    else:
        raise ValueError("Unknown job")


def publish(db, state):
    db.execute("UPDATE worker SET updated=unixepoch(),snapshot=? WHERE id=1", (json.dumps(state),))


def fingerprint(config):
    # An environment override can change the effective document without a save.
    values = config.model_dump_json(include={"devices", "networks", "counting", "keep", "names"})
    return digest(values.encode() + render(config, "")).decode()


def tick(store):
    with store.transaction() as db:
        state = json.loads(db.execute("SELECT snapshot FROM worker").fetchone()[0])
        version, _, config = store.current(db)
        state["wanted_version"] = version
        wanted = fingerprint(config)
        if state.get("wanted_digest") != wanted:
            state["wanted_digest"] = wanted
            if not db.execute("SELECT 1 FROM jobs WHERE kind='apply' AND version=? AND state IN ('waiting','running')",
                              (version,)).fetchone():
                enqueue(db, "apply", version, {})
        schedule(db, version, config, state)
        job = claim(db)
        publish(db, state)
    if not job:
        sampled = state.get("sampled")
        refresh(ch, config, state, healthy())
        if state.get("sampled") != sampled:
            monitor(config, state)
            if state.get("corrections") and state.get("keep") and "replay" not in state:
                oldest = int(time.time()) - (state["keep"]["raw_days"] + 1) * 86400
                current = counting.corrected(state["corrections"], oldest)
                if state["corrections"] != current:
                    counting.install(ch, state.get("history", []), current)
                    state["corrections"] = current
        with store.transaction() as db:
            publish(db, state)
        return
    error = None
    try:
        if job["kind"] == "apply" and job["version"] != version:
            error = rollback(state) if job["step"] else "Replaced by newer settings."
        elif job["version"] != version and not job["step"] and job["kind"] != "restore":
            error = "Settings changed before this job started."
        else:
            if job["kind"] == "rebuild" and job["step"] and "replay_policy" not in state:
                # A waiting hour is counted with the settings in force by then,
                # never with a save that is still waiting or was rolled back.
                with store.transaction(write=False) as db:
                    document = db.execute("SELECT document FROM config WHERE version=?",
                                          (state.get("applied_version", job["version"]),)).fetchone()[0]
                config = store.resolve(json.loads(document))
            error = execute(store, job, config, state)
            if error is counting.WAITING:
                return
            if job["kind"] == "restore" and not error:
                return  # restore committed the replacement and completed the job together
    except FAILURES as exc:
        print(job["kind"], type(exc).__name__, flush=True)
        # Read the committed checkpoint. A single attempt can finish several
        # hours, or fail on either side of the transaction before DELETE.
        with store.transaction() as db:
            state = json.loads(db.execute("SELECT snapshot FROM worker").fetchone()[0])
            step, tries = db.execute("SELECT step,tries FROM jobs WHERE id=?", (job["id"],)).fetchone()
            if ((job["kind"] == "rebuild" and "replay" in state) or
                    (job["kind"] in ("restore", "restore_counted") and step) or (job["kind"] == "apply" and tries < 2)):
                tries += 1
                attention = tries >= 4
                error = "Check database and disk space, then retry." if attention else "Will retry automatically."
                if attention and job["kind"] == "restore":
                    error = "Check the backup, database and disk space. Retry or restore the safety backup."
                if isinstance(exc, counting.MissingReplay):
                    error = "The saved hour is missing. Restore its raw flows, then retry."
                db.execute("""UPDATE jobs SET state=?,tries=?,retry_at=?,error=? WHERE id=?""",
                           ("attention" if attention else "waiting", tries,
                            None if attention else int(time.time()) + 5 * 4**(tries-1), error, job["id"]))
                return
        error = rollback(state) if job["kind"] == "apply" else "Job failed. Check the worker log."
    if job["kind"] in ("backup", "providers", "check_update", "restore"):
        if job["kind"] == "backup":
            state["backup_name"] = backup.name_for(job)
            state["backup"] = backup.inventory() | {"last_error": error}
        state[job["kind"] + "_error"] = error
        state.pop("sampled", None)
    if job["kind"] == "apply":
        state.pop("sampled", None)
        state["error"] = error
        status = "ok" if healthy() else "down"
        if state.get("collector") != status:
            state["since"] = int(time.time())
        state["collector"] = status
    with store.transaction() as db:
        db.execute("UPDATE jobs SET state=?,error=?,percent=?,tries=tries+1,retry_at=NULL WHERE id=?",
                   ("failed" if error else "done", error, None if error else 100, job["id"]))
        db.execute("DELETE FROM jobs WHERE state IN ('done','failed') AND id < ?", (job["id"] - 100,))
        publish(db, state)


def check_validator():
    arch = {"x86_64": "AMD64", "aarch64": "ARM64"}.get(platform.machine())
    try:
        with open("/validator/akvorado", "rb") as binary:
            actual = hashlib.file_digest(binary, "sha256").hexdigest()
        if arch and actual in os.environ.get(f"HF_VALIDATOR_{arch}", "").split():
            return
    except OSError:
        pass
    volume = os.environ["HF_VALIDATOR_VOLUME"]
    raise SystemExit(f"Invalid Akvorado copy; run sudo docker compose rm -sf validator worker && "
                     f"sudo docker volume rm {volume} && sudo docker compose up -d --wait")


def main():
    check_validator()
    directory = Path(os.environ["HEAVY_FLOW_STATE_DIR"])
    os.umask(0o077)
    with open("/backup/.worker", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        subprocess.run(["bash", "/ops/setup.sh"], check=True)
        if (directory / ".installed").is_file():
            store = Store(str(directory))
            with store.transaction(write=False) as db:
                state = json.loads(db.execute("SELECT snapshot FROM worker").fetchone()[0])
            if "replay" not in state:
                ch(counting.DROP_REPLAY)  # Crash before the first or after the last checkpoint.
            if "history" in state:
                counting.install(ch, state["history"], state.get("corrections", []))
        Path("/tmp/ready").touch()
        while not (directory / ".installed").is_file():
            time.sleep(1)
        store = Store(str(directory))
        while True:
            tick(store)
            time.sleep(2)


if __name__ == "__main__":
    main()
