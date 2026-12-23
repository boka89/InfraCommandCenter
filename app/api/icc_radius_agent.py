# SPDX-License-Identifier: Apache-2.0
"""ICC RADIUS agent: the sidecar next to each FreeRADIUS pod (same image as ICC, `python3 /app/api/icc_radius_agent.py`).

- pulls the policy bundle from ICC's internal listener every ICC_RADIUS_POLL_S (ETag), keeps the last good copy in
  ICC_RADIUS_STATE_DIR, so logins keep working while ICC or Git is down
- writes the files FreeRADIUS reads (ICC_RADIUS_RUN_DIR): clients.conf (NAS secrets typed in ICC come in the
  token-protected bundle; otherwise the key named in radius.yaml is read from ICC_RADIUS_NAS_SECRETS_DIR), ca.pem, and the server certificate it gets from ICC (key generated here, renewed at 2/3 of
  its lifetime)
- answers FreeRADIUS' post-auth call (EAP-TLS and MAB, iPSK included) on ICC_RADIUS_LISTEN (rlm_rest, JSON) with the decision from icc_radius_policy
- sends login events and its health to ICC; serves Prometheus metrics on ICC_RADIUS_METRICS_LISTEN
Standard library + the openssl CLI.
"""
import calendar
import hashlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import icc_radius_policy as pol  # noqa: E402

E = os.environ.get
VERSION = "1"
BASE = (E("ICC_RADIUS_ICC_URL", "") or "http://127.0.0.1:8081/sd/radius").rstrip("/")
NAME = re.sub(r"[^A-Za-z0-9._-]", "", E("ICC_RADIUS_AGENT_NAME", "") or socket.gethostname())[:63] or "agent"
STATE = E("ICC_RADIUS_STATE_DIR", "/state")
RUN = E("ICC_RADIUS_RUN_DIR", "/icc")
NAS_DIR = E("ICC_RADIUS_NAS_SECRETS_DIR", "/secrets/nas")
LISTEN = E("ICC_RADIUS_LISTEN", "127.0.0.1:8099")
METRICS = E("ICC_RADIUS_METRICS_LISTEN", "0.0.0.0:9812")
POLL_S = max(5, int(E("ICC_RADIUS_POLL_S", "15") or 15))
REPORT_S = max(5, int(E("ICC_RADIUS_REPORT_S", "15") or 15))

S = {"bundle": None, "etag": "", "bundleAt": 0.0, "bundleError": "", "serverCertNotAfter": "", "serverCertError": "",
     "accepts": 0, "rejects": 0, "failed": 0, "missingSecrets": [], "nasClients": 0}
_events = []
_lock = threading.Lock()


def log(*a):
    print(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "agent", *a, flush=True)


def tok():
    t = (E("ICC_RADIUS_AGENT_TOKEN", "") or "").strip()
    f = E("ICC_RADIUS_AGENT_TOKEN_FILE", "")
    if not t and f:
        try:
            t = open(f).read().strip()
        except OSError:
            pass
    return t


def http(method, path, body=None, headers=None, timeout=15):
    h = {"Authorization": "Bearer " + tok(), "Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(BASE + path, method=method, headers=h, data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as ex:
        return ex.code, ex.headers, ex.read()


def write_if_changed(path, data, mode=0o644):
    data = data.encode() if isinstance(data, str) else data
    try:
        if open(path, "rb").read() == data:
            return False
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.chmod(tmp, mode)
    os.replace(tmp, path)
    return True


def openssl(*args, data=None):
    r = subprocess.run(["openssl", *args], input=data, capture_output=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or b"").decode(errors="replace").strip()[-300:] or "openssl failed")
    return r.stdout


def iso_epoch(s):
    try:
        return calendar.timegm(time.strptime(s, "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError):
        return 0


# ------------------------------------------------------------------ files for FreeRADIUS
def _q(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_clients(bundle):
    out, missing = ["# Written by the ICC RADIUS agent from the policy bundle. Do not edit."], []
    for n in bundle.get("nas") or []:
        key = str(n.get("secret") or "")
        secret = str(n.get("sharedSecret") or "")  # typed in ICC (Policy > Network devices), else the mounted Secret's key
        if not secret:
            try:
                secret = open(os.path.join(NAS_DIR, key)).read().strip() if re.fullmatch(r"[A-Za-z0-9._-]{1,63}", key) else ""
            except OSError:
                secret = ""
        if not secret:
            missing.append(str(n.get("device") or key))  # ICC names the device in the RADIUS servers list
            continue
        dev = re.sub(r"[^A-Za-z0-9._-]", "", str(n.get("device") or ""))
        ip = str(n.get("ip") or "")
        if not dev or not re.fullmatch(r"[0-9A-Fa-f:.]+(/\d{1,3})?", ip):
            continue
        out += [f"client {dev} {{", f"\tipaddr = {ip}", f"\tsecret = {_q(secret)}", f"\tshortname = {dev}",
                "\trequire_message_authenticator = yes", "\tlimit_proxy_state = yes", "}"]
    # FreeRADIUS needs at least one client to start; this one can never match a real packet.
    out += ["client icc-placeholder {", "\tipaddr = 127.0.0.255", "\tsecret = " + _q(hashlib.sha256(("placeholder" + NAME).encode()).hexdigest()),
            "\tshortname = icc-placeholder", "}"]
    return "\n".join(out) + "\n", missing


def apply(bundle):
    clients, missing = render_clients(bundle)
    if write_if_changed(os.path.join(RUN, "clients.conf"), clients, 0o640):
        log("clients.conf updated:", len(bundle.get("nas") or []) - len(missing), "NAS clients", f"(missing secrets: {', '.join(missing)})" if missing else "")
    ca = (bundle.get("ca") or {})
    pem = "".join(x.strip() + "\n" for x in (ca.get("root"), ca.get("intermediate")) if x)
    if pem and write_if_changed(os.path.join(RUN, "ca.pem"), pem):
        log("ca.pem updated")
    S["missingSecrets"], S["nasClients"] = missing, len(bundle.get("nas") or []) - len(missing)


def server_cert(bundle):
    """key stays in this pod (state dir); ICC signs the CSR through its provisioner (EKU serverAuth)"""
    name = bundle.get("serverName") or "radius"
    key, crt = os.path.join(STATE, "server.key"), os.path.join(STATE, "server.pem")
    need = True
    if os.path.exists(key) and os.path.exists(crt):
        try:
            txt = openssl("x509", "-noout", "-subject", "-startdate", "-enddate", "-nameopt", "RFC2253", "-in", crt).decode()
            f = dict(line.split("=", 1) for line in txt.splitlines() if "=" in line)
            nb = calendar.timegm(time.strptime(re.sub(r"\s+", " ", f["notBefore"].strip()), "%b %d %H:%M:%S %Y GMT"))
            na = calendar.timegm(time.strptime(re.sub(r"\s+", " ", f["notAfter"].strip()), "%b %d %H:%M:%S %Y GMT"))
            S["serverCertNotAfter"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(na))
            chain_ok = True
            ca = os.path.join(RUN, "ca.pem")  # a cert from a previous CA would be rejected by the clients after a PKI regen
            if os.path.exists(ca):
                chain_ok = subprocess.run(["openssl", "verify", "-CAfile", ca, crt], capture_output=True).returncode == 0
            need = (time.time() > nb + (na - nb) * 2 / 3 or f.get("subject", "").strip() != f"CN={name}" or not chain_ok)
        except Exception as ex:  # noqa: BLE001
            log("server certificate unreadable, renewing:", ex)
    if NAME in bundle.get("serverRenew") or []:
        log("ICC requested a server certificate renewal, re-keying")
        need = True
    if need:
        try:
            with tempfile.TemporaryDirectory() as d:
                k, r = os.path.join(d, "k.pem"), os.path.join(d, "r.csr")
                openssl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", k, "-out", r, "-subj", "/CN=" + name)
                code, _, body = http("POST", "/server-cert", {"agent": NAME, "csr": open(r).read()}, timeout=60)
                if code != 200:
                    raise RuntimeError(f"ICC answered {code}: {body[:200].decode(errors='replace')}")
                j = json.loads(body)
                os.makedirs(STATE, exist_ok=True)
                write_if_changed(key, open(k, "rb").read(), 0o600)
                write_if_changed(crt, j["pem"].strip() + "\n" + "".join(x.strip() + "\n" for x in j.get("chain") or []))
                S["serverCertNotAfter"], S["serverCertError"] = j.get("notAfter", ""), ""
                log("new server certificate for", name, "until", j.get("notAfter"))
        except Exception as ex:  # noqa: BLE001
            S["serverCertError"] = str(ex)[:300]
            log("server certificate:", ex)
    if os.path.exists(key) and os.path.exists(crt):
        write_if_changed(os.path.join(RUN, "server.key"), open(key, "rb").read(), 0o640)
        write_if_changed(os.path.join(RUN, "server.pem"), open(crt, "rb").read())


def load_state():
    try:
        b = json.load(open(os.path.join(STATE, "bundle.json")))
        S.update(bundle=b, etag=b.get("etag", ""), bundleAt=os.path.getmtime(os.path.join(STATE, "bundle.json")))
        log("using the cached bundle from", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(S["bundleAt"])))
        apply(b)
    except (OSError, ValueError):
        pass


def poll_once():
    code, hdr, body = http("GET", "/bundle", headers={"If-None-Match": S["etag"]} if S["etag"] else {})
    if code == 304:
        S["bundleAt"], S["bundleError"] = time.time(), ""
        return False
    if code != 200:
        raise RuntimeError(f"ICC answered {code}: {body[:200].decode(errors='replace')}")
    b = json.loads(body)
    if b.get("version") != 1 or not isinstance(b.get("certs"), dict):
        raise RuntimeError("unexpected bundle format")
    os.makedirs(STATE, exist_ok=True)
    write_if_changed(os.path.join(STATE, "bundle.json"), json.dumps(b), 0o600)
    with _lock:
        S.update(bundle=b, etag=b.get("etag", ""), bundleAt=time.time(), bundleError="")
    apply(b)
    log("bundle", b.get("etag"), f"{len(b.get('policySets') or [])} policy sets, {len(b.get('certs') or {})} certificates, {len(b.get('nas') or [])} NAS")
    return True


def poller():
    last_cert = 0.0
    while True:
        try:
            poll_once()
        except Exception as ex:  # noqa: BLE001
            S["bundleError"] = str(ex)[:300]
            log("bundle:", ex)
        if S["bundle"] and (time.time() - last_cert > (60 if S["serverCertError"] else 600) or not os.path.exists(os.path.join(RUN, "server.pem"))):
            server_cert(S["bundle"])
            last_cert = time.time()
        time.sleep(POLL_S)


def status():
    b = S["bundle"] or {}
    return {"bundle": S["etag"], "bundleAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(S["bundleAt"])) if S["bundleAt"] else "",
            "bundleError": S["bundleError"] or S["serverCertError"], "crlNextUpdate": (b.get("crl") or {}).get("nextUpdate", ""),
            "serverCertNotAfter": S["serverCertNotAfter"], "nasClients": S["nasClients"], "missingSecrets": S["missingSecrets"],
            "accepts": S["accepts"], "rejects": S["rejects"], "version": VERSION}


def reporter():
    while True:
        time.sleep(REPORT_S)
        with _lock:
            batch = _events[:500]
        try:
            code, _, body = http("POST", "/events", {"agent": NAME, "status": status(), "events": batch})
            if code == 200:
                with _lock:
                    del _events[:len(batch)]
            else:
                log("events: ICC answered", code)
        except Exception as ex:  # noqa: BLE001
            log("events:", ex)
        with _lock:
            if len(_events) > 5000:
                del _events[:len(_events) - 5000]


# ------------------------------------------------------------------ FreeRADIUS post-auth (rlm_rest, JSON)
def attr(req, name):
    v = req.get(name)
    if isinstance(v, dict):
        v = (v.get("value") or [""])[0]
    elif isinstance(v, list):
        v = v[0] if v else ""
    return str(v or "")


def request_method(req):
    """EAP (only EAP-TLS is configured) when the request carries EAP or a client certificate, otherwise MAB"""
    if attr(req, "TLS-Client-Cert-Serial") or attr(req, "EAP-Message") or attr(req, "EAP-Type"):
        return "eap-tls"
    return "mab"


def _event(d, req, extra=None):
    ev = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "decision": d["decision"], "reason": d["reason"],
          "device": d.get("device", ""), "policy": d.get("policy", ""), "serial": d.get("serial", ""), "nas": attr(req, "ICC-NAS"),
          "ssid": pol.ssid_of(attr(req, "Called-Station-Id")), "mac": d.get("mac") or pol.norm_mac(attr(req, "Calling-Station-Id")) or attr(req, "Calling-Station-Id"),
          "cn": attr(req, "TLS-Client-Cert-Common-Name"), "vlan": (d.get("reply") or {}).get("Tunnel-Private-Group-Id", ""),
          "method": d.get("method", ""), "policySet": d.get("policySet", ""), "rule": d.get("rule", ""), "profile": d.get("profile", "")}
    ev.update(extra or {})
    with _lock:
        _events.append(ev)
        S["accepts" if d["decision"] == "accept" else "rejects"] += 1


# lines FreeRADIUS only writes to its log: the request never reaches the policy, so nobody would see it in ICC
_NOTICES = [
    (re.compile(r"from unknown client (\S+) port"), "unknown",
     "RADIUS request from {ip}, which is not a NAS client: add it under Policy \u203a Network devices with its shared secret."),
    (re.compile(r"packet from (\S+) with invalid (?:Message|Request)[- ]Authenticator"), "secret",
     "Wrong shared secret: {nas} signs its requests with another secret than the one stored in ICC."),
]
_noticed = {}


def notice(line, now=None):
    """turn a FreeRADIUS log line about a refused NAS into an event, at most one per NAS and problem in 5 minutes"""
    now = now or time.time()
    for rx, kind, text in _NOTICES:
        m = rx.search(line)
        if not m:
            continue
        ip = m.group(1)
        if now - _noticed.get((kind, ip), 0) < 300:
            return None
        if len(_noticed) > 1000:
            _noticed.clear()
        _noticed[(kind, ip)] = now
        cm = re.search(r"\(from client ([^)\s]+)\)", line)
        nas = cm.group(1) if cm else ""
        ev = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), "decision": "reject", "method": "nas", "nas": nas or ip,
              "reason": text.format(ip=ip, nas=nas or ip)}
        with _lock:
            _events.append(ev)
        return ev
    return None


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send(self, code, obj, ctype="application/json"):
        b = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(min(n, 1 << 20)) or b"{}")
        except ValueError:
            return {}

    def do_GET(self):
        if self.path == "/healthz":
            ok = S["bundle"] is not None
            return self.send(200 if ok else 503, {"ok": ok, **status()})
        if self.path == "/metrics":
            b = S["bundle"] or {}
            now = time.time()
            nu = iso_epoch((b.get("crl") or {}).get("nextUpdate", ""))
            sc = iso_epoch(S["serverCertNotAfter"])
            m = [f'icc_radius_up{{agent="{NAME}"}} 1',
                 f'icc_radius_bundle_age_seconds{{agent="{NAME}"}} {int(now - S["bundleAt"]) if S["bundleAt"] else -1}',
                 f'icc_radius_crl_seconds_to_next_update{{agent="{NAME}"}} {int(nu - now) if nu else -1}',
                 f'icc_radius_server_cert_seconds_left{{agent="{NAME}"}} {int(sc - now) if sc else -1}',
                 f'icc_radius_nas_clients{{agent="{NAME}"}} {S["nasClients"]}',
                 f'icc_radius_logins_total{{agent="{NAME}",decision="accept"}} {S["accepts"]}',
                 f'icc_radius_logins_total{{agent="{NAME}",decision="reject"}} {S["rejects"]}']
            return self.send(200, ("\n".join(m) + "\n").encode(), "text/plain; version=0.0.4")
        self.send(404, {"error": "not found"})

    def do_POST(self):
        if self.server.server_address[1] != self.server.icc_decisions:
            return self.send(404, {"error": "not found"})
        req = self.body()
        if self.path == "/authz":
            b = S["bundle"]
            q = {"method": request_method(req), "serial": attr(req, "TLS-Client-Cert-Serial"), "nas": attr(req, "ICC-NAS"),
                 "ssid": pol.ssid_of(attr(req, "Called-Station-Id")), "user": attr(req, "User-Name"), "mac": attr(req, "Calling-Station-Id")}
            if b is None:
                d = {"decision": "reject", "reason": "The agent has no policy bundle yet.", "serial": q["serial"], "method": q["method"]}
            else:
                d = pol.decide(b, q)
            _event(d, req)
            out = {"request:ICC-Decision": d["decision"], "request:ICC-Reason": d["reason"][:200]}
            if d["decision"] == "accept":
                for k, v in (d.get("reply") or {}).items():
                    # several values of one attribute (Cisco-AVPair psk-mode + psk) are added, not overwritten
                    out["reply:" + k] = {"op": "+=", "value": v} if isinstance(v, list) else v
            return self.send(200, out)
        if self.path == "/log":  # from run.sh: log lines about NAS requests that were dropped before any policy
            notice(str(req.get("line") or "")[:500])
            return self.send(204, b"")
        if self.path == "/failed":
            m = request_method(req)
            why = attr(req, "Module-Failure-Message") or ("EAP-TLS failed before a policy decision (certificate not trusted, or TLS error)." if m == "eap-tls"
                                                          else "MAB failed before a policy decision (the password must be the MAC address).")
            d = {"decision": "reject", "reason": why[:200], "method": m,
                 "serial": pol.norm_serial(attr(req, "TLS-Client-Cert-Serial")) if attr(req, "TLS-Client-Cert-Serial") else ""}
            with _lock:
                S["failed"] += 1
            _event(d, req)
            return self.send(204, b"")
        self.send(404, {"error": "not found"})


def serve(addr, decisions):
    """decisions=True: the FreeRADIUS endpoint (localhost only); False: metrics + health, GET only"""
    host, _, port = addr.rpartition(":")
    srv = ThreadingHTTPServer((host or "127.0.0.1", int(port)), H)
    srv.icc_decisions = int(port) if decisions else -1
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main():
    # PID 1 in the container: without a handler SIGTERM is ignored and the pod only stops after the 30 s grace period
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    if not tok():
        log("ICC_RADIUS_AGENT_TOKEN(_FILE) is not set; ICC will refuse the bundle")
    os.makedirs(RUN, exist_ok=True)
    load_state()
    serve(LISTEN, True)
    if METRICS and METRICS != LISTEN:
        serve(METRICS, False)
    threading.Thread(target=reporter, daemon=True).start()
    log("listening on", LISTEN, "metrics on", METRICS, "ICC", BASE, "as", NAME)
    poller()


if __name__ == "__main__":
    main()
