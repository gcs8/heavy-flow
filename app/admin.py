"""Managed HTTP boundary. Nothing in this module is installed in external mode."""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import secrets
import sqlite3
import time
from datetime import datetime
from html import escape
from typing import Literal
from urllib.parse import parse_qsl, urlsplit

from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from app import accounts, oidc
from app.accounts import Busy, Denied
from app.errors import Refused
from app.query import parse_span
from app.status import Api
from app.store import Conflict, FieldError, Model, Store, audit, digest, enqueue
from app.ui import POLICY, STATIC, managed_page

PROBES = {"/livez", "/readyz"}
# What setup and sign-in need before anybody is signed in. The fonts are those the shared stylesheet names.
FONTS = re.findall(r"url\((fonts/[\w-]+\.woff2)\)", (STATIC / "style.css").read_text())
ASSETS = {"/static/" + name for name in (
    "style.css", "admin.css", "theme.js", "icon.svg", *FONTS, "js/door.js", "js/ask.js", "js/dom.js", "js/forms.js")}
FORMS = {"/setup", "/signin"}
START = FORMS | {"/api/session", oidc.CALLBACK}
PUBLIC_POST = {"/api/session/setup", "/api/session/login", "/api/session/oidc"}
DATA = {"/api/" + path for path in ("status", "overview", "year", "explore", "suggest", "talkers", "edges")}
FAILURE = "Sign-in failed. Check your details or try again later."


class Job(Model):
    kind: Literal["apply", "rebuild", "backup", "restore", "test_alert", "check_update"]
    version: int
    args: dict[str, str] = {}

    def check(self):
        if self.kind == "restore":
            if self.args.keys() != {"name"} or not re.fullmatch(r"20[0-9]{6}T[0-9]{6}Z", self.args["name"]):
                raise ValueError
        elif self.kind == "rebuild":
            if self.args.keys() != {"from", "to"} or self.args["from"] >= self.args["to"]:
                raise ValueError
            for value in self.args.values():
                if not re.fullmatch(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:00:00Z", value):
                    raise ValueError
                datetime.fromisoformat(value)
        elif self.args:
            raise ValueError


logger = logging.getLogger(__name__)
WARNING = "Not encrypted. Anyone who can listen in on this network can read your password. Use one you use nowhere else."
HOME = tuple(map(ipaddress.ip_network, ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                                         "::1/128", "fc00::/7", "fe80::/10")))


def peer_ip(value):
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        raise Denied from None
    if getattr(ip, "scope_id", None):
        raise Denied
    return getattr(ip, "ipv4_mapped", None) or ip


def home_host(host):
    if not re.fullmatch(r"(?:[a-zA-Z0-9.-]+|\[[0-9a-fA-F:.]+\])(?::[0-9]+)?", host):
        return False
    try:
        parsed = urlsplit("//" + host)
        name = parsed.hostname
        if host.startswith("["):
            ipaddress.IPv6Address(name)
        if not name or parsed.port == 0:
            return False
    except ValueError:
        return False
    if ":" in name or re.fullmatch(r"[0-9.]+", name):
        ip = peer_ip(name)
        return any(ip in net for net in HOME)
    return (("." not in name or name.endswith((".local", ".lan", ".home.arpa")))
            and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in name.split(".")))


def transport(request, store):
    headers = request.headers
    socket_peer = peer = peer_ip(request.client.host)
    scheme = request.scope["scheme"]
    if str(peer) in store.helpers:
        if headers.getlist("x-forwarded-proto") != ["https"] or not headers.getlist("x-forwarded-for"):
            raise Denied
        peer = peer_ip(headers.getlist("x-forwarded-for")[-1].split(",")[-1].strip())
        scheme = "https"
    hosts = headers.getlist("host")
    if len(hosts) != 1 or scheme != ("https" if store.tls else "http"):
        raise Denied
    allowed = hosts[0] == store.host if store.host else home_host(hosts[0])
    if not allowed:
        raise Denied
    if not store.tls and not any(peer in net for net in HOME):
        raise Denied
    request.state.origin = f"{scheme}://{hosts[0]}"
    request.state.encrypted = store.tls
    return str(peer), str(socket_peer)


class Save(Model):
    version: int
    changes: dict


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


async def body(request):
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 65536:
            raise ValueError
        raw.extend(chunk)
    media = request.headers.get("content-type", "").split(";")[0]
    request.state.form = media == "application/x-www-form-urlencoded"
    if request.state.form and request.scope["path"] in PUBLIC_POST:
        data = unique(parse_qsl(raw.decode(), keep_blank_values=True, strict_parsing=True, max_num_fields=5))
        csrf = data.pop("csrf", "")
    else:
        if raw and media != "application/json":
            raise ValueError
        data = json.loads(raw, object_pairs_hook=unique) if raw else {}
        csrf = request.headers.get("x-csrf-token", "")
    if not csrf.isascii() or not secrets.compare_digest(csrf, request.state.session.csrf):
        raise Denied
    request.state.data = data
    request.state.managed_body = True


def form_page(request, setup, status=200):
    title = "Make the first account" if setup else "Sign in"
    action = "setup" if setup else "login"
    hidden = f'<input type="hidden" name="csrf" value="{escape(request.state.session.csrf)}">'
    error = "Busy, try again" if status == 429 else FAILURE
    message = f'<p class="err" role="alert">{error}</p>' if status >= 400 else ""
    code = """<div class="fi"><label for="code">One-time code</label><input class="in code" id="code" name="code" autocomplete="one-time-code"
 autocapitalize="none" spellcheck="false" required></div>""" if setup else ""
    if not request.state.encrypted:
        message += f'<p class="note">{WARNING}</p>'
    provider = ""
    if not setup and request.state.config.oidc.enabled:
        provider = f'<div class="or">or</div><form class="fm" method="post" action="/api/session/oidc">{hidden}<button class="btn full">Use single sign-on</button></form>'
    form = f'''<div class="{"acc" if setup else "door"}"><div class="box pad fm"><h1>{title}</h1>{message}
<form class="fm" method="post" action="/api/session/{action}">{hidden}{code}
<div class="fi"><label for="login">User name</label><input class="in" id="login" name="login" autocomplete="username" autocapitalize="none"
 spellcheck="false" pattern="[a-zA-Z0-9_.\\-]{{1,64}}" required></div>
<div class="fi"><label for="password">Password</label><input class="in" id="password" name="password" type="password"
 autocomplete="{"new-password" if setup else "current-password"}" minlength="12" maxlength="512" required><small>At least 12 characters.</small></div>
<button class="btn main full">{title}</button></form>{provider}</div></div>'''
    if request.state.session.role and status < 400:
        # Never ask somebody who is signed in for an account again. The page that belongs here needs scripts.
        form = '<h1>You are signed in</h1><p>The next page needs JavaScript. <a href="/">Go to the site</a></p>'
    # Works without scripts. door.js puts the full page in its place.
    return HTMLResponse(managed_page(request, "door.html").replace("<!--form-->", form),
        status_code=status,
        headers={"Content-Security-Policy": POLICY.replace("form-action 'none'", "form-action 'self'"),
                 "Referrer-Policy": "same-origin"})


def problem(status, message=FAILURE):
    return JSONResponse({"error": message}, status)


def invalid_settings(exc):
    # Pydantic error text, extra keys and input may contain a client secret or webhook.
    fields = {}
    if isinstance(exc, FieldError):
        fields[exc.path] = str(exc)
    else:
        for error in exc.errors(include_input=False, include_url=False):
            cause = error.get("ctx", {}).get("error")
            if isinstance(cause, FieldError):
                fields[cause.path] = str(cause)
            else:
                loc = error["loc"][:-1] if error["type"] == "extra_forbidden" else error["loc"]
                path = ".".join(map(str, loc)) or "changes"
                fields[path] = "Use a full UTC hour, such as 2030-01-01T14:00:00Z." if path.endswith(".from") else "Check this value."
    return JSONResponse({"error": next(iter(fields.values())), "fields": fields}, 422)


def install(app: FastAPI, store: Store):
    cookie = "__Host-heavy-flow" if store.tls else "heavy-flow"
    device_cookie = cookie + "-device"
    app.router.redirect_slashes = False

    def configure(config):
        api = app.state.api
        changed = config.apply(api.settings)
        api.db.reconfigure(changed)
        app.state.api = Api(changed, api.hosts if changed.hosts_file else config.host_file(), api.db)
        app.state.config = config

    def writing_history(request):
        with store.transaction(write=False) as db:
            hour, restoring = db.execute("""SELECT json_extract(snapshot,'$.writing_hour'), EXISTS
                (SELECT 1 FROM jobs WHERE kind='restore' AND step='import' AND state!='done') FROM worker""").fetchone()
        if restoring:
            return problem(503, "Updating history. Try again shortly.")
        if hour is None or request.url.path == "/api/suggest":
            return
        params = request.query_params
        try:
            span = parse_span(params.get("last"), params.get("from"), params.get("to"),
                              "365d" if request.url.path == "/api/year" else "24h")
        except Refused:
            return  # Let the route report a bad question normally.
        end = span.end.timestamp() if span.end else int(time.time()) // 3600 * 3600
        start = span.start.timestamp() if span.start else end - span.hours * 3600
        if start <= hour < end:
            return JSONResponse({"error": "This hour is being counted again.", "code": "rebuilding_hour"},
                                status_code=503, headers={"Retry-After": "2"})

    async def authorize(request):
        if request.scope.get("root_path"):
            raise Denied  # Paths in this policy are relative to the site root.
        path, method = request.scope["path"], request.method
        if method == "GET" and path in PROBES:
            request.state.caller = "probe"
            return
        headers = request.headers
        peer, socket_peer = transport(request, store)
        if method == "GET" and path in ASSETS:
            return
        if any(key.lower() in {"access_token", "token", "api_token"} for key in request.query_params):
            raise Denied
        if "authorization" in headers:
            auth = headers.getlist("authorization")
            if (len(auth) != 1 or "cookie" in headers or not auth[0].startswith("Bearer ") or method != "GET"
                    or not (path in DATA or path.startswith("/api/hosts/"))):
                raise Denied
            session = await run_in_threadpool(accounts.bearer, store, auth[0][7:])
        else:
            if path == "/api/admin/state":
                headers = headers.mutablecopy()
                headers["x-background"] = "1"
            session, new, setup, config = await run_in_threadpool(
                accounts.browser, store, request.cookies.get(cookie, ""), socket_peer, headers,
                method == "GET" and path in START, method == "GET")
            request.state.new = new
            request.state.setup = setup
            request.state.config = config
            if config != getattr(app.state, "config", None):
                configure(config)
            request.state.peer = peer
        request.state.session = session
        if not session or not session.role:
            if path == "/" and method == "GET":
                return RedirectResponse("/setup" if request.state.setup else "/signin", 303)
            if not session or not ((method == "GET" and path in START) or (method == "POST" and path in PUBLIC_POST)):
                raise Denied
        if path.startswith("/api/admin") and session.role != "admin":
            return problem(403, "Admin required.")
        if path in DATA or path.startswith("/api/hosts/"):
            if busy := await run_in_threadpool(writing_history, request):
                return busy
        request.state.caller = session.actor
        if method not in ("GET", "HEAD", "OPTIONS"):
            if headers.getlist("origin") != [request.state.origin]:
                raise Denied
            await body(request)

    @app.middleware("http")
    async def protect(request: Request, call_next):
        session = None
        try:
            response = await authorize(request) or await call_next(request)
            session = getattr(request.state, "session", None)
            if session and session.kind == "proxy" and not session.id and 200 <= response.status_code < 300:
                request.state.new = await run_in_threadpool(accounts.accept_proxy, store, session, request.state.config)
            if request.scope["path"] in PROBES and response.status_code >= 400:
                response = problem(503, "Not ready.")
        except ClientDisconnect:
            response = Response(status_code=400)
        except Denied:
            response = problem(401)
        except Busy:
            response = problem(429, "Busy, try again")
        except Conflict:
            response = problem(409, "Settings changed. Reload and try again.")
        except (ValidationError, FieldError) as exc:
            if request.scope["path"].startswith("/api/admin/settings"):
                response = invalid_settings(exc)
            else:
                response = problem(422, "Check the supplied values.")
        except (ValueError, sqlite3.IntegrityError):
            response = problem(422, "Check the supplied values.")
        except Exception as exc:
            route = getattr(request.scope.get("route"), "path", "unmatched")
            logger.error("Request failed: %s on %s", type(exc).__name__, route)
            if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
                response = problem(507, "The disk is full")
            else:
                response = problem(500, "The request failed.")
        new = getattr(request.state, "new", None)
        # A failed callback can be a visitor's first page. Its form needs this guest cookie.
        if new and (response.status_code < 400 or (session and session.kind == "guest" and request.scope["path"] == oidc.CALLBACK)):
            response.set_cookie(cookie, new, httponly=True, secure=store.tls, samesite="lax", path="/")
        if getattr(request.state, "remember", None) and response.status_code < 400:
            response.set_cookie(device_cookie, request.state.remember, max_age=accounts.DEVICE_LIFE,
                                httponly=True, secure=store.tls, samesite="lax", path="/")
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers.setdefault("Content-Security-Policy", POLICY)
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    @app.get("/setup")
    @app.get("/signin")
    def form(request: Request):
        # An admin comes back to the steps after the first account.
        if request.scope["path"] == "/setup" and not request.state.setup and request.state.session.role != "admin":
            return RedirectResponse("/signin", 303)
        return form_page(request, request.scope["path"] == "/setup")

    @app.get("/api/session")
    def who(request: Request):
        session = request.state.session
        return {"kind": session.kind, "name": session.shown or session.name, "role": session.role, "csrf": session.csrf,
                "setup": request.state.setup, "oidc": request.state.config.oidc.enabled, "encrypted": store.tls}

    def signed_out(request):
        request.state.new = None
        response = Response(status_code=204)
        response.delete_cookie(cookie, secure=store.tls, httponly=True, samesite="lax")
        return response

    @app.post("/api/session/logout")
    def logout(request: Request):
        with store.transaction() as db:
            request.state.session.end(db)
        return signed_out(request)

    @app.post("/api/session/setup")
    @app.post("/api/session/login")
    @app.post("/api/session/password")
    async def sign_in(request: Request):
        state = request.state
        model = {"setup": accounts.Setup, "login": accounts.Credentials, "password": accounts.Change}[request.scope["path"].split("/")[-1]]
        try:
            data = model.model_validate(state.data)
            login = state.session.name if model is accounts.Change else data.login
            args = store, state.session, login, state.peer, data, request.cookies.get(device_cookie, "")
            _, keys, _ = await run_in_threadpool(accounts.precheck, *args)
            # A remembered browser has its own bucket. All unrecognized browsers
            # share one executor key, so they cannot occupy both threads.
            key = keys[0] if len(keys) == 1 else None
            result = await app.state.hashes.run(key, accounts.authenticate, *args)
        except (ValueError, Denied) as exc:
            if isinstance(exc, Denied):
                accounts.log_failure(store, state.peer, login)
            return form_page(request, model is accounts.Setup, 401) if state.form else problem(401)
        state.session, state.new, state.remember = result
        if state.session is None:
            return signed_out(request)
        state.setup = False
        return RedirectResponse("/", 303) if state.form else who(request)

    @app.post("/api/session/oidc")
    @app.post("/api/admin/oidc/test")
    async def start(request: Request):
        testing = request.scope["path"] == "/api/admin/oidc/test"
        try:
            link = await app.state.provider.start(store, request.state.session, request.state.config.oidc, testing)
        except oidc.ProviderError as exc:
            if testing:
                return problem(401, exc.reason)
            raise
        if request.state.form:
            return HTMLResponse(f'<a href="{escape(link)}">Continue to the sign-in provider</a>')
        return {"url": link}

    @app.get(oidc.CALLBACK)
    async def callback(request: Request):
        # The browser itself comes here, so every end is a page.
        testing = request.query_params.get("state", "").startswith(oidc.TESTING)
        try:
            params = unique(request.query_params.multi_items())
            session, provider = request.state.session, app.state.provider
            await run_in_threadpool(oidc.check_state, store, session, params["state"])
            if params.get("error") in ("invalid_client", "unauthorized_client"):
                raise oidc.ProviderError("client")
            result = await provider.request(session, oidc.finish, provider, store, session, params["state"], params["code"])
        except Busy:
            if not testing:
                return form_page(request, request.state.setup, 429)
            result = "busy"
        except (KeyError, ValueError, Denied) as exc:
            accounts.log_failure(store, request.state.peer, "OIDC")
            if not testing:
                return form_page(request, request.state.setup, 401)
            result = exc.reason if isinstance(exc, oidc.ProviderError) else "failed"
        if isinstance(result, str):
            return RedirectResponse(f"/#/admin/oidc?test={result}", 303)
        request.state.session, request.state.new = result
        return RedirectResponse("/", 303)

    @app.get("/api/admin/state")
    def state(request: Request):
        with store.transaction(write=False) as db:
            request.state.session.require(db, admin=True)
            updated, snapshot = db.execute("SELECT updated,snapshot FROM worker").fetchone()
            wanted = db.execute("SELECT max(version) FROM config").fetchone()[0]
        data = json.loads(snapshot)
        fields = ("collector", "since", "applied_version", "error", "devices", "unknown", "listening",
                  "seen_networks", "disk", "backup", "providers", "version", "truncated", "sample_limited", "restore_safety")
        result = {key: data.get(key) for key in fields}
        if not 0 <= time.time() - updated <= 120:
            result.update(collector="unknown", since=None, unknown=None, devices=None, seen_networks=None,
                          disk=None, providers=None, backup=None, truncated=None, sample_limited=None)
        if result["backup"] is not None:
            result["backup"]["next"] = data.get("backup_next")
        result["collector"] = dict(state=result["collector"] or "unknown", since=result["since"],
                                   error=result["error"], applied_version=result["applied_version"], wanted_version=wanted)
        return result | {"wanted_version": wanted, "updated": updated or None}

    @app.get("/api/admin/jobs")
    def jobs(request: Request):
        with store.transaction(write=False) as db:
            request.state.session.require(db, admin=True)
            return [dict(row) for row in db.execute("""SELECT id,kind,version,state,step,percent,started,error,tries,retry_at,safety,prerequisite,
                                                       CASE WHEN kind='restore' THEN json_extract(args,'$.name') END AS restore_name
                                                       FROM jobs ORDER BY id DESC LIMIT 100""")]

    @app.post("/api/admin/jobs/{number}/retry", status_code=202)
    def retry(request: Request, number: int):
        with store.transaction() as db:
            request.state.session.require(db, admin=True)
            if not db.execute("""UPDATE jobs SET state='waiting',tries=0,retry_at=NULL,error=NULL
                                 WHERE id=? AND state='attention'""", (number,)).rowcount:
                raise Conflict
            audit(db, request.state.session.actor, "retry", str(number))
            return {"id": number}

    @app.post("/api/admin/jobs/{number}/back", status_code=202)
    def back(request: Request, number: int):
        """A restore that stopped half way: finish it with the backup made just before it."""
        with store.transaction() as db:
            request.state.session.require(db, admin=True)
            if not db.execute("""UPDATE jobs SET args=json_object('name',safety),state='waiting',tries=0,retry_at=NULL,error=NULL
                                 WHERE id=? AND kind='restore' AND state='attention' AND safety IS NOT NULL""", (number,)).rowcount:
                raise Conflict
            audit(db, request.state.session.actor, "go back", str(number))
            return {"id": number}

    @app.post("/api/admin/jobs", status_code=202)
    def submit(request: Request):
        job = Job.model_validate(request.state.data)
        job.check()
        with store.transaction() as db:
            request.state.session.require(db, admin=True)
            if store.current(db)[0] != job.version:
                raise Conflict
            pending = [r[0] for r in db.execute("""SELECT kind FROM jobs WHERE state IN ('running','waiting','attention')
                       AND NOT (state='waiting' AND tries=0 AND retry_at IS NOT NULL)""")]
            if len(pending) >= 16 or "restore" in pending or (job.kind == "restore" and pending):
                raise Busy
            number = enqueue(db, job.kind, job.version, job.args)
            audit(db, request.state.session.actor, job.kind, str(number))
            return {"id": number}

    @app.get("/api/admin/settings")
    def settings(request: Request):
        with store.transaction(write=False) as db:
            version, stored, _ = store.current(db)
            return {"version": version, "settings": store.describe(stored)}

    @app.put("/api/admin/settings")
    @app.post("/api/admin/settings/preview")
    async def save(request: Request):
        data = Save.model_validate(request.state.data)
        session = request.state.session
        preview = request.method == "POST"

        def commit():
            with store.transaction(write=not preview) as db:
                session.require(db, admin=True)
                result = store.save(db, session.actor, data.version, data.changes, preview)
                return result, store.current(db)[2]

        result, config = await run_in_threadpool(commit)
        if not preview and result["version"] > getattr(app.state, "applied", 0):
            configure(config)
            app.state.applied = result["version"]
        return result

    @app.get("/api/admin/audit")
    def audit_rows(before: int | None = Query(None, ge=1, le=2**63-1), limit: int = Query(100, ge=1, le=100), viewer: bool = False):
        with store.transaction(write=False) as db:
            rows = db.execute("""SELECT rowid AS id,created,actor,action,target FROM audit
                                 WHERE admin=? AND rowid<? ORDER BY rowid DESC LIMIT ?""",
                              (not viewer, before or 2**63-1, limit))
            return [dict(row) for row in rows]

    @app.get("/api/admin/users")
    def users():
        with store.transaction(write=False) as db:
            return [dict(row) for row in db.execute("SELECT login,role,enabled FROM users ORDER BY login")]

    @app.post("/api/admin/users")
    async def add(request: Request):
        user = accounts.User.model_validate(request.state.data)
        await app.state.hashes.run(user.login, accounts.manage, store, request.state.session, user.login, user)
        return Response(status_code=204)

    @app.patch("/api/admin/users/{login}")
    @app.delete("/api/admin/users/{login}")
    async def edit(request: Request, login: str):
        change = accounts.Edit.model_validate(request.state.data) if request.method == "PATCH" else None
        args = store, request.state.session, login, change
        if change and change.password:
            await app.state.hashes.run(login, accounts.manage, *args)
        else:
            await run_in_threadpool(accounts.manage, *args)
        return Response(status_code=204)

    @app.get("/api/session/tokens")
    @app.post("/api/session/tokens")
    def tokens(request: Request):
        session = request.state.session
        with store.transaction(write=request.method != "GET") as db:
            session.require(db, local=True)
            if request.method == "GET":
                return [dict(r) for r in db.execute("SELECT id,name,expires FROM tokens WHERE owner=?", (session.name,))]
            data = accounts.Token.model_validate(request.state.data)
            db.execute("DELETE FROM tokens WHERE owner=? AND expires<=unixepoch()", (session.name,))
            if db.execute("SELECT count(*) FROM tokens WHERE owner=?", (session.name,)).fetchone()[0] >= 20:
                return problem(422, "Revoke a token first. Each account can have 20.")
            value = secrets.token_urlsafe(32)
            result = db.execute("INSERT INTO tokens(owner,name,digest,expires) VALUES(?,?,?,unixepoch()+?)",
                                (session.name, data.name, digest(value), data.days*86400))
            audit(db, session.actor, "issue token", str(result.lastrowid), admin=session.role == "admin")
            return {"id": result.lastrowid, "token": value}

    @app.delete("/api/session/tokens/{number}")
    def revoke(request: Request, number: int):
        session = request.state.session
        with store.transaction() as db:
            session.require(db, local=True)
            if not db.execute("DELETE FROM tokens WHERE id=? AND owner=?", (number, session.name)).rowcount:
                raise Denied
            audit(db, session.actor, "revoke token", str(number), admin=session.role == "admin")
        return Response(status_code=204)
