"""Verified hourly history plus a consistent settings snapshot. No raw flows."""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
from contextlib import closing, nullcontext
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from app import counting
from app.collector import replace
from app.store import audit, enqueue, schema_hash

ROOT = Path("/backup")
NAME = r"20[0-9]{6}T[0-9]{6}Z"
TABLES = ("endpoint_hourly", "zone_hourly", "exporter_hourly")
FILES = ("settings.db", "days.tsv", "schema.sql", *(table + ".native.gz" for table in TABLES))


def available():
    names = sorted((p.name for p in ROOT.iterdir() if re.fullmatch(NAME, p.name)
                    and p.is_dir() and not p.is_symlink() and (p / "manifest").is_file()), reverse=True)
    return names


@lru_cache(maxsize=128)
def contents(folder, modified):
    # Published copies are immutable. Read their own saved settings, never
    # the receiving machine's environment. Older copies have counts only.
    source = (folder / "settings.db").as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(source, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        doc = json.loads(db.execute("SELECT document FROM config ORDER BY version DESC LIMIT 1").fetchone()[0])
    result = {key: len(doc.get(key, [])) for key in ("devices", "networks")}
    records = 0
    with (folder / "days.tsv").open() as days:
        for line in days:
            table, first, last = line.split()
            if table == "zone_hourly":
                records += int(last)
            elif table == "history":
                result["hours"] = result.get("hours", 0) + int(first)
                result["bytes"] = result.get("bytes", 0) + int(last)
    return result | {"records": records}


def inventory():
    entries = []
    for name in available()[:100]:
        try:
            at = datetime.strptime(name, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            folder = ROOT / name
            if any((folder / file).is_symlink() or not (folder / file).is_file() for file in FILES):
                continue
            size = sum((folder / file).stat().st_size for file in FILES)
            info = contents(folder, (folder / "manifest").stat().st_ctime_ns)
        except (OSError, ValueError, TypeError, AttributeError, sqlite3.Error):
            continue
        entries.append(dict(name=name, at=int(at.timestamp()), size=size, error=None, **info))
    newest = entries[0] if entries else {}
    return dict(list=entries, size=newest.get("size"), last_ok=newest.get("at"))


def manifest(folder):
    result = {}
    for name in FILES:
        path = folder / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("Missing backup file")
        with path.open("rb") as data:
            result[name] = hashlib.file_digest(data, "sha256").hexdigest()
            os.fsync(data.fileno())
    return json.dumps(result).encode()


def name_for(job):
    return datetime.fromtimestamp(job["started"], timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def save(store, config, job, *, safety=False):
    name = name_for(job)
    folder = ROOT / (".partial-" + name)
    if (ROOT / name).is_symlink():
        raise ValueError("Invalid destination")
    if (ROOT / name).exists():
        if safety and (ROOT / name / "safety").read_bytes() != str(job["id"]).encode():
            raise ValueError("Backup name already in use")
        if manifest(ROOT / name) != (ROOT / name / "manifest").read_bytes():
            raise ValueError("Incomplete backup")
        return name
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(mode=0o700)
    try:
        with store.transaction(write=False) as db, closing(sqlite3.connect(folder / "settings.db")) as copy:
            db.backup(copy)
            copy.execute("PRAGMA journal_mode=DELETE")
            if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Damaged settings")
            if not safety and copy.execute("SELECT max(version) FROM config").fetchone()[0] != job["version"]:
                raise ValueError("Settings changed")
        subprocess.run(["bash", "/ops/backup.sh", name, str(config.keep.endpoint_days), str(config.keep.zone_days),
                        "safety" if safety else "regular"],
                       check=True, timeout=3600)
        if safety:
            replace(folder / "safety", str(job["id"]).encode())
        replace(folder / "manifest", manifest(folder))
        folder.rename(ROOT / name)
    finally:
        if folder.exists():
            shutil.rmtree(folder)
    fd = os.open(ROOT, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    if not safety:
        with store.transaction(write=False) as db:
            last = db.execute("SELECT safety FROM jobs WHERE safety IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
        for old in available()[config.backup.keep:]:
            if not last or old != last[0]:
                shutil.rmtree(ROOT / old)
    return name


def restore(ch, store, config, job, state, retention):
    args = json.loads(job["args"])
    name = args["name"]
    folder = ROOT / name
    if not re.fullmatch(NAME, name) or folder.is_symlink() or not folder.is_dir():
        return "Select a backup from this installation."
    try:
        if manifest(folder) != (folder / "manifest").read_bytes():
            raise ValueError
    except (OSError, ValueError):
        return "This backup is damaged. Nothing was restored."
    source = (folder / "settings.db").as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(source, uri=True)) as src, store.transaction() as db:
        # Version 6 has the same restore tables, without the label registry.
        expected = schema_hash(db)
        if src.execute("PRAGMA user_version").fetchone()[0] == 6:
            expected = db.execute("SELECT schema_hash FROM migration WHERE version=6").fetchone()[0]
        if schema_hash(src) != expected or src.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            return "This backup needs a different version of Heavy Flow."
        if not src.execute("SELECT 1 FROM users WHERE enabled AND role='admin'").fetchone():
            return "This backup has no active administrator."
        _, _, saved = store.current(src)
        store.policy(src, saved, preview=True)
        old = json.loads(src.execute("SELECT snapshot FROM worker").fetchone()[0])

    def restore_tables(phase):
        subprocess.run(["bash", "/ops/restore.sh", name, phase, str(saved.keep.endpoint_days),
                        str(saved.keep.zone_days)], check=True, timeout=3600)

    safety = job["safety"]
    ch(counting.DROP_REPLAY)
    try:
        restore_tables("stage")
        if not job["step"]:
            safety = save(store, config, job, safety=True)
            with store.transaction() as db:
                db.execute("UPDATE jobs SET step='import',safety=? WHERE id=?", (safety, job["id"]))
        if "through" not in args:
            retention(saved.keep)
            restore_tables("import")
        # Import replaces only the hours in this archive. In particular, do
        # not reset the raw view of a newer hour that was already rebuilt.
        oldest = job["started"] - (saved.keep.raw_days + 1) * 86400
        rows = ch("""SELECT DISTINCT toUnixTimestamp(hour) FROM heavyflow.restore_exporter_hourly
                     WHERE toUnixTimestamp(hour) >= {first:UInt32} ORDER BY 1""", first=max(0, oldest))
        hours = list(map(int, rows.splitlines()))
        archived = counting.by_hour(old.get("corrections", []), oldest)
        corrections = counting.corrected(state.get("corrections", []), oldest, {h: archived.get(h) for h in hours})
        counting.install(ch, old.get("history", []), corrections)
        stop = counting.safe_end(job["started"])
        restore_counted(ch, store, job["id"], saved.keep.raw_days, args.get("through", ""), stop)
    finally:
        for table in TABLES:
            ch(f"DROP TABLE IF EXISTS heavyflow.restore_{table} SYNC")
    with store.transaction() as db:
        db.execute("ATTACH DATABASE ? AS saved", (source,))
        # A settings save during import is a newer complete revision. Keep its
        # policy and queued apply instead of replacing it with the archive.
        newer = db.execute("SELECT max(version) FROM config").fetchone()[0] > job["version"]
        tables = ("users", "audit") if newer else ("users", "policy", "audit", "config")
        for table in ("browsers", "sessions", "tokens", "attempts", "setup", *tables):
            db.execute(f"DELETE FROM main.{table}")
        for table in tables:
            db.execute(f"INSERT INTO main.{table} SELECT * FROM saved.{table}")
        version, _, restored = store.current(db)
        restored.remember_names(db, saved)
        store.policy(db, restored)
        audit(db, "worker", "restore", name)
        db.execute("""UPDATE jobs SET state='failed',error='Cancelled by restore.' WHERE state='waiting'
                      AND NOT (kind='apply' AND version>?)""", (job["version"],))
        step = f"To go back, restore {safety}." if safety and name != safety else "Restored."
        if newer:
            step += " Kept settings saved during restore."
        db.execute("UPDATE jobs SET state='done',step=?,percent=100,error=NULL WHERE id=?", (step, job["id"]))
        if not newer:
            enqueue(db, "apply", version, {"restored": True})
        for hour in (h for h in hours if h >= stop):
            number = enqueue(db, "restore_counted", version, {"hour": hour})
            counting.wait(db, number, hour)
        state.clear()
        state.update(history=old.get("history", []), corrections=corrections)
        state.update(restore_safety=safety, backup=inventory())
        db.execute("UPDATE worker SET updated=unixepoch(),snapshot=?", (json.dumps(state),))


def restore_counted(ch, store, job_id, raw_days, through, stop):
    # Keep step='import' until the SQLite swap. Going back to the safety
    # backup replaces args, so its first day never inherits this checkpoint.
    days = ch("""SELECT DISTINCT toDate(hour) AS day FROM heavyflow.restore_exporter_hourly
                 WHERE day >= toDate(now('UTC')) - {days:UInt32} ORDER BY day""", days=raw_days).splitlines()
    for index, day in enumerate(days, 1):
        if day <= through:
            continue
        restore_day(ch, day, counting.safe_start(raw_days), stop)
        with store.transaction() as db:
            db.execute("""UPDATE jobs SET args=json_set(args,'$.through',?),percent=?,tries=0,error=NULL
                          WHERE id=?""", (day, index * 99 // len(days), job_id))


def follow_up(ch, store, state, job, raw_days):
    # The archived hours are live now. Include late arrivals in both sides
    # of the completeness check, without rewriting the hourly tables.
    hour = json.loads(job["args"])["hour"]
    if hour < counting.safe_start(raw_days) and "writing_hour" not in state:
        return
    if not restore_day(ch, counting.stamp(hour)[:10], hour, hour + counting.HOUR, "exporter_hourly",
                       lambda: counting.writing(store, state, hour)) and "writing_hour" in state:
        raise ValueError("Incomplete input for the interrupted hour")


def restore_day(ch, day, first, stop, source="restore_exporter_hourly", closed=nullcontext):
    # Only replace hours where every exporter still has all its raw rows.
    hours = ch("""SELECT groupArray(toHour(hour)) FROM (
        SELECT hour FROM (
            SELECT hour, exporter, sum(delta) AS difference FROM (
                SELECT hour, exporter, toInt64(records) AS delta FROM heavyflow.{source:Identifier}
                WHERE toDate(hour)={day:Date} AND toUnixTimestamp(hour)>={first:UInt32}
                    AND toUnixTimestamp(hour)<{stop:UInt32}
                UNION ALL
                SELECT toStartOfHour(TimeReceived,'UTC') AS hour, CAST(ExporterAddress,'IPv6') AS exporter,
                       -toInt64(count()) FROM default.flows WHERE toDate(TimeReceived,'UTC')={day:Date}
                GROUP BY hour, exporter
            ) GROUP BY hour, exporter
        ) GROUP BY hour HAVING max(abs(difference))=0)""", day=day, source=source, first=first, stop=stop)
    if hours == "[]":
        return False
    params = dict(day=day, hours=hours)
    where = "toDate(TimeReceived,'UTC')={day:Date} AND has({hours:Array(UInt8)},toHour(TimeReceived,'UTC'))"

    def totals(table):
        return ch(f"""SELECT toHour(TimeReceived,'UTC'), exporter, count(), sum(bytes), sum(packets)
                      FROM heavyflow.{table} WHERE counted AND {where} GROUP BY 1,2 ORDER BY 1,2""", **params)

    with closed():
        ch(f"""ALTER TABLE heavyflow.flows_counted DELETE WHERE {where} SETTINGS mutations_sync=2;
           INSERT INTO heavyflow.flows_counted SELECT * EXCEPT (counted, records)
           FROM heavyflow.flows_classified WHERE counted AND {where}
           SETTINGS insert_deduplicate=0, deduplicate_insert_select='disable', deduplicate_insert='disable'""", **params)
        if totals("flows_classified") != totals("flows_counted"):
            raise ValueError("Restored counted flows differ from raw history")
    return True
