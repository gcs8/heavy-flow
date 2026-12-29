"""Run on a disposable Linux Docker host with ports 80 and 443 free: python3 dev/compose_smoke.py HOST_LAN_IPV4."""
import http.client
import inspect
from ipaddress import ip_address
import re
import json
import os
import platform
from pathlib import Path
import secrets
import socket
import ssl
from struct import pack
import subprocess
import sys
import tempfile
import time


def send(address, port, age=0):
    # RFC 7011: template 256, then a single TCP flow from LAN to HTTPS.
    fields = [(8, 4), (12, 4), (7, 2), (11, 2), (4, 1), (10, 4), (14, 4), (1, 8), (2, 8)]
    template = pack("!HHHH", 2, 8 + 4 * len(fields), 256, len(fields))
    template += b"".join(pack("!HH", *field) for field in fields)
    record = pack("!4s4sHHBIIQQ", ip_address("192.0.2.10").packed, ip_address("198.51.100.9").packed,
                  51000, 443, 6, 1, 2, 12345, 17)
    payload = template + pack("!HH", 256, 4 + len(record)) + record
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as sock:
        sock.connect((address, port))
        for sequence in range(3):
            sock.send(pack("!HHIII", 10, 16 + len(payload), int(time.time()) - age, sequence, 42) + payload)
            time.sleep(0.2)
        return sock.getsockname()[0]


def exercise():
    import json, os, secrets, sys, time
    from urllib.request import HTTPCookieProcessor, Request, build_opener
    http = build_opener(HTTPCookieProcessor())
    origin = os.environ['HEAVY_FLOW_WEB__ORIGIN']

    def api(path, data=None, method=None):
        headers = {'Origin': origin, 'Host': origin.split('//')[1], 'Content-Type': 'application/json'}
        if data is not None:
            headers['X-CSRF-Token'] = api('session')['csrf']
        body = None if data is None else json.dumps(data).encode()
        with http.open(Request('http://localhost:8080/api/' + path, body, headers, method=method), timeout=15) as r:
            return json.load(r)

    address, code = json.load(sys.stdin)
    api('session/setup', {'login': 'smoke', 'password': secrets.token_urlsafe(32), 'code': code})
    assert not api('admin/settings')['settings']['devices']['value']
    for _ in range(30):
        if any(row['address'] == address for row in api('admin/state')['unknown'] or []):
            break
        time.sleep(1)
    else:
        raise RuntimeError('sender not discovered')
    device = dict(id='one', name='smoke', enabled=True, role='switch', address=address, rate_mode='fallback', rate=1)
    api('admin/settings', {'version': 1, 'changes': {'devices': [device]}}, 'PUT')
    for _ in range(60):
        state = api('admin/state')
        if state['applied_version'] == 2 and any(row['last_flow'] for row in state['devices'] or []):
            print('Discovered and stored IPFIX from', address)
            break
        time.sleep(1)
    else:
        raise RuntimeError('no matching IPFIX flows')


def check(address, compose, env):
    # The HTTP client runs on web's loopback. Only this test container sees
    # the single-use setup code, over stdin rather than in the command line.
    log = subprocess.check_output([*compose, "logs", "web"], env=env, text=True)
    code = re.findall(r"setup code .+?: (\S+)", log)[-1]
    inside = inspect.getsource(exercise) + "\nexercise()"
    with subprocess.Popen([*compose, "exec", "-T", "web", "python", "-c", inside], env=env,
                          stdin=subprocess.PIPE, text=True) as process:
        json.dump([address, code], process.stdin)
        process.stdin.close()
        for _ in range(45):
            if process.poll() is not None:
                break
            if send(address, 44739) != address:
                raise RuntimeError("the test needs the host's LAN address")
            time.sleep(2)
        if process.wait(timeout=15):
            raise RuntimeError("check the outlet and worker logs")


def https(address, compose, env):
    """Switch the running site to HTTPS. Only Caddy may be reachable, and only it says who is calling."""
    env.update(COMPOSE_PROFILES="https", HF_SITE_NAME="flow.lan", HF_WEB_BIND=address + ":")
    subprocess.run([*compose, "up", "-d", "--wait", "--wait-timeout", "300"], env=env, check=True)
    root = subprocess.check_output([*compose, "exec", "-T", "caddy", "cat", "/https/caddy/pki/authorities/local/root.crt"], env=env, text=True)
    context = ssl.create_default_context(cadata=root)

    def ask(path, body=None, **headers):
        with socket.create_connection((address, 443), 10) as raw, context.wrap_socket(raw, server_hostname="flow.lan") as sock:
            connection = http.client.HTTPConnection("flow.lan")
            connection.sock = sock
            connection.request("POST" if body else "GET", "/api/session" + path, body, {
                "Origin": "https://flow.lan", "Content-Type": "application/json", "X-Forwarded-For": "192.0.2.66",
                "X-Forwarded-Proto": "http", "X-Authentik-Username": "smoke", **headers})
            reply = connection.getresponse()
            return reply.status, reply.getheader("Set-Cookie", ""), reply.read()

    status, cookie, body = ask("")
    session = json.loads(body)
    if status != 200 or not session["encrypted"] or session["kind"] != "guest" or "Secure" not in cookie:
        raise RuntimeError("unexpected session over HTTPS")
    wrong = json.dumps({"login": "nobody", "password": secrets.token_urlsafe(16)})
    if ask("/login", wrong, **{"Cookie": cookie.split(";")[0], "X-CSRF-Token": session["csrf"]})[0] != 401:
        raise RuntimeError("a wrong password must be refused")
    log = subprocess.check_output([*compose, "logs", "web"], env=env, text=True)
    if f"address={address} account='nobody'" not in log:
        raise RuntimeError("the app does not see the address of the visitor")
    if socket.socket().connect_ex((address, 48080)) == 0:
        raise RuntimeError("the port without HTTPS is still open")
    print("HTTPS works and is the only way in")


def main(address):
    ip = ip_address(address)
    if ip.version != 4 or ip.is_loopback or ip.is_unspecified:
        raise ValueError("use a non-loopback IPv4 address on this host")
    os.chdir(Path(__file__).resolve().parents[1])
    project = "hf-smoke-" + secrets.token_hex(8)
    docker = ["docker"]
    compose = [*docker, "compose", "--env-file", "/dev/null", "-p", project, "-f", "compose.yaml", "-f", "compose.build.yaml"]
    with tempfile.TemporaryDirectory() as work:
        env = {"PATH": os.environ["PATH"], "HOME": work, "HF_UDP_BIND": address + ":",
               "HF_WEB_BIND": "127.0.0.1:", "HF_WEB_ORIGIN": "http://localhost:48080",
               "HF_WEB_PORT": "48080", "HF_IPFIX_PORT": "44739", "HF_NETFLOW_PORT": "42055", "HF_SFLOW_PORT": "46343"}
        try:
            subprocess.run([*compose, "up", "-d", "--build", "--wait", "--wait-timeout", "300"], env=env, check=True)
            arch = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
            for target in ("heavy-flow", "worker"):
                archive = str(Path(work) / "image.tar")
                subprocess.run([*docker, "save", "-o", archive, f"{project}/{target}:local"], env=env, check=True)
                subprocess.run([sys.executable, "scripts/check_image.py", archive, arch], check=True)
            check(address, compose, env)
            https(address, compose, env)
        except Exception:
            subprocess.run([*compose, "ps", "-a"], env=env)
            subprocess.run([*compose, "logs", "--tail", "20", "inlet", "outlet"], env=env)
            raise
        finally:
            subprocess.run([*compose, "down", "-v"], env=env, check=True)
            subprocess.run([*docker, "image", "rm", f"{project}/heavy-flow:local", f"{project}/worker:local"], env=env, check=False)


if __name__ == "__main__":
    main(sys.argv[1])
