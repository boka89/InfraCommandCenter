#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Operations test: alarms without a browser, sign-in lockout, slow Git remote, health check, backup and restore.

    python3 tests/ops_test.py
"""
import http.cookiejar
import http.server
import json
import os
import shutil
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "api"))
PORT, FAKE, SMTP = 18220, 18221, 18222
FAILS, HOOKS, MAILS = [], [], []
METRICS = {"up": True, "down": set()}


def check(name, cond, info=""):
    print(("ok   " if cond else "FAIL ") + name + (f"  ({info})" if info != "" and not cond else ""))
    if not cond:
        FAILS.append(name)


def wait(cond, s=20):
    end = time.time() + s
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.1)
    return False


class Fake(http.server.BaseHTTPRequestHandler):
    """metrics backend (GET) and chat webhook (POST)"""

    def log_message(self, *a):
        pass

    def reply(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if not METRICS["up"]:
            return self.reply(502, {})
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)["query"][0]
        rows = [{"metric": {"probe_id": i}, "value": [0, "0" if i in METRICS["down"] else "1"]} for i in ("website", "wiki")] if q == "probe_success" else []
        self.reply(200, {"status": "success", "data": {"result": rows}})

    def do_POST(self):
        HOOKS.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.reply(200, {})


class Mail(socketserver.StreamRequestHandler):
    def handle(self):
        def say(x):
            self.wfile.write(x.encode() + b"\r\n")
        say("220 test")
        while True:
            ln = self.rfile.readline().decode().strip()
            if not ln or ln.upper().startswith("QUIT"):
                return say("221 bye")
            if ln.upper() == "DATA":
                say("354 go")
                body = []
                while (x := self.rfile.readline().decode().rstrip("\r\n")) != ".":
                    body.append(x)
                MAILS.append("\n".join(body))
            say("250 ok")


class Client:
    def __init__(self, ip=None):
        self.ip, self.op = ip, urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def raw(self, method, path, body=None):
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}/papi{path}", method=method, headers={"Content-Type": "application/json", "X-ICC": "1", **({"X-Real-IP": self.ip} if self.ip else {})},
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with self.op.open(req, timeout=30) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def __call__(self, *a):
        st, b = self.raw(*a)
        return st, json.loads(b or b"{}")

    def login(self, user="admin", pw="ops-test-pw"):
        return self("POST", "/login", {"user": user, "password": pw})[0]


def git(*a, cwd):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@x", *a], cwd=cwd, check=True, capture_output=True)


def main():
    tmp = tempfile.mkdtemp(prefix="icc-ops-")
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    threading.Thread(target=http.server.ThreadingHTTPServer(("127.0.0.1", FAKE), Fake).serve_forever, daemon=True).start()
    threading.Thread(target=socketserver.ThreadingTCPServer(("127.0.0.1", SMTP), Mail).serve_forever, daemon=True).start()
    remote, work, data = (os.path.join(tmp, x) for x in ("remote.git", "work", "data"))
    git("init", "-q", "--bare", "-b", "main", remote, cwd=tmp)
    shutil.copytree(os.path.join(ROOT, "example", "config"), work)
    git("init", "-q", "-b", "main", cwd=work); git("add", "-A", cwd=work); git("commit", "-qm", "seed", cwd=work); git("push", "-q", remote, "main", cwd=work)
    env = dict(os.environ, ICC_DATA_DIR=data, ICC_CONFIG_REPO=remote, ICC_API_PORT=str(PORT), ICC_COOKIE_SECURE="false", ICC_ADMIN_USER="admin", ICC_ADMIN_PASSWORD="ops-test-pw",
               ICC_METRICS_URL=f"http://127.0.0.1:{FAKE}", ICC_ALERT_INTERVAL_S="5", ICC_ALERT_WEBHOOK_URL=f"http://127.0.0.1:{FAKE}/hook", ICC_ALERT_EMAIL_TO="ops@example.com",
               ICC_SMTP_HOST="127.0.0.1", ICC_SMTP_PORT=str(SMTP), ICC_SMTP_TLS="none", ICC_SMTP_FROM="icc@example.com", ICC_PUBLIC_URL="https://icc.example.com")
    api = subprocess.Popen([sys.executable, os.path.join(ROOT, "app", "api", "icc_api.py")], env=env, stdout=open(f"{tmp}/api.log", "w"), stderr=subprocess.STDOUT)
    c = Client("192.0.2.1")
    try:
        def up():
            try:
                return c("GET", "/livez")[0] == 200
            except OSError:
                return False
        check("health check answers", wait(up))
        check("sign in", c.login() == 200)

        # alarms
        METRICS["down"].add("website")
        check("alarm: chat webhook is told", wait(lambda: any("website" in str(h).lower() for h in HOOKS)), HOOKS)
        check("alarm: e-mail is sent", wait(lambda: any("P1" in m and "Subject:" in m and "https://icc.example.com/#/alarms" in m for m in MAILS)), MAILS)
        _, v = c("GET", "/alerts")
        check("alarm: open since, two channels", "svc:website" in v["open"] and v["channels"] == ["webhook", "email"] and v["open"]["svc:website"]["told"] == 3, v)
        n = len(HOOKS)
        METRICS["up"] = False
        wait(lambda: c("GET", "/alerts")[1]["error"])
        time.sleep(6)
        _, v = c("GET", "/alerts")
        check("alarm: no metrics is not an all-clear", "svc:website" in v["open"] and len(HOOKS) == n and v["error"], (v, HOOKS))
        METRICS.update(up=True, down=set())
        check("alarm: end is reported", wait(lambda: any("OK again" in str(h) for h in HOOKS[n:])), HOOKS)
        check("alarm: one message per start and end", len(HOOKS) == n + 1, HOOKS)
        st, r = c("POST", "/alerts/test", {})
        check("test message on every channel", st == 200 and [x["ok"] for x in r["results"]] == [True, True], r)

        import icc_alerts as A
        s = {"open": {}}
        x = {"k": {"name": "k", "site": "", "why": "w", "level": 2}}
        check("a blip of one check is silent", A.step(0, x, s) == ([], []) and A.step(60, {}, s) == ([], []) and not s["open"], s)
        A.step(0, x, s); a = A.step(60, x, s); b = A.step(120, {"k": dict(x["k"], level=3)}, s)
        check("a worse priority is reported again", len(a[0]) == 1 and b[0][0]["level"] == 3 and A.step(180, {"k": dict(x["k"], level=3)}, s) == ([], []), (a, b))
        inv = {"sites": [], "services": [], "nodes": [{"id": i, "name": i, "site": "hq", "k8s": i} for i in ("a", "b")]}
        m = {k: [] for k in A.QUERIES} | {"k8s": [({"node": "a"}, 0.0), ({"node": "b"}, 0.0)]}
        check("a whole cluster down is P1", A.evaluate(inv, m)["other:Kubernetes cluster:hq"]["level"] == 3)

        # Proxmox: three nodes, each one asked for itself, each one reports the whole cluster
        inv = {"sites": [], "services": [], "nodes": [{"id": f"p{i}", "name": f"P{i}", "site": "hq", "pve": f"node/p{i}"} for i in (1, 2, 3)] + [{"id": "vm", "name": "VM", "site": "hq", "pve": "qemu/100"}]}

        def pve(asked, views):   # views: {asked node: {id: value}}
            return {k: [] for k in A.QUERIES} | {"pveAsk": [({"pve_node": f"node/p{i}"}, float(v)) for i, v in asked.items()],
                                                 "pve": [({"id": k, "instance": f"p{i}"}, float(v)) for i, view in views.items() for k, v in view.items()]}
        full = {"cluster/c": 1, "node/p1": 1, "node/p2": 1, "node/p3": 1, "qemu/100": 1}
        off1 = full | {"node/p1": 0}
        up = pve({1: 1, 2: 1, 3: 1}, {1: full, 2: full, 3: full})
        one = pve({1: 0, 2: 1, 3: 1}, {2: off1, 3: off1})
        gone = pve({1: 0, 2: 0, 3: 0}, {})
        check("proxmox: all nodes up", A.evaluate(inv, up) == {}, A.evaluate(inv, up))
        f = A.evaluate(inv, one)
        check("proxmox: a node that does not answer is down, the others are not", list(f) == ["node:p1"] and "not answering" in f["node:p1"]["why"] and f["node:p1"]["level"] == 2, f)
        f = A.evaluate(inv, pve({1: 0, 2: 1, 3: 1}, {2: full, 3: full}))
        check("proxmox: down even when the others still see it", list(f) == ["node:p1"] and "still see it" in f["node:p1"]["why"], f)
        cut = {"cluster/c": 0, "node/p1": 1, "node/p2": 0, "node/p3": 0, "qemu/100": 0}
        f = A.evaluate(inv, pve({1: 1, 2: 1, 3: 1}, {1: cut, 2: off1, 3: off1}))
        check("proxmox: a node without quorum does not take the others down", list(f) == ["node:p1"], f)
        f = A.evaluate(inv, gone)
        check("proxmox: nobody answers = one alarm", list(f) == ["other:Proxmox metrics"] and f["other:Proxmox metrics"]["level"] == 2, f)
        old = pve({}, {})
        check("proxmox: never set up = no alarm, went quiet = alarm", A.evaluate(inv, old) == {} and list(A.evaluate(inv, old, True)) == ["other:Proxmox metrics"])
        s = {"open": {}}
        [A.step(t, A.evaluate(inv, one), s, A.no_data(inv, one)) for t in (0, 60)]
        r = [A.step(t, A.evaluate(inv, gone), s, A.no_data(inv, gone)) for t in (120, 180, 240)]
        check("proxmox: no data is not OK again", not any(e for _, e in r) and set(s["open"]) == {"node:p1", "other:Proxmox metrics"}, (r, s))
        r = [A.step(t, A.evaluate(inv, up), s, A.no_data(inv, up)) for t in (300, 360)]
        check("proxmox: OK again when it is seen again", len(r[1][1]) == 2 and not s["open"], (r, s))

        # lockout: per person and address, not for the whole office behind one proxy address
        bad, office = Client("198.51.100.7"), Client("198.51.100.7")
        check("lockout after 5 wrong passwords", [bad.login("eve", "x") for _ in range(6)] == [401] * 5 + [429])
        check("lockout does not hit a colleague at the same address", office.login() == 200)
        many = [Client(f"203.0.113.{i}").login("mallory", "x") for i in range(52)]
        check("lockout also stops guessing one account from many addresses", many[-1] == 429 and many[40] == 401, many[-5:])

        # a slow remote must not freeze other pages
        hook = os.path.join(remote, "hooks", "pre-receive")
        open(hook, "w").write("#!/bin/sh\nsleep 5\n"); os.chmod(hook, 0o755)
        res = {}
        t = threading.Thread(target=lambda: res.update(st=c("POST", "/todo", {"title": "slow push", "section": "HQ"})[0]))
        t.start(); time.sleep(1.5)
        r2 = Client("192.0.2.2"); t0 = time.time(); r2.login(); lt = time.time() - t0
        ts = []
        while t.is_alive() and len(ts) < 20:
            t0 = time.time(); r2("GET", "/inventory.json"); r2("GET", "/changelog"); ts.append(time.time() - t0)
        check("reads stay fast while a push takes 5 s", ts and max(ts) < 1 and lt < 1.5, (lt, ts))
        t.join()
        check("the slow write succeeds", res["st"] == 200)
        open(hook, "w").write("#!/bin/sh\nexit 1\n")
        st, r = c("POST", "/todo", {"title": "refused push", "section": "HQ"})
        check("a refused push is an error and leaves nothing behind", st == 500 and not any(x["title"] == "refused push" for x in c("GET", "/todo")[1]["tasks"]), (st, r))
        os.remove(hook)
        ts = [threading.Thread(target=lambda i=i: c("POST", "/todo", {"title": f"parallel {i}", "section": "HQ"})) for i in range(6)]
        [x.start() for x in ts]; [x.join() for x in ts]
        got = [x["title"] for x in c("GET", "/todo")[1]["tasks"]]
        check("parallel writes: none is lost", all(f"parallel {i}" in got for i in range(6)), got)

        # backup
        open(os.path.join(data, "radius-nas-secrets.json"), "w").write('{"sw01": "nas-secret-1"}')
        st, r = c("POST", "/backup", {"passphrase": "short"})
        check("backup: short passphrase refused", st == 400, r)
        st, blob = c.raw("POST", "/backup", {"passphrase": "correct horse battery"})
        check("backup: encrypted file", st == 200 and blob.startswith(b"ICCBACKUP1") and b"nas-secret-1" not in blob, (st, blob[:80]))
        new = os.path.join(tmp, "restored")
        def restore(pw, *a):
            return subprocess.run([sys.executable, os.path.join(ROOT, "app", "api", "icc_api.py"), "restore", *a], input=blob, capture_output=True, env=dict(env, ICC_DATA_DIR=new, ICC_BACKUP_PASSPHRASE=pw))
        check("backup: wrong passphrase refused", restore("wrong horse battery").returncode != 0 and not os.path.exists(os.path.join(new, "radius-nas-secrets.json")))
        r = restore("correct horse battery")
        same = all(open(os.path.join(new, f), "rb").read() == open(os.path.join(data, f), "rb").read() for f in ("radius-nas-secrets.json", ".session_secret", "people.json"))
        check("backup: restore brings the secrets back", r.returncode == 0 and same and not os.path.exists(os.path.join(new, "repo")), r.stderr)
        check("backup: does not overwrite a used volume by accident", restore("correct horse battery").returncode != 0 and restore("correct horse battery", "--force").returncode == 0)
    finally:
        api.send_signal(signal.SIGTERM)
        if FAILS:
            print(open(f"{tmp}/api.log").read()[-2500:])
        shutil.rmtree(tmp, ignore_errors=True)
    print("all checks passed" if not FAILS else f"{len(FAILS)} failure(s)")
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
