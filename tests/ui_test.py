#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""UI test in a real browser: the real API behind the real nginx config, OpenLDAP and simulated metrics.
The checks themselves are in ui_test.js (Playwright).

    sudo apt-get install nginx-light slapd ldap-utils && npm install playwright@1 && npx playwright install chromium
    python3 tests/ui_test.py
"""
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

import ldap_server as L

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB, API, SD, LDAP, FAKE = 18230, 18231, 18232, 18233, 18234
METRICS = {"up": True, "pve": "ok"}   # pve: ok | one (PVE01-HQ is gone) | none (no node answers)


class Metrics(http.server.BaseHTTPRequestHandler):
    """every probe is up; POST /up or /down switches the whole backend"""
    ids, pve = [], []

    def log_message(self, *a):
        pass

    def reply(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        if self.path.startswith("/pve-"):
            METRICS["pve"] = self.path[5:]
        else:
            METRICS["up"] = self.path == "/up"
        self.reply(200, {})

    def do_GET(self):
        if not METRICS["up"]:
            return self.reply(502, {})
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("query", [""])[0]
        if self.path.startswith("/api/v1/query_range"):   # Proxmox charts: the last sample is 3 hours old
            now = int(time.time())
            return self.reply(200, {"status": "success", "data": {"result": [{"metric": {}, "values": [[now - 10800 - 137 * i, "0.25"] for i in range(20, -1, -1)]}] if "pve_cpu" in q else []}})
        mode, gone = METRICS["pve"], "node/PVE01-HQ"
        nodes = [i for i in self.pve if i.startswith("node/")]
        # two nodes report the same cluster; the guest qemu/131 of the dead node keeps its last state for a while, as in Proxmox
        pve = [] if mode == "none" else [{"metric": {"id": i, "instance": s}, "value": [time.time(), "0" if i == "qemu/100" or (mode == "one" and i == gone) else "1"]} for s in ("a", "b") for i in self.pve]
        ask = [{"metric": {"pve_node": i}, "value": [time.time(), "0" if mode == "none" or (mode == "one" and i == gone) else "1"]} for i in nodes]
        guest = [] if mode == "none" else [{"metric": {"id": "qemu/131", "node": "PVE01-HQ", "name": "k8s01"}, "value": [time.time(), "1"]}]
        rows = {'up{pve_node!=""}': ask, "pve_guest_info": guest, "probe_success": [{"metric": {"probe_id": i}, "value": [time.time(), "1"]} for i in self.ids], "pve_up": pve, "up": [{"metric": {"job": "t"}, "value": [time.time(), "1"]}]}.get(q, [])
        self.reply(200, {"status": "success", "data": {"resultType": "vector", "result": rows}})


def main():
    if not (L.available() and (shutil.which("nginx") or os.path.exists("/usr/sbin/nginx"))):
        print("slapd or nginx is not installed: skipped")
        sys.exit(1 if os.environ.get("ICC_UI_TEST_REQUIRE") else 0)
    d = tempfile.mkdtemp(prefix="icc-ui-")
    inv = open(os.path.join(ROOT, "example", "config", "inventory.yaml")).read()
    Metrics.ids, Metrics.pve = re.findall(r"- \{id: ([\w-]+)", inv), re.findall(r"pve: ((?:node|qemu|lxc)/[\w-]+)", inv)
    threading.Thread(target=http.server.ThreadingHTTPServer(("127.0.0.1", FAKE), Metrics).serve_forever, daemon=True).start()
    slapd, url, ca = L.start(d, LDAP)
    env = dict(os.environ, ICC_DATA_DIR=f"{d}/data", ICC_SEED_DIR=os.path.join(ROOT, "example", "config"), ICC_PORT=str(WEB), ICC_API_PORT=str(API), ICC_SD_PORT=str(SD), ICC_COOKIE_SECURE="false",
               ICC_ADMIN_USER="admin", ICC_ADMIN_NAME="Alex Admin", ICC_ADMIN_PASSWORD="ui-test-pw", ICC_AUTH_PROVIDERS="local,ldap", ICC_LDAP_MODE="search", ICC_LDAP_URLS=url, ICC_LDAP_BASE_DN=L.BASE,
               ICC_LDAP_BIND_DN=L.SVC[0], ICC_LDAP_BIND_PASSWORD=L.SVC[1], ICC_LDAP_CA_FILE=ca, ICC_METRICS_URL=f"http://127.0.0.1:{FAKE}", ICC_HERMES_URL=f"http://127.0.0.1:{FAKE}", ICC_HERMES_API_KEY="k",
               ICC_TRUSTED_PROXIES="127.0.0.0/8")
    os.makedirs("/tmp/nginx", exist_ok=True)
    subprocess.run([sys.executable, os.path.join(ROOT, "docker", "render_nginx.py")], env=env, check=True)
    conf = open("/tmp/nginx/nginx.conf").read().replace("/app/web", os.path.join(ROOT, "app", "web"))
    open(f"{d}/nginx.conf", "w").write(("user root;\n" if os.geteuid() == 0 else "") + conf)
    procs = [slapd, subprocess.Popen([sys.executable, os.path.join(ROOT, "app", "api", "icc_api.py")], env=env, stdout=open(f"{d}/api.log", "w"), stderr=subprocess.STDOUT),
             subprocess.Popen([shutil.which("nginx") or "/usr/sbin/nginx", "-e", "/dev/null", "-c", f"{d}/nginx.conf", "-g", "daemon off;"], stdout=open(f"{d}/nginx.log", "w"), stderr=subprocess.STDOUT)]
    code = 1
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{WEB}/healthz", timeout=2)
                break
            except OSError:
                time.sleep(0.1)
        code = subprocess.run(["node", os.path.join(ROOT, "tests", "ui_test.js"), f"http://127.0.0.1:{WEB}", f"http://127.0.0.1:{FAKE}"], timeout=300).returncode
        if code:
            print(open(f"{d}/api.log").read()[-1500:], open(f"{d}/nginx.log").read()[-800:])
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            p.wait(10)
        shutil.rmtree(d, ignore_errors=True)
    sys.exit(code)


if __name__ == "__main__":
    main()
