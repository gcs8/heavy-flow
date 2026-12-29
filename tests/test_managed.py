"""The old site remains external. Managed installs use only synthetic identities."""

import json
import os
import socket
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from joserfc import jwt
from joserfc.jwk import RSAKey

from app import accounts, oidc, store
from app.config import Settings, own_authority
from app.main import create_app
from app.store import Store
from app.ui import STATIC

ORIGIN = "https://flow.example"
ADMIN = {"login": "owner", "password": "a synthetic pass phrase"}
SESSION = "/api/session"
SETTINGS = "/api/admin/settings"
USERS = "/api/admin/users"
COOKIE = "__Host-heavy-flow"


def client(app, peer="192.0.2.10", origin=ORIGIN):
    return TestClient(app, base_url=origin, client=(peer, 50000), follow_redirects=False)


def send(c, path, data=None, method="POST"):
    csrf = c.get(SESSION).json()["csrf"]
    return c.request(method, path, json=data, headers={"Origin": ORIGIN, "X-CSRF-Token": csrf})


@pytest.fixture
def site(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HEAVY_FLOW_WEB__ORIGIN", ORIGIN)
    monkeypatch.setenv("HEAVY_FLOW_STATE_DIR", str(tmp_path / "state"))
    app = create_app(Settings())
    code = capsys.readouterr().out.split()[-1]
    with client(app) as c:
        yield c, code, tmp_path / "state" / "heavy-flow.sqlite3"


@pytest.fixture
def admin(site):
    c, code, _ = site
    assert send(c, SESSION + "/setup", ADMIN | {"code": code}).json()["role"] == "admin"
    return c


def test_environment_network_name_survives_removal(tmp_path, monkeypatch):
    network = store.Network(id="camera", name="Cameras", cidrs=["192.0.2.0/24"])
    with monkeypatch.context() as env:
        env.setenv("HEAVY_FLOW_NETWORKS", json.dumps([network.model_dump()]))
        Store(tmp_path)
    restarted = Store(tmp_path)
    with restarted.transaction(write=False) as db:
        config = restarted.current(db)[2]
        assert not config.networks
        assert dict(config.apply(Settings()).network_names)[network.key] == "Cameras"


def test_retired_network_keeps_its_last_label(admin):
    key = store.Network(id="one", name="Office").key
    for version, networks in enumerate(([dict(id="one", name="Office")], [dict(id="one", name="Studio")], []), 1):
        assert send(admin, SETTINGS, {"version": version, "changes": {"networks": networks}}, "PUT").is_success
    assert dict(admin.app.state.api.settings.network_names)[key] == "Studio"
    assert admin.get(SETTINGS).json()["settings"]["networks"]["value"] == []
    assert send(admin, SETTINGS, {"version": 4, "changes": {"networks": [dict(id="two", name="Studio")]}}, "PUT").is_success
    assert dict(admin.app.state.api.settings.network_names)[key].startswith("Studio (retired ")


def test_managed_coverage_uses_counting_rules(admin):
    from app.answer import Sum
    from app.period import Facts, Kept, Period
    from app.query import Span

    def coverage():
        period = Period(Span(hours=1), Facts(datetime.now(timezone.utc), {"zone": Kept()}), "zone")
        notes = admin.app.state.api.envelope(period, Sum(), blind=False)["notes"]
        return next(n["text"] for n in notes if n["code"] == "seen_only")

    assert "No device" in coverage()
    device = dict(id="gw", name="Front gate", address="192.0.2.1", role="gateway", enabled=True)
    assert send(admin, SETTINGS, {"version": 1, "changes": {"devices": [device]}}, "PUT").status_code == 200
    assert "Front gate" in coverage() and "switch" not in coverage()


def test_external_contract(tmp_path, monkeypatch, settings, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HEAVY_FLOW_STATE_DIR", raising=False)
    monkeypatch.setenv("HEAVY_FLOW_PROXY__ENABLED", "invalid but irrelevant")
    with TestClient(create_app(settings), headers={"Accept-Encoding": "identity"}) as c:
        assert [r.path for r in c.app.routes] == [
            "/openapi.json", "/livez", "/readyz", "/api/status", "/api/overview", "/api/year", "/api/hosts/{host}",
            "/api/explore", "/api/suggest", "/api/talkers", "/api/edges", "/api/felt", "/", "/static"]
        assert c.get("/").content == (STATIC / "index.html").read_bytes()
        assert c.get("/").headers["cache-control"] == "no-cache"
        assert c.get("/openapi.json").status_code == 200
        for path, status, text in [
            ("/livez", 200, '{"status":"ok"}'),
            ("/api/status?no=1", 422, '''{"status":"refused","error":{"code":"unknown_parameter","message":"'no' is not a parameter here. Known: from, last, to."}}'''),
            *[(path, 404, '{"detail":"Not Found"}') for path in (SESSION, SETTINGS, "/setup", "/signin")],
        ]:
            r = c.get(path)
            assert (r.status_code, r.text) == (status, text)
            assert dict(r.headers) == {"content-length": str(len(text)), "content-type": "application/json",
                                       "cache-control": "no-store", "x-content-type-options": "nosniff"}
        answer = c.get("/api/status")
        assert answer.status_code == 200 and answer.json()["exporters"]
        assert not c.cookies and not list(tmp_path.iterdir())

    # The same real ClickHouse answer is now private, including for scripts.
    monkeypatch.delenv("HEAVY_FLOW_PROXY__ENABLED")
    monkeypatch.setenv("HEAVY_FLOW_WEB__ORIGIN", ORIGIN)
    monkeypatch.setenv("HEAVY_FLOW_STATE_DIR", str(tmp_path / "state"))
    with client(create_app(settings)) as c:
        code = capsys.readouterr().out.split()[-1]
        assert c.get("/api/status").status_code == 401
        assert send(c, SESSION + "/setup", ADMIN | {"code": code}).status_code == 200
        assert c.get("/api/status").content == answer.content
        token = send(c, SESSION + "/tokens", {"name": "read"}).json()["token"]
        assert send(c, SESSION + "/logout").status_code == 204
        assert c.get("/api/status").status_code == 401
        c.cookies.clear()  # script credentials never travel with a browser cookie
        assert c.get("/api/status", headers={"Authorization": "Bearer " + token}).content == answer.content


def test_every_route_is_closed_by_default(site):
    c, _, _ = site
    for route in c.app.routes:
        path = route.path.replace("{host}", "demo").replace("{number}", "1").replace("{login}", "owner")
        if path == "/static":
            path = "/static/index.html"
        for method in getattr(route, "methods", ["GET"]):
            if method == "GET" and path in ("/livez", "/readyz", SESSION, "/setup", "/signin"):
                continue
            r = c.request(method, path)
            if path == "/":
                assert r.status_code == 303 and r.headers["location"] == "/setup"
            else:
                assert r.status_code == 401, (method, path)
    assert c.get("/static/style.css").status_code == 200
    assert c.get("/static/fonts/heavy-flow-text.woff2").status_code == 200
    assert c.get("/static/js/main.js").status_code == 401


def test_forms_csrf_rotation_logout_and_headers(site):
    c, code, _ = site
    page = c.get("/setup")
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert all(flag in page.headers["set-cookie"].lower() for flag in ("secure", "httponly", "samesite=lax"))
    old = c.cookies[COOKIE]
    csrf = c.get(SESSION).json()["csrf"]
    assert csrf in page.text
    for action, data in [("setup", ADMIN | {"code": code}), ("login", ADMIN)]:
        url = SESSION + "/" + action + "?next=https://elsewhere.invalid/"
        for origin, token in [("https://elsewhere.invalid", csrf), (ORIGIN, "wrong")]:
            assert c.post(url, headers={"origin": origin}, data=data | {"csrf": token}).status_code == 401
        r = c.post(url, headers={"origin": ORIGIN}, data=data | {"csrf": csrf})
        assert r.status_code == 303 and r.headers["location"] == "/"
        assert c.cookies[COOKIE] != old
        replay = client(c.app)
        replay.cookies.set(COOKIE, old)
        assert replay.get("/openapi.json").status_code == 401
        assert c.get("/").headers["cache-control"] == "no-store"
        assert c.post(SESSION + "/logout", headers={"origin": ORIGIN, "x-csrf-token": csrf}).status_code == 401
        replay.cookies.set(COOKIE, c.cookies[COOKIE])
        assert send(c, SESSION + "/logout").status_code == 204
        assert replay.get("/openapi.json").status_code == 401
        csrf = c.get(SESSION).json()["csrf"]
        old = c.cookies[COOKIE]


def test_setup_code_expires_without_holding_the_address(site):
    c, code, path = site
    for _ in range(5):
        assert send(c, SESSION + "/setup", ADMIN | {"code": "not the code"}).status_code == 401
    with closing(sqlite3.connect(path)) as db, db:
        assert not db.execute("SELECT 1 FROM attempts").fetchone()
        db.execute("UPDATE setup SET expires=0")
    assert send(c, SESSION + "/setup", ADMIN | {"code": code}).status_code == 401


def test_one_setup_even_with_two_browsers(site):
    c, code, path = site
    data = ADMIN | {"code": code}
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda i: send(client(c.app), SESSION + "/setup", data | {"login": f"user{i}"}), range(2)))
    assert sorted(r.status_code for r in results) == [200, 401]
    assert send(c, SESSION + "/setup", data).status_code == 401
    with closing(sqlite3.connect(path)) as db:
        assert not db.execute("SELECT * FROM setup").fetchall()
        [(password,)] = db.execute("SELECT password FROM users")
        assert password.startswith("$argon2id$")


def test_generic_failure_dummy_hash_and_bounded_backoff(site, admin, monkeypatch):
    _, _, path = site
    other = client(admin.app)
    calls = []
    original = accounts.matches
    monkeypatch.setattr(accounts, "matches", lambda h, p: calls.append(h) or original(h, p))
    def attempt(name):
        return send(other, SESSION + "/login", {"login": name, "password": "wrong pass phrase"})
    missing, known = attempt("unknown"), attempt("owner")
    assert missing.status_code == known.status_code == 401 and missing.text == known.text
    assert len(calls) == 2 and all(h.startswith("$argon2id$") for h in calls)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE attempts SET failures=9")
    assert attempt("owner").status_code == 401
    assert attempt("owner").status_code == 401 and len(calls) == 3
    with closing(sqlite3.connect(path)) as db, db:
        assert 0 < db.execute("SELECT max(until)-unixepoch() FROM attempts").fetchone()[0] <= 900
        db.execute("UPDATE attempts SET until=0")
    assert send(other, SESSION + "/login", ADMIN).status_code == 200


def test_last_admin_and_revocation(admin):
    c = admin
    for change in ({"role": "viewer"}, {"enabled": False}, None):
        assert send(c, USERS + "/owner", change, "PATCH" if change else "DELETE").status_code == 422
    viewer = ADMIN | {"login": "other"}
    assert send(c, USERS, viewer).status_code == 204
    other = client(c.app)
    assert send(other, SESSION + "/login", viewer).json()["role"] == "viewer"
    assert other.get("/").status_code == 200 and other.get(SETTINGS).status_code == 403
    assert send(other, USERS + "/owner", method="DELETE").status_code == 403
    token = send(other, SESSION + "/tokens", {"name": "report"}).json()["token"]
    script = client(c.app)
    headers = {"Authorization": "Bearer " + token}
    for enabled, expected in ((False, 401), (True, 422)):
        assert send(c, USERS + "/other", {"enabled": enabled}, "PATCH").status_code == 204
        assert other.get("/openapi.json").status_code == 401
        assert script.get("/api/status?last=bad", headers=headers).status_code == expected
    assert send(other, SESSION + "/login", viewer).status_code == 200
    assert send(c, USERS + "/other", {"role": "admin"}, "PATCH").status_code == 204
    assert script.get("/api/status?last=bad", headers=headers).status_code == 401
    assert other.get("/openapi.json").status_code == 401
    assert send(other, SESSION + "/login", viewer).json()["role"] == "admin"
    assert send(other, SESSION + "/password", {"current": viewer["password"], "password": "new synthetic phrase"}).status_code == 204
    assert other.get("/openapi.json").status_code == 401
    assert send(c, USERS + "/other", {"enabled": False}, "PATCH").status_code == 204
    assert send(other, SESSION + "/login", viewer | {"password": "new synthetic phrase"}).status_code == 401


def test_token_scope_storage_expiry_and_revocation(site, admin):
    _, _, path = site
    script = client(admin.app)
    url = SESSION + "/tokens"
    for expire in (False, True):
        issued = send(admin, url, {"name": "report"}).json()
        token = issued["token"]
        headers = {"Authorization": "Bearer " + token}
        assert token not in admin.get(url).text + admin.get("/api/admin/audit").text
        assert script.get("/api/status", params={"token": token}).status_code == 401
        assert admin.get("/api/status", headers=headers).status_code == 401
        assert script.get("/api/status?last=bad", headers=headers).status_code == 422
        assert script.get(SETTINGS, headers=headers).status_code == 401
        assert script.post(url, headers=headers).status_code == 401
        with closing(sqlite3.connect(path)) as db, db:
            assert token not in str(db.execute("SELECT * FROM tokens").fetchall())
            if expire:
                db.execute("UPDATE tokens SET expires=0")
        if not expire:
            assert send(admin, url + "/" + str(issued["id"]), method="DELETE").status_code == 204
        assert script.get("/api/status?last=bad", headers=headers).status_code == 401


def test_session_timeouts_and_safe_errors(site, admin, monkeypatch, caplog):
    _, _, path = site
    for column in ("seen", "expires"):
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(f"UPDATE sessions SET {column}=0")
        assert admin.get(SETTINGS).status_code == 401
        assert send(admin, SESSION + "/login", ADMIN).status_code == 200
    marker = "synthetic exception detail"
    def fail(*args):
        raise RuntimeError(marker)
    monkeypatch.setattr(Store, "describe", fail)
    response = admin.get(SETTINGS)
    assert response.status_code == 500 and marker not in response.text + caplog.text
    assert response.headers["cache-control"] == "no-store" and response.headers["x-frame-options"] == "DENY"
    assert "RuntimeError" in caplog.text and SETTINGS in caplog.text


def test_proxy_rechecks_socket_identity_and_policy(admin):
    header = "X-Authentik-Username"
    peer = "192.0.2.25"
    edge = client(admin.app, peer)
    assert edge.get("/openapi.json", headers={header: "owner"}).status_code == 401
    changes = {"proxy.enabled": True, "proxy.trusted_peer": [peer], "proxy.admins": ["chief"]}
    assert send(admin, SETTINGS, {"version": 1, "changes": changes}, "PUT").status_code == 200
    assert admin.get(SETTINGS).status_code == 401
    assert admin.get("/openapi.json", headers={header: "chief", "X-Forwarded-For": peer}).status_code == 401
    assert edge.get(SETTINGS, headers=[(header, "chief"), (header, "other")]).status_code == 401
    assert edge.get(SETTINGS, headers={header: "other"}).status_code == 403
    assert edge.get(SETTINGS, headers={header: "chief"}).status_code == 200
    assert edge.put(SETTINGS, headers={header: "chief", "origin": ORIGIN}, json={}).status_code == 401
    assert edge.get(SETTINGS).status_code == 401
    assert send(admin, SESSION + "/login", ADMIN).status_code == 200


def test_private_wal_refuses_newer_damaged_and_missing(tmp_path, capsys):
    folder = tmp_path / "state"
    mask = os.umask(0)
    try:
        store = Store(str(folder))
    finally:
        os.umask(mask)
    capsys.readouterr()
    Store(str(folder))
    assert not capsys.readouterr().out
    with store.transaction() as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert folder.stat().st_mode & 0o777 == 0o700
        assert all(p.stat().st_mode & 0o777 == 0o600 for p in folder.iterdir())
        db.execute("PRAGMA user_version=999")
    for value in (store.path.read_bytes(), b"damaged", b""):
        store.path.write_bytes(value)
        with pytest.raises(RuntimeError, match="newer|[Dd]amaged"):
            Store(str(folder))
        assert store.path.read_bytes() == value
    store.path.unlink()
    with pytest.raises(RuntimeError, match="Missing"):
        Store(str(folder))


def test_guest_key_recovers_partial_write(tmp_path, monkeypatch):
    path = tmp_path / "guest.key"
    synced = []
    sync = os.fsync

    def record(fd):
        synced.append(os.fstat(fd).st_size)
        sync(fd)

    monkeypatch.setattr(os, "fsync", record)
    key = store.guest_key(path)
    assert synced == [32]
    path.write_bytes(key[:8])
    new = store.guest_key(path)
    assert new != key and len(new) == 32 and synced == [32, 32]
    assert store.guest_key(path) == new and path.stat().st_mode & 0o777 == 0o600
    os.link(path, tmp_path / "alias")
    with pytest.raises(RuntimeError):
        store.guest_key(path)


def test_guest_upgrade_and_cookie_lifetime(tmp_path, monkeypatch):
    with monkeypatch.context() as old:
        old.setattr(store, "MIGRATIONS", store.MIGRATIONS[:2])
        legacy = Store(tmp_path)
        with legacy.transaction() as db:
            db.execute("INSERT INTO sessions(id,kind) VALUES('old','guest')")
            db.execute("INSERT INTO pending(state,browser) VALUES('state','old')")
    (tmp_path / "guest.key").unlink()
    current = Store(tmp_path)
    with current.transaction(write=False) as db:
        assert not db.execute("SELECT 1 FROM sessions").fetchone()
        assert not db.execute("SELECT 1 FROM sqlite_schema WHERE name='pending'").fetchone()
    session, cookie, *_ = accounts.browser(current, "", "", {}, True, True)
    key = Store(tmp_path).guest_key
    assert len(key) == 32 and accounts.guest(key, cookie) == session
    assert not accounts.guest(key, cookie + "x")
    monkeypatch.setattr(time, "time", lambda: session.guest_until)
    assert not accounts.guest(key, cookie)


def test_whole_edits_locks_masking_and_audit_rollback(tmp_path, monkeypatch, capsys, caplog):
    monkeypatch.setenv("HEAVY_FLOW_MAX_QUERIES", "4")
    monkeypatch.setenv("HEAVY_FLOW_PROXY__ENABLED", "false")
    monkeypatch.setenv("HEAVY_FLOW_WEB__ORIGIN", ORIGIN)
    monkeypatch.setenv("HEAVY_FLOW_STATE_DIR", str(tmp_path))
    secret = "synthetic client secret"
    with client(create_app(Settings())) as c:
        code = capsys.readouterr().out.split()[-1]
        assert send(c, SESSION + "/setup", ADMIN | {"code": code}).status_code == 200
        current = c.get(SETTINGS).json()["settings"]
        assert current["max_queries"] == dict(value=4, locked=True, source="environment", variable="HEAVY_FLOW_MAX_QUERIES")
        assert current["proxy.enabled"]["locked"] and current["timezone"]["source"] == "default"
        changes = {"timezone": "Europe/Paris", "max_seconds": 8}
        for bad in ({"max_queries": 3}, {"max_seconds": "8"}, {"unknown": True}, {"hosts": [{"name": "test", "addresses": ["192.0.2.1"], "network": "missing"}]}):
            assert send(c, SETTINGS, {"version": 1, "changes": changes | bad}, "PUT").status_code == 422
        edit = {"version": 1, "changes": changes}
        assert send(c, SETTINGS, edit, "PUT").json()["settings"]["timezone"]["source"] == "stored"
        assert c.app.state.api.settings.timezone == "Europe/Paris" and c.app.state.api.db._settings.max_seconds == 8
        assert send(c, SETTINGS, edit, "PUT").status_code == 409
        edit = {"version": 2, "changes": {"oidc.secret": secret}}
        preview = send(c, SETTINGS + "/preview", edit)
        assert preview.status_code == 200 and secret not in preview.text
        with closing(sqlite3.connect(tmp_path / "heavy-flow.sqlite3")) as db, db:
            db.execute("CREATE TRIGGER refuse BEFORE INSERT ON audit BEGIN SELECT RAISE(ABORT,'fail'); END")
            assert send(c, SETTINGS, edit, "PUT").status_code == 422
            assert c.get(SETTINGS).json()["version"] == 2
            db.execute("DROP TRIGGER refuse")
        saved = send(c, SETTINGS, edit, "PUT")
        assert saved.status_code == 200 and secret not in saved.text
        assert send(c, SESSION + "/login", ADMIN).status_code == 200
        assert secret not in c.get(SETTINGS).text + c.get("/api/admin/audit").text + caplog.text
        assert secret not in send(c, SETTINGS, {"version": 3, "changes": {"oidc.secret": [secret]}}, "PUT").text
    restored = Store(str(tmp_path))
    with restored.transaction() as db:
        assert restored.current(db)[2].timezone == "Europe/Paris"
        db.execute("DROP TABLE tokens")
    with pytest.raises(RuntimeError, match="Damaged"):
        Store(str(tmp_path))


def test_pinned_http_host_and_private_metrics(tmp_path, monkeypatch):
    from app import main
    from tests.conftest import free_port
    import urllib.request

    monkeypatch.setenv("HEAVY_FLOW_STATE_DIR", str(tmp_path))
    origin = "http://localhost:8080"
    monkeypatch.setenv("HEAVY_FLOW_WEB__ORIGIN", origin)
    port = free_port()
    servers = []
    def record(*args, **kwargs):
        from app.metrics import MetricsServer
        servers.append(MetricsServer(*args, **kwargs))
        return servers[-1]
    monkeypatch.setattr(main, "MetricsServer", record)
    async def idle(*args):
        pass
    monkeypatch.setattr(main, "refresh_loop", idle)
    app = create_app(Settings(metrics_port=port))
    with client(app, "127.0.0.1", origin) as c:
        assert c.get("/setup").status_code == 200
        assert c.get(SESSION, headers={"host": "other.invalid"}).status_code == 401
        assert client(app, origin=origin).get("/setup", headers={"x-forwarded-proto": "https"}).status_code == 401
        assert servers[0]._server.server_address == ("127.0.0.1", port)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=3) as r:
            assert b"heavyflow_build_info" in r.read()


def test_console_recovery(site, monkeypatch, capsys):
    c, old, path = site
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys, "argv", ["app.accounts"])
    accounts.recover()
    new = capsys.readouterr().out.split()[-1]
    assert send(c, SESSION + "/setup", ADMIN | {"code": old}).status_code == 401
    assert send(c, SESSION + "/setup", ADMIN | {"code": new}).status_code == 200
    with pytest.raises(SystemExit):
        accounts.recover()
    monkeypatch.setattr(sys, "argv", ["app.accounts", "owner"])
    monkeypatch.setattr(accounts.getpass, "getpass", lambda _: "replacement phrase")
    with closing(sqlite3.connect(path)) as db, db:
        for key in ("pair:owner:192.0.2.10", "source:192.0.2.10", "pair:other:192.0.2.11"):
            db.execute("INSERT INTO attempts VALUES(?,9,unixepoch()+60,unixepoch()+60)", (key,))
    accounts.recover()
    with closing(sqlite3.connect(path)) as db:
        assert not db.execute("SELECT 1 FROM attempts").fetchone()
        assert not db.execute("SELECT 1 FROM browsers WHERE login='owner'").fetchone()
    assert c.get("/openapi.json").status_code == 401
    assert send(c, SESSION + "/login", ADMIN).status_code == 401
    assert send(c, SESSION + "/login", ADMIN | {"password": "replacement phrase"}).status_code == 200


def test_collector_fields_validate_together_and_keep_old_starts(admin, monkeypatch, caplog):
    start = (datetime.now(timezone.utc) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:00:00Z")
    main = {"device": "a", "from": start}
    inside = {"device": "h", "from": start, "networks": ["virtual"]}
    gateway = {"device": "g", "from": start}
    devices = [{"id": key, "name": key, "role": role, "address": f"192.0.2.{i}", "enabled": True}
               for i, (key, role) in enumerate((("a", "switch"), ("b", "switch"), ("g", "gateway"), ("h", "hypervisor")), 1)]
    network = {"id": "virtual", "name": "VM guests", "kind": "vms", "cidrs": ["192.0.2.0/24", "2001:db8::/48"]}
    webhook = "https://notify.example/hidden?key=synthetic"
    values = {"networks": [network], "devices": devices, "counting.main": [main, dict(main, device="b")],
              "counting.separate": True, "counting.internet": gateway, "counting.inside": [inside],
              "alerts.url": webhook, "alerts.kinds": ["silent", "backup"], "names.providers": False,
              "hosts": [{"name": "test", "addresses": ["192.0.2.11"], "network": "virtual"}]}
    for key, bad, path in [
        ("networks", [dict(network, cidrs=["192.0.2.1/24"])], "networks.0.cidrs.0"),
        ("networks", [network, {"id": "two", "name": "Other", "cidrs": ["2001:db8::/48"]}], "networks.1.cidrs.0"),
        ("devices", devices + [dict(devices[0], name="again", id="z")], "devices.4.address"),
        ("devices", [dict(devices[0], rate_mode="override")] + devices[1:], "devices.0.rate"),
        ("counting.main", [main, main], "counting.main.1.device"),
        ("counting.separate", False, "counting.separate"),
        ("counting.internet", main, "counting.internet.device"),
        ("counting.internet", dict(gateway, device="missing"), "counting.internet.device"),
        ("counting.inside", [dict(inside, networks=["other"])], "counting.inside.0.networks.0"),
        ("networks", [dict(network, kind="normal")], "counting.inside.0.networks.0"),
        ("counting.main", [main | {"from": "2000-01-01T00:00:00Z"}], "counting.main.0.from"),
        ("counting.main", [main | {"from": "2099-01-01T00:01:00Z"}], "counting.main.0.from"),
        ("backup.at", "25:00", "backup.at"), ("keep.raw_days", 400, "keep.endpoint_days"),
        ("alerts.url", webhook.replace("https:", "http:"), "alerts.url"), ("updates.check", 1, "updates.check"),
    ]:
        r = send(admin, SETTINGS, {"version": 1, "changes": values | {key: bad}}, "PUT")
        assert r.status_code == 422 and path in r.json()["fields"] and "synthetic" not in r.text, path
    values["networks"].append({"id": "two", "name": "Other", "cidrs": ["2001:db8:0:1::/64"]})
    edit = {"version": 1, "changes": values}
    preview = send(admin, SETTINGS + "/preview", edit)
    assert preview.json()["diff"]["alerts.url"]["after"]["value"] == "********"
    saved = send(admin, SETTINGS, edit, "PUT")
    assert saved.json()["settings"]["counting.main"]["value"] == values["counting.main"]
    assert webhook not in saved.text + preview.text + admin.get(SETTINGS).text + admin.get("/api/admin/audit").text + caplog.text

    class Later(datetime):
        @classmethod
        def now(cls, tz):
            return datetime.now(tz) + timedelta(days=1)

    monkeypatch.setattr(store, "datetime", Later)
    assert send(admin, SETTINGS, {"version": 2, "changes": {"backup.keep": 7}}, "PUT").status_code == 200
    changed = {"counting.main": [main | {"from": "2001-01-01T00:00:00Z"}]}
    assert send(admin, SETTINGS, {"version": 3, "changes": changed}, "PUT").status_code == 422


class Issuer:
    """In-process HTTPS substitute. Exercise real discovery, exchange and signed tokens."""

    origin = "https://issuer.example"
    key = RSAKey.generate_key(auto_kid=True)
    signing = key
    sock = None
    methods = ["S256"]
    status = 200
    changes = {}
    token_url = origin + "/token"

    def __init__(self, host, port, timeout):
        assert host == "issuer.example" and not port and timeout == 5

    def request(self, method, path, body, headers):
        if path == "/.well-known/openid-configuration":
            self.reply = {"code_challenge_methods_supported": self.methods, "issuer": self.origin, "authorization_endpoint": self.origin + "/authorize",
                          "token_endpoint": self.token_url, "jwks_uri": self.origin + "/keys"}
        elif path == "/keys":
            self.reply = {"keys": [self.key.as_dict()]}
        else:
            assert path == "/token" and method == "POST"
            data = parse_qs(body)
            assert headers["Authorization"].startswith("Basic ") and data["code"] == ["issued"]
            assert oidc.create_s256_code_challenge(data["code_verifier"][0]) == self.query["code_challenge"][0]
            now = int(time.time())
            claims = {"iss": self.origin, "sub": "42", "iat": now, "exp": now+60, "aud": "client",
                      "nonce": self.query["nonce"][0], "groups": ["ops", "read"]} | self.changes
            self.reply = {"id_token": jwt.encode({"alg": "RS256", "kid": self.key.kid}, claims, self.signing)}

    def getresponse(self):
        return self

    def read(self, size):
        return json.dumps(self.reply).encode()[:size]

    def close(self):
        pass


def test_oidc_test_then_enable_pkce_single_use_and_role_checks(admin, site, monkeypatch, caplog):
    monkeypatch.setattr(oidc.http.client, "HTTPSConnection", Issuer)
    edit = {"oidc.issuer": Issuer.origin, "oidc.client_id": "client", "oidc.secret": "demo phrase",
            "oidc.admin_groups": ["ops"], "oidc.viewer_groups": ["read"]}
    assert send(admin, SETTINGS, {"version": 1, "changes": edit}, "PUT").status_code == 200
    assert send(admin, SESSION + "/login", ADMIN).status_code == 200
    enable = {"version": 2, "changes": {"oidc.enabled": True}}
    assert send(admin, SETTINGS, enable, "PUT").status_code == 422

    def start(c, path=SESSION + "/oidc"):
        target = urlsplit(send(c, path).json()["url"])
        Issuer.query = q = parse_qs(target.query)
        assert q["code_challenge_method"] == ["S256"] and q["response_type"] == ["code"]
        assert q["redirect_uri"] == [ORIGIN + oidc.CALLBACK]
        return {"code": "issued", "state": q["state"][0]}

    # Only fixed categories reach the admin. Never echo exception or token text.
    for error, reason in ((oidc.ssl.SSLCertVerificationError, "certificate"), (OSError, "address"), (ValueError, "answer")):
        with monkeypatch.context() as bad:
            def refuse(*args):
                raise error("private provider detail")
            bad.setattr(oidc, "https", refuse)
            assert send(admin, "/api/admin/oidc/test").json() == {"error": reason}
    for reason in ("client", "group"):
        params = start(admin, "/api/admin/oidc/test")
        with monkeypatch.context() as bad:
            if reason == "client":
                bad.setattr(Issuer, "status", 401)
            else:
                bad.setattr(Issuer, "changes", {"groups": ["private provider detail"]})
            assert admin.get(oidc.CALLBACK, params=params).headers["location"] == f"/#/admin/oidc?test={reason}"
    assert "private provider detail" not in caplog.text
    other = client(admin.app)
    other.get(SESSION)
    with closing(sqlite3.connect(site[2])) as db:
        before = db.execute("PRAGMA data_version").fetchone()
        params = start(admin, "/api/admin/oidc/test")
        assert db.execute("PRAGMA data_version").fetchone() == before
    # A test always ends in Admin, and only in the browser that began it.
    for c, end in ((other, "failed"), (admin, "admin"), (admin, "failed")):
        assert c.get(oidc.CALLBACK, params=params).headers["location"] == f"/#/admin/oidc?test={end}"
    params = start(admin, "/api/admin/oidc/test")
    damaged = params | {"state": params["state"].removeprefix(oidc.TESTING)}
    assert admin.get(oidc.CALLBACK, params=damaged).status_code == 401
    with monkeypatch.context() as later:
        after = time.time() + 301
        later.setattr(time, "time", lambda: after)
        assert admin.get(oidc.CALLBACK, params=params).headers["location"].endswith("test=failed")
    assert send(admin, SETTINGS, enable, "PUT").status_code == 200
    assert send(admin, SESSION + "/login", ADMIN).status_code == 200
    with monkeypatch.context() as busy:
        async def unavailable(*args):
            raise accounts.Busy
        busy.setattr(admin.app.state.provider, "submit", unavailable)
        for _ in range(5):
            params = start(other)
        reply = other.get(oidc.CALLBACK, params=params)
        assert reply.status_code == 429 and reply.headers["content-type"].startswith("text/html")
        with closing(sqlite3.connect(site[2])) as db:
            before = db.execute("PRAGMA data_version").fetchone()
            params = start(other)
            assert db.execute("PRAGMA data_version").fetchone() == before
    assert send(admin, SETTINGS, {"version": 3, "changes": {"backup.keep": 7}}, "PUT").status_code == 200
    assert other.get(oidc.CALLBACK, params=params).status_code == 401
    for change in ({"iss": "https://elsewhere.example"}, {"aud": "else"}, {"azp": "else"}, {"exp": 1},
                   {"nonce": "other"}, {"groups": []}, {"groups": "ops"}, {"groups": ["unmapped"]}):
        monkeypatch.setattr(Issuer, "changes", change)
        assert other.get(oidc.CALLBACK, params=start(other)).status_code == 401
    assert "Sign-in failed." in other.get(oidc.CALLBACK, params=start(other)).text
    monkeypatch.setattr(Issuer, "changes", {"groups": ["read"], "preferred_username": "owner"})
    with monkeypatch.context() as bad:
        bad.setattr(Issuer, "signing", RSAKey.generate_key())
        assert other.get(oidc.CALLBACK, params=start(other)).status_code == 401
    with monkeypatch.context() as bad:
        bad.setattr(Issuer, "token_url", "https://elsewhere.example/token")
        assert send(other, SESSION + "/oidc").status_code == 200  # cached discovery
        assert send(admin, "/api/admin/oidc/test").status_code == 401  # always fresh
        provider = admin.app.state.provider
        issuer, expiry, meta = provider.cached
        assert 0 < expiry - time.monotonic() <= 300
        bad.setattr(provider, "cached", (issuer, 0, meta))
        assert send(other, SESSION + "/oidc").status_code == 401
    params = start(other)
    assert other.get(oidc.CALLBACK, params=params).headers["location"] == "/"
    # The provider's name is shown. It is not the local admin of that name.
    assert other.get(SESSION).json().items() >= {"role": "viewer", "name": "owner", "kind": "oidc"}.items()
    assert other.get(SETTINGS).status_code == 403 and send(other, SESSION + "/tokens", {"name": "x"}).status_code == 401
    assert oidc.readable({"preferred_username": "a\u202eb", "email": "kim@example.net", "sub": "42"}) == "kim@example.net"
    assert oidc.readable({"email": " ", "sub": "0123456789abcdefghi"}) == "0123456789abcdef"
    assert "demo phrase" not in caplog.text
    assert send(admin, SETTINGS, {"version": 4, "changes": {"oidc.enabled": False}}, "PUT").status_code == 200
    assert other.get("/openapi.json").status_code == 401


def test_next_backup_follows_local_schedule(admin, site, monkeypatch):
    from app import worker

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return cls(2030, 3, 9, 4, 0, tzinfo=tz)

    monkeypatch.setattr(worker, "datetime", Clock)
    config = store.Config(timezone="America/New_York")
    state = {"backup": {"list": [], "last_ok": None}}

    def next_run():
        with closing(sqlite3.connect(site[2])) as db, db:
            worker.schedule(db, 1, config, state)
            worker.publish(db, state)
        return admin.get("/api/admin/state").json()["backup"]["next"]

    assert next_run() == datetime.fromisoformat("2030-03-09T04:20:00-05:00").timestamp()
    state["backup_day"] = "2030-03-09"
    assert next_run() == datetime.fromisoformat("2030-03-10T04:20:00-04:00").timestamp()
    config.backup.at = "02:20"
    assert next_run() == datetime.fromisoformat("2030-03-10T03:00:00-04:00").timestamp()
    config.backup.enabled = False
    assert next_run() is None


def test_polling_does_not_extend_a_session_or_report_stale_health(admin, site):
    with closing(sqlite3.connect(site[2])) as db:
        db.execute("UPDATE sessions SET seen=unixepoch()-120")
        db.execute("UPDATE worker SET updated=unixepoch()-121,snapshot=?", (json.dumps({"collector": "ok"}),))
        db.commit()
        seen = db.execute("SELECT max(seen) FROM sessions").fetchone()
        data = admin.get("/api/admin/state").json()
        assert data["updated"] and data["collector"]["state"] == "unknown"
        assert admin.get("/api/admin/jobs", headers={"X-Background": "1"}).status_code == 200
        assert db.execute("SELECT max(seen) FROM sessions").fetchone() == seen
        assert admin.get(SETTINGS).status_code == 200
        assert db.execute("SELECT max(seen) FROM sessions").fetchone() > seen


def test_a_stuck_restore_can_go_back(admin, site):
    now, before = "20291231T092000Z", "20300101T120000Z"
    with closing(sqlite3.connect(site[2])) as db:
        def job(kind, state, safety):
            number = db.execute("INSERT INTO jobs(kind,version,args,state,step,tries,safety) VALUES(?,1,?,?,'import',4,?)",
                                (kind, json.dumps({"name": now}), state, safety)).lastrowid
            db.commit()
            return number
        for wrong in (job("restore", "running", before), job("restore", "attention", None), job("rebuild", "attention", before)):
            assert send(admin, f"/api/admin/jobs/{wrong}/back", {}).status_code == 409
        stuck = job("restore", "attention", before)
        assert send(admin, f"/api/admin/jobs/{stuck}/back", {}).status_code == 202
        # Still half way through ("import"): the worker must not make another safety backup of the broken state.
        assert db.execute("SELECT args,state,step,tries,safety FROM jobs WHERE id=?", (stuck,)).fetchone() == (
            json.dumps({"name": before}, separators=(",", ":")), "waiting", "import", 0, before)


def test_only_admin_can_queue_current_typed_jobs(admin):
    path = "/api/admin/jobs"
    body = {"kind": "restore", "version": 1, "args": {"name": "../settings.db"}}
    assert send(admin, path, body).status_code == 422
    assert send(admin, path, {"kind": "backup", "version": 0}).status_code == 409
    assert not admin.get(path).json()
    assert send(admin, path, {"kind": "backup", "version": 1}).status_code == 202
    assert admin.get(path).json()[0]["state"] == "waiting"
    assert admin.get("/api/admin/state").json()["collector"]["state"] == "unknown"
    viewer = dict(ADMIN, login="guest")
    assert send(admin, USERS, viewer).status_code == 204
    other = client(admin.app)
    assert send(other, SESSION + "/login", viewer).status_code == 200
    assert other.get(path).status_code == other.get("/api/admin/state").status_code == 403
    assert send(other, path, {"kind": "backup", "version": 1}).status_code == 403
    assert len(admin.get(path).json()) == 1


@pytest.mark.parametrize("loads", [16, 4200])
def test_guest_page_loads_do_not_interrupt_login(admin, site, loads):
    person = client(admin.app)
    headers = {"Origin": ORIGIN, "X-CSRF-Token": person.get(SESSION).json()["csrf"]}
    for _ in range(loads):
        admin.cookies.clear()
        assert admin.get("/signin").status_code == 200
    assert person.post(SESSION + "/login", headers=headers, json=ADMIN).status_code == 200
    with closing(sqlite3.connect(site[2])) as db:
        assert not db.execute("SELECT 1 FROM sessions WHERE kind='guest'").fetchone()


def test_backoff_is_local_to_peer_and_known_browser(admin, site, caplog):
    assert send(admin, SESSION + "/logout").status_code == 204
    stranger = client(admin.app)
    wrong = ADMIN | {"password": "synthetic mistake"}
    for _ in range(2):
        assert send(stranger, SESSION + "/login", wrong).status_code == 401
    with closing(sqlite3.connect(site[2])) as db, db:
        db.execute("UPDATE attempts SET until=unixepoch()+60")
    assert send(stranger, SESSION + "/login", ADMIN).status_code == 401
    assert send(client(admin.app, "192.0.2.5"), SESSION + "/login", ADMIN).status_code == 200
    assert send(admin, SESSION + "/login", ADMIN).status_code == 200
    assert send(stranger, SESSION + "/login", ADMIN).status_code == 401
    assert caplog.text.count("192.0.2.10") == 1 and "owner" in caplog.text and wrong["password"] not in caplog.text
    previous = admin.cookies[COOKIE + "-device"]
    assert send(admin, SESSION + "/password", {"current": ADMIN["password"], "password": "new synthetic pass"}).status_code == 204
    assert admin.cookies[COOKIE + "-device"] != previous
    with closing(sqlite3.connect(site[2])) as db:
        assert db.execute("SELECT id FROM browsers").fetchall() == [(store.digest(admin.cookies[COOKIE + "-device"]),)]
    assert send(admin, SESSION + "/login", ADMIN | {"password": "new synthetic pass"}).status_code == 200


def test_twenty_remembered_browsers(admin, site):
    with closing(sqlite3.connect(site[2])) as db, db:
        db.executemany("INSERT INTO browsers VALUES(?,'owner',unixepoch()+600)", ((str(i),) for i in range(19)))
        db.commit()
        assert send(client(admin.app), SESSION + "/login", ADMIN).status_code == 200
        ids = db.execute("SELECT id FROM browsers ORDER BY rowid").fetchall()
        assert len(ids) == 20 and ids[0] == ("0",)


def test_failure_log_counts_only_valid_names(admin, site, caplog):
    with closing(sqlite3.connect(site[2])) as db, db:
        db.execute("INSERT INTO attempts VALUES('source:192.0.2.10',9,unixepoch()+60,unixepoch()+60)")
    c = client(admin.app)
    for name in ["invalid name"] + [f"person{i}" for i in range(23)]:
        assert send(c, SESSION + "/login", ADMIN | {"login": name}).status_code == 401
    assert "invalid name" not in caplog.text
    assert caplog.text.count("Sign-in failed:") == 20
    assert caplog.text.count("more failures from 192.0.2.10") == 1


def test_hash_busy_and_setup_precheck(site, monkeypatch):
    c, code, _ = site
    waits = []
    async def busy(key, *args):
        waits.append(key)
        raise accounts.Busy
    monkeypatch.setattr(c.app.state.hashes, "run", busy)
    for _ in range(5):
        assert send(c, SESSION + "/setup", ADMIN | {"code": "wrong"}).status_code == 401
    reply = send(c, SESSION + "/setup", ADMIN | {"code": code})
    assert waits == [None] and reply.status_code == 429 and reply.json()["error"] == "Busy, try again"


def test_short_idle_refreshes_halfway(admin, site):
    assert send(admin, SETTINGS, {"version": 1, "changes": {"session.idle": 60}}, "PUT").status_code == 200
    assert send(admin, SESSION + "/login", ADMIN).status_code == 200
    with closing(sqlite3.connect(site[2])) as db, db:
        db.execute("UPDATE sessions SET seen=unixepoch()-31")
        db.commit()
        assert admin.get(SETTINGS).status_code == 200
        assert db.execute("SELECT seen>unixepoch()-30 FROM sessions").fetchone()[0]


def test_guest_hashes_leave_known_browser_and_pages_free(admin, monkeypatch):
    viewer = {"login": "reader", "password": "viewer pass phrase"}
    assert send(admin, USERS, viewer).status_code == 204
    entered, release = threading.Event(), threading.Event()
    running = []
    original = accounts.matches

    def verify(hashed, password):
        if password == viewer["password"]:
            running.append(threading.current_thread().name)
            entered.set()
            release.wait(5)
            return False
        return original(hashed, password)

    monkeypatch.setattr(accounts, "matches", verify)
    guest = client(admin.app)
    csrf = guest.get(SESSION).json()["csrf"]
    headers = {"Origin": ORIGIN, "X-CSRF-Token": csrf, "Cookie": f"{COOKIE}={guest.cookies[COOKIE]}"}
    with ThreadPoolExecutor(40) as pool:
        requests = [pool.submit(admin.post, SESSION + "/login", headers=headers,
                                json=viewer | {"login": name}) for name in ("reader", "owner") * 20]
        try:
            assert entered.wait(2)
            time.sleep(0.25)
            start = time.monotonic()
            assert admin.get("/").status_code == 200
            assert time.monotonic() - start < 0.5
            assert len(running) == 1
            assert send(admin, SESSION + "/login", ADMIN).status_code == 200
            assert len(running) == 1
        finally:
            release.set()
        assert requests[0].result().status_code in (401, 429)


def test_session_reads_during_write_and_full_disk(admin, site, monkeypatch):
    with closing(sqlite3.connect(site[2])) as db, db:
        db.execute("UPDATE sessions SET seen=unixepoch()-65")
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        assert admin.get(SETTINGS).status_code == 200
    def full(*args):
        exc = sqlite3.OperationalError("detail")
        exc.sqlite_errorcode = sqlite3.SQLITE_FULL
        raise exc
    monkeypatch.setattr(Store, "save", full)
    r = send(admin, SETTINGS, {"version": 1, "changes": {"max_seconds": 6}}, "PUT")
    assert r.status_code == 507 and r.json()["error"] == "The disk is full"
    assert admin.get(SETTINGS).status_code == 200
    monkeypatch.setattr(oidc, "check_state", full)
    r = client(admin.app).get(oidc.CALLBACK, params={"state": "unknown", "code": "unused"})
    assert r.status_code == 507 and r.json()["error"] == "The disk is full"
    assert "set-cookie" not in r.headers


def test_client_disconnect_is_quiet(admin, monkeypatch, caplog):
    from starlette.requests import ClientDisconnect

    async def disconnected(request):
        raise ClientDisconnect

    monkeypatch.setattr("app.admin.body", disconnected)
    r = send(admin, SESSION + "/logout")
    assert "Request failed" not in caplog.text
    assert r.status_code == 400 and admin.get(SETTINGS).status_code == 200


def test_default_gateway_is_not_an_identity_provider(tmp_path, monkeypatch, capsys):
    original = store.Path.read_text
    def routes(path, *args, **kw):
        if str(path) == "/proc/net/route":
            return "Iface Destination Gateway Flags\neth0 00000000 010012AC 0003\n"
        return original(path, *args, **kw)
    monkeypatch.setattr(store.Path, "read_text", routes)
    monkeypatch.setenv("HEAVY_FLOW_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("HEAVY_FLOW_WEB__ORIGIN", ORIGIN)
    with client(create_app(Settings())) as c:
        code = capsys.readouterr().out.split()[-1]
        assert send(c, SESSION + "/setup", ADMIN | {"code": code}).status_code == 200
        edit = {"version": 1, "changes": {"proxy.enabled": True, "proxy.trusted_peer": ["172.18.0.1"]}}
        r = send(c, SETTINGS, edit, "PUT")
        assert r.status_code == 422 and "gateway" in r.json()["fields"]["proxy.trusted_peer"]


def test_gateway_change_keeps_local_recovery(site, admin, monkeypatch, caplog):
    peer = "192.0.2.25"
    settings = {"proxy.enabled": True, "proxy.trusted_peer": [peer]}
    assert send(admin, SETTINGS, {"version": 1, "changes": settings}, "PUT").status_code == 200
    monkeypatch.setattr(store, "default_gateways", lambda: {peer})
    monkeypatch.setenv("HEAVY_FLOW_WEB__TLS_HELPER", json.dumps([peer]))
    with client(create_app(Settings()), peer) as c:
        assert "gateway" in caplog.text
        assert c.get(SESSION, headers={"X-Authentik-Username": "reader"}).json()["kind"] == "guest"
        assert send(c, SESSION + "/login", ADMIN).status_code == 200
        for path, method in ((SETTINGS + "/preview", "POST"), (SETTINGS, "PUT")):
            r = send(c, path, {"version": 2, "changes": {"proxy.enabled": True}}, method)
            assert r.status_code == 422 and "gateway" in r.json()["fields"]["proxy.trusted_peer"]
        assert send(c, SETTINGS, {"version": 2, "changes": {"proxy.trusted_peer": ["192.0.2.26"]}}, "PUT").status_code == 200


def test_proxy_never_mints_for_refused_requests(admin, site):
    peer = "192.0.2.25"
    settings = {"proxy.enabled": True, "proxy.trusted_peer": [peer]}
    assert send(admin, SETTINGS, {"version": 1, "changes": settings}, "PUT").status_code == 200
    edge = client(admin.app, peer)
    edge.headers["X-Authentik-Username"] = "reader"
    assert edge.post(SESSION + "/logout").status_code == 401
    assert edge.get(SETTINGS).status_code == 403
    assert edge.get("/missing").status_code == 404
    with closing(sqlite3.connect(site[2])) as db:
        assert not db.execute("SELECT 1 FROM sessions WHERE kind='proxy'").fetchone()
        for _ in range(21):
            edge.cookies.clear()
            assert edge.get(SESSION).json()["role"] == "viewer"
        assert db.execute("SELECT count(*) FROM sessions WHERE kind='proxy'").fetchone()[0] == 20


def test_admin_audit_paging_and_token_cap(admin):
    tokens = SESSION + "/tokens"
    for i in range(20):
        assert send(admin, tokens, {"name": str(i)}).status_code == 200
    assert send(admin, tokens, {"name": "extra"}).status_code == 422
    audit_url = "/api/admin/audit"
    first = admin.get(audit_url, params={"limit": 2}).json()
    assert len(first) == 2
    assert admin.get(audit_url, params={"before": first[-1]["id"]}).json()[0]["id"] < first[-1]["id"]
    viewer = ADMIN | {"login": "reader"}
    assert send(admin, USERS, viewer).status_code == 204
    assert send(client(admin.app), SESSION + "/login", viewer).status_code == 200
    assert admin.get(audit_url, params={"limit": 1}).json()[0]["action"] == "create"
    assert admin.get(audit_url, params={"viewer": True}).json()[0]["actor"] == "local:reader"


def test_retired_secrets_leave_history(admin, site):
    for version, values in enumerate(({"oidc.secret": "old value", "alerts.url": "https://notify.example/old"},
                                      {"oidc.secret": "new value", "alerts.url": None}), 1):
        assert send(admin, SETTINGS, {"version": version, "changes": values}, "PUT").status_code == 200
        assert send(admin, SESSION + "/login", ADMIN).status_code == 200
    with closing(sqlite3.connect(site[2])) as db:
        history = str(db.execute("SELECT document FROM config").fetchall())
        assert "old" not in history and "new value" in history


def test_home_http_hosts_origin_warning_and_font(tmp_path, monkeypatch):
    monkeypatch.setenv("HEAVY_FLOW_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("HEAVY_FLOW_WEB__ORIGIN", raising=False)
    with client(create_app(Settings()), "172.18.0.1", "http://flow.lan:8080") as c:
        response = c.get(SESSION)
        assert response.json().get("encrypted") is False
        flags = response.headers["set-cookie"].lower()
        assert "httponly" in flags and "samesite=lax" in flags and "secure" not in flags
        assert "Not encrypted." in c.get("/signin").text
        assert "Not encrypted." in c.get("/setup").text
        assert c.get("/static/fonts/heavy-flow-text.woff2").status_code == 200
        for host in ("flow", "x.local", "x.home.arpa", "192.168.1.1", "[fd00::1]"):
            assert c.get(SESSION, headers={"host": host + ":8080"}).status_code == 200
        for host in ("example.org", "bad.local.example", "192.0.2.1", "127.0.0.1@x", "[2001:db8::1]"):
            assert c.get(SESSION, headers={"host": host}).status_code == 401
        assert client(c.app, "192.0.2.10", "http://flow.lan").get(SESSION).status_code == 401
        csrf = c.get(SESSION).json()["csrf"]
        assert c.post(SESSION + "/setup", headers={"origin": "http://flow.lan", "x-csrf-token": csrf}).status_code == 401


def test_brackets_are_only_for_ipv6(tmp_path, monkeypatch):
    monkeypatch.setenv("HEAVY_FLOW_WEB__ORIGIN", "https://[v1.flow]")
    with pytest.raises(RuntimeError, match="origin"):
        Store(tmp_path)


def test_only_explicit_tls_helper_supplies_scheme_and_last_peer(tmp_path, monkeypatch):
    monkeypatch.setenv("HEAVY_FLOW_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("HEAVY_FLOW_WEB__ORIGIN", ORIGIN)
    monkeypatch.setenv("HEAVY_FLOW_WEB__TLS_HELPER", '["192.0.2.20"]')
    with client(create_app(Settings()), "192.0.2.20", "http://flow.example") as c:
        headers = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "192.0.2.19, 192.0.2.8"}
        assert client(c.app, origin="http://flow.example").get(SESSION, headers=headers).status_code == 401
        r = c.get(SESSION, headers=headers)
        assert r.status_code == 200 and r.json()["encrypted"] and "Secure" in r.headers["set-cookie"]
        assert c.get(SESSION, headers=headers | {"X-Forwarded-For": "invalid"}).status_code == 401
        headers.update({"Origin": ORIGIN, "X-CSRF-Token": r.json()["csrf"], "Cookie": f"{COOKIE}={r.cookies[COOKIE]}"})
        assert c.post(SESSION + "/login", headers=headers, json=ADMIN).status_code == 401
        with closing(sqlite3.connect(tmp_path / "heavy-flow.sqlite3")) as db:
            assert ("source:192.0.2.8",) in db.execute("SELECT key FROM attempts").fetchall()


def test_local_sign_in_survives_the_end_of_https(admin, site, monkeypatch):
    on = {"proxy.enabled": True, "proxy.trusted_peer": ["192.0.2.25"]}
    assert send(admin, SETTINGS, {"version": 1, "changes": on}, "PUT").status_code == 200
    provider = {"oidc.enabled": True, "oidc.issuer": "https://id.example", "oidc.client_id": "x", "oidc.admin_groups": ["ops"]}
    with closing(sqlite3.connect(site[2])) as db, db:
        db.execute("UPDATE config SET document=json_patch(document,?)", (json.dumps(provider),))
        db.execute("UPDATE policy SET tested=?", (store.Config.model_validate(Store.validate(provider)).oidc.fingerprint(),))
    home = "http://flow.lan:8080"
    monkeypatch.delenv("HEAVY_FLOW_WEB__ORIGIN")
    with client(create_app(Settings()), "192.168.1.9", home) as c:
        def write(path, data, method="POST"):
            return c.request(method, path, json=data, headers={"Origin": home, "X-CSRF-Token": c.get(SESSION).json()["csrf"]})
        assert write(SESSION + "/login", ADMIN).json()["oidc"] is False
        for key in ("oidc.enabled", "proxy.enabled"):
            assert write(SETTINGS, {"version": 2, "changes": {key: True}}, "PUT").json()["fields"] == {key: "Single sign-on requires HTTPS."}
            for value in ("", 0, [], 1, "true"):
                refused = write(SETTINGS, {"version": 2, "changes": {key: value}}, "PUT")
                assert refused.status_code == 422 and list(refused.json()["fields"]) == [key]
        assert write(SETTINGS, {"version": 2, "changes": {"oidc.client_id": "y"}}, "PUT").status_code == 200
    monkeypatch.setenv("HEAVY_FLOW_WEB__ORIGIN", ORIGIN)
    with client(create_app(Settings())) as c:
        assert send(c, SESSION + "/login", ADMIN).json()["oidc"] is False


def test_unknown_callback_gives_new_visitor_a_working_sign_in_form(admin):
    visitor = client(admin.app)
    reply = visitor.get(oidc.CALLBACK, params={"state": "unknown", "code": "unused"})
    assert reply.status_code == 401 and "Sign-in failed." in reply.text
    assert visitor.get(SESSION).json()["csrf"] in reply.text


def test_oidc_requires_explicit_s256(monkeypatch):
    monkeypatch.setattr(oidc.http.client, "HTTPSConnection", Issuer)
    monkeypatch.setattr(Issuer, "methods", None)
    with pytest.raises(accounts.Denied):
        oidc.discovery(store.OIDC(issuer=Issuer.origin), oidc.Call())


def test_oidc_stops_a_trickling_reply(admin, monkeypatch):
    edit = {"oidc.issuer": Issuer.origin, "oidc.client_id": "client", "oidc.admin_groups": ["ops"]}
    assert send(admin, SETTINGS, {"version": 1, "changes": edit}, "PUT").status_code == 200
    assert send(admin, SESSION + "/login", ADMIN).status_code == 200
    # A real HTTP parser over a local socket pair. Every byte beats the inactivity timeout.
    reader, writer = socket.socketpair()
    def connection(*args, **kwargs):
        conn = oidc.http.client.HTTPConnection(*args, **kwargs)
        conn.sock = reader
        return conn
    def drip():
        writer.settimeout(3)
        assert writer.recv(2048).startswith(b"GET ")
        writer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\nConnection: close\r\n\r\n")
        for _ in range(200):
            try:
                writer.sendall(b" ")
            except BrokenPipeError:
                return True
            time.sleep(0.01)
        return False
    monkeypatch.setattr(oidc.http.client, "HTTPSConnection", connection)
    monkeypatch.setattr(oidc, "DEADLINE", 0.5)
    with reader, writer, ThreadPoolExecutor(1) as pool:
        closed = pool.submit(drip)
        assert send(admin, "/api/admin/oidc/test").status_code == 401
        assert closed.result(timeout=1)


def test_oidc_busy_does_not_hold_page_workers(admin, monkeypatch):
    edit = {"oidc.issuer": Issuer.origin, "oidc.client_id": "client", "oidc.admin_groups": ["ops"]}
    assert send(admin, SETTINGS, {"version": 1, "changes": edit}, "PUT").status_code == 200
    assert send(admin, SESSION + "/login", ADMIN).status_code == 200
    started, release = threading.Event(), threading.Event()
    def hang(*args):
        started.set()
        release.wait(8)
        raise accounts.Denied
    monkeypatch.setattr(oidc, "fetch", hang)
    monkeypatch.setattr(oidc, "DEADLINE", 1)
    url = "/api/admin/oidc/test"
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(send, admin, url)
        try:
            assert started.wait(5)
            assert admin.get(oidc.CALLBACK, params={"state": "unknown", "code": "unused"}).status_code == 401
            assert admin.get("/").status_code == 200
            assert waiting.result(timeout=2).status_code == 401
            start = time.monotonic()
            assert send(admin, url).status_code == 429  # underlying work is still held
            assert 2.9 <= time.monotonic() - start < 5
        finally:
            release.set()


def test_a_page_that_asks_for_news_does_not_keep_a_session_alive(admin, site):
    def seen(age=None):
        with closing(sqlite3.connect(site[2])) as db, db:
            if age:
                db.execute("UPDATE sessions SET seen=unixepoch()-?", (age,))
            return db.execute("SELECT unixepoch()-max(seen) FROM sessions WHERE role='admin'").fetchone()[0]

    seen(1000)
    assert admin.get(SETTINGS, headers={"X-Background": "1"}).status_code == 200 and seen() >= 1000
    assert admin.get(SETTINGS).status_code == 200 and seen() < 10
    seen(1801)
    assert admin.get(SETTINGS, headers={"X-Background": "1"}).status_code == 401


def test_only_the_first_device_counts_from_the_running_hour(admin, monkeypatch):
    class Clock(datetime):
        at = datetime(2030, 1, 1, 10, 20, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.at

    monkeypatch.setattr(store, "datetime", Clock)
    devices = [{"id": x, "address": f"192.0.2.{i}", "name": x, "role": "switch", "enabled": True} for i, x in enumerate("abc", 1)]

    def main(version, device, hour):
        changes = {"devices": devices, "counting.main": [{"device": device, "from": f"2030-01-01T{hour}:00:00Z"}]}
        return send(admin, SETTINGS, {"version": version, "changes": changes}, "PUT").status_code

    assert main(1, "a", "09") == 422
    assert main(1, "a", "10") == 200
    assert main(2, "b", "10") == 200  # takes over within the first hour
    Clock.at += timedelta(hours=1)
    assert main(3, "c", "11") == 422
    assert main(3, "c", "12") == 200


def test_who_signs_for_the_site_name():
    for name in ("flow", "heavy-flow.lan", "a.b.home.arpa", "flow.local", "flow.internal", "192.168.1.10"):
        assert own_authority(name)
    for name in ("flow.example.com", "lan.example.com", "flowlan.net"):
        assert not own_authority(name)
    # Compose puts this into an origin and a Caddyfile.
    for name in ("https://flow.lan", "flow.lan:443", "flow.lan/", "Flow.lan", "a b", "flow.lan\n", "{$HOME}", "*.example.com", "8.8.8.8", "1.2.3"):
        with pytest.raises((SystemExit, ValueError)):
            own_authority(name)
