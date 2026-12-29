"""Authorization code flow. Testing follows the same path but grants no session."""

import asyncio
import base64
import hmac
import http.client
import json
import os
import secrets
import socket
import sqlite3
import ssl
import time
from contextlib import suppress
from ipaddress import ip_address, ip_network
from pathlib import Path
from urllib.parse import quote_plus, urlencode

from authlib.oauth2.rfc6749.parameters import prepare_grant_uri
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from authlib.oidc.core import CodeIDToken
from joserfc import jwt
from joserfc.jwk import KeySet
from starlette.concurrency import run_in_threadpool

from app.accounts import Denied, Workers, issue
from app.store import audit, digest, url

CALLBACK = "/api/session/callback"
MAX_BYTES = 1024 * 1024
DEADLINE = 10
TESTING = "test."  # Starts the state of a test, so that even a failed one finds its way back to Admin.


LAN = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))
SPECIAL = tuple(map(ip_network, ("192.0.0.0/24", "192.88.99.0/24", "168.63.129.16/32", "2001::/23",
                                 "2002::/16", "3fff::/20", "fd00:ec2::254/128", "fd20:ce::254/128")))


def allowed(ip, bridges):
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if ip.is_multicast or any(ip in net for net in (*SPECIAL, *bridges)):
        return False
    # Only native global unicast or private LAN. In particular exclude
    # translation/transition prefixes even on older Python ipaddress data.
    if any(ip in net for net in LAN):
        return True
    return ip.is_global and not ip.is_reserved and (ip.version == 4 or ip in ip_network("2000::/3"))


def public_socket(address, timeout, source_address=None):
    # Resolve only once, then connect to that exact numeric address. The TLS
    # handshake still authenticates the hostname from the URL.
    path = os.getenv("HF_BRIDGES")
    bridges = tuple(map(ip_network, Path(path).read_text().split())) if path else ()
    if path and not bridges:
        raise OSError("No container network information")
    results = socket.getaddrinfo(*address, type=socket.SOCK_STREAM)
    for _, _, _, _, target in results:
        if not allowed(ip_address(target[0]), bridges):
            raise OSError("Disallowed destination")
    if not results:
        raise OSError("No address")
    deadline = time.monotonic() + timeout
    for family, kind, protocol, _, target in results:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        sock = socket.socket(family, kind, protocol)
        try:
            sock.settimeout(remaining)
            sock.connect(target)
            return sock
        except OSError:
            sock.close()
    raise OSError("Destination unavailable")


def https(parts):
    conn = http.client.HTTPSConnection(parts.hostname, parts.port, timeout=5)
    conn._create_connection = public_socket
    return conn


class Call:
    """One deadline covers DNS, discovery, exchange, key fetch and verification."""

    def __init__(self):
        self.end = None
        self.sock = None

    def remaining(self):
        if self.end is None:
            self.end = time.monotonic() + DEADLINE
        seconds = self.end - time.monotonic()
        if seconds <= 0:
            raise Denied
        return seconds

    def stop(self):
        self.end = 0
        sock = self.sock
        if sock:
            with suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)


class ProviderError(Denied):
    """Only local reason codes can reach the admin test, never provider text."""

    def __init__(self, reason):
        self.reason = reason


class Provider(Workers):
    def __init__(self):
        super().__init__("oidc")
        self.cached = None

    async def request(self, session, work, *args):
        call = Call()
        future = await self.submit(session.id, work, call, *args)
        try:
            return await asyncio.wait_for(future, DEADLINE)
        except (sqlite3.Error, ProviderError):
            raise
        except ssl.SSLCertVerificationError:
            raise ProviderError("certificate") from None
        except OSError:
            raise ProviderError("address") from None
        except Exception:
            raise ProviderError("answer") from None
        finally:
            call.stop()

    async def start(self, store, session, oidc, testing):
        if not store.tls or not oidc.ready() or not (testing or oidc.enabled):
            raise Denied
        meta = None if testing else self.lookup(oidc)
        if not meta:
            meta = await self.request(session, self.metadata, oidc, testing)
        return await run_in_threadpool(begin, store, session, oidc, testing, meta)

    def lookup(self, provider):
        cached = self.cached
        if cached and cached[0] == provider.issuer and time.monotonic() < cached[1]:
            return cached[2]

    def metadata(self, call, provider, fresh=False):
        if not fresh and (cached := self.lookup(provider)):
            return cached
        meta = discovery(provider, call)
        call.remaining()
        self.cached = provider.issuer, time.monotonic()+300, meta
        return meta


def fetch(call, endpoint, form=None, secret=""):
    # No redirects, ambient proxies, cookies or URL logging. TLS uses system roots.
    parts = url(endpoint)
    conn = https(parts)
    conn.timeout = min(5, call.remaining())
    headers = {"Accept": "application/json"}
    if form:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        if secret:
            pair = quote_plus(form.pop("client_id")) + ":" + quote_plus(secret)
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
    try:
        conn.request("POST" if form else "GET", parts.path or "/", urlencode(form) if form else None, headers)
        # A socket inactivity timeout alone does not stop a trickling reply.
        call.sock = conn.sock
        call.remaining()
        response = conn.getresponse()
        if form and response.status in (400, 401, 403):
            raise ProviderError("client")
        if response.status != 200:
            raise Denied
        body = response.read(MAX_BYTES + 1)
        call.remaining()
        if len(body) > MAX_BYTES:
            raise Denied
        return json.loads(body)
    finally:
        call.sock = None
        conn.close()


def discovery(provider, call):
    issuer = provider.issuer
    meta = fetch(call, issuer.rstrip("/") + "/.well-known/openid-configuration")
    methods = meta.get("code_challenge_methods_supported")
    if meta["issuer"] != issuer or not isinstance(methods, list) or "S256" not in methods:
        raise Denied
    for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        parts = url(meta[key])
        if parts.scheme != "https" or parts.netloc != url(issuer).netloc:
            raise Denied
    return meta


def derive(store, session, db, payload):
    # Separate from guest cookies and from each other. A boot policy change
    # can invalidate an authorization even without a settings version bump.
    binding = db.execute("SELECT binding FROM policy WHERE id=1").fetchone()[0]
    context = f"oidc:{session.id}:{binding}:{payload}".encode()
    key = hmac.digest(store.guest_key, context, "sha256")
    return tuple(hmac.digest(key, purpose, "sha256").hex() for purpose in (b"state", b"nonce", b"pkce"))


def begin(store, session, oidc, testing, meta):
    with store.transaction(write=False) as db:
        version, _, config = store.current(db)
        session.require(db, admin=testing, idle=config.session.idle)
        if config.oidc != oidc:
            raise Denied
        payload = f"{TESTING if testing else ''}{version}.{int(time.time())+300}.{secrets.token_urlsafe(32)}"
        signature, nonce, verifier = derive(store, session, db, payload)
        state = payload + "." + signature
    return prepare_grant_uri(meta["authorization_endpoint"], oidc.client_id, "code",
                             redirect_uri=store.origin + CALLBACK, scope="openid profile groups", state=state,
                             nonce=nonce, code_challenge=create_s256_code_challenge(verifier), code_challenge_method="S256")


def readable(claims):
    """What the page calls this person. The provider's text, so it is shown and nothing else."""
    for name in (claims.get("preferred_username"), claims.get("email")):
        if isinstance(name, str) and 0 < len(name) <= 100 and name.isprintable() and name == name.strip():
            return name
    return claims["sub"][:16]


def identity(provider, call, oidc, callback, code, nonce, verifier):
    meta = provider.metadata(call, oidc)
    reply = fetch(call, meta["token_endpoint"], {"grant_type": "authorization_code", "client_id": oidc.client_id,
                  "redirect_uri": callback, "code": code, "code_verifier": verifier}, oidc.secret)
    keys = KeySet.import_key_set(fetch(call, meta["jwks_uri"]))
    token = jwt.decode(reply["id_token"], keys, algorithms=["RS256"])
    claims = CodeIDToken(token.claims, token.header, options={"iss": {"value": oidc.issuer}},
                         params={"client_id": oidc.client_id, "nonce": nonce, "access_token": reply.get("access_token")})
    claims.validate()
    groups = claims.get(oidc.groups_claim)
    sub = claims["sub"]
    if (claims.get("azp", oidc.client_id) != oidc.client_id or claims["iss"] != oidc.issuer
            or not isinstance(sub, str) or not 0 < len(sub) <= 255 or not sub.isprintable()
            or any(type(claims[k]) is not int for k in ("iat", "exp"))
            or claims["iat"] < time.time()-300 or claims["exp"] <= time.time()):
        raise Denied
    if not isinstance(groups, list) or not all(isinstance(g, str) for g in groups):
        raise ProviderError("group")
    for role, allowed in (("admin", oidc.admin_groups), ("viewer", oidc.viewer_groups)):
        if set(allowed).intersection(groups):
            return json.dumps([oidc.issuer, sub]), role, readable(claims)
    raise ProviderError("group")


def check_state(store, session, state):
    payload, _, signature = state.rpartition(".")
    if not signature.isascii() or len(signature) != 64 or len(payload) > 128:
        raise Denied
    testing = payload.startswith(TESTING)
    with store.transaction(write=False) as db:
        expected, nonce, verifier = derive(store, session, db, payload)
        if not secrets.compare_digest(signature, expected):
            raise Denied
        revision, expiry, _ = payload.removeprefix(TESTING).split(".")
        version, _, config = store.current(db)
        session.require(db, admin=testing, idle=config.session.idle)
        if (int(revision) != version or int(expiry) <= time.time() or not (testing or config.oidc.enabled)
                or db.execute("SELECT 1 FROM oidc_used WHERE state=?", (digest(state),)).fetchone()):
            raise Denied
        return version, config, testing, int(expiry), nonce, verifier


def finish(call, provider, store, session, state, code):
    version, config, testing, expires, nonce, verifier = check_state(store, session, state)
    name, role, shown = identity(provider, call, config.oidc, store.origin + CALLBACK, code, nonce, verifier)
    with store.transaction() as db:
        call.remaining()
        session.require(db, admin=testing, idle=config.session.idle)
        if expires <= time.time() or store.current(db)[0] != version:
            raise Denied
        # Only successful exchanges leave a receipt, never anonymous starts.
        db.execute("DELETE FROM oidc_used WHERE expires<=unixepoch()")
        if not db.execute("INSERT OR IGNORE INTO oidc_used VALUES(?,?)", (digest(state), expires)).rowcount:
            raise Denied
        if testing:
            db.execute("UPDATE policy SET tested=?", (config.oidc.fingerprint(),))
            audit(db, session.actor, "test oidc", role)
            return role
        return issue(db, config, session, "oidc", name, role, shown=shown)
