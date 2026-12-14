#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""PKI test: ICC against a fake step-ca (plain HTTP, signs with the openssl CLI).

Covers the provisioner tokens ICC sends (ES256 signature, issuer, audience, subject, SANs), issuing from a CSR and
with a generated key (PKCS#12), the certificate records committed to the config repo, revocation (confirm step,
token subject = decimal serial, CRL picked up and served publicly), and the error paths.

    python3 tests/pki_test.py
"""
import base64, http.cookiejar, http.server, json, os, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT, CA_PORT = 18193, 18194
B = f"http://127.0.0.1:{PORT}"
FAILS = []
TOKENS = []


def check(name, cond, info=None):
    print(("ok   " if cond else "FAIL ") + name + (f"  ({info})" if info and not cond else ""))
    if not cond:
        FAILS.append(name)


def ossl(*a, data=None, cwd=None):
    r = subprocess.run(["openssl", *a], input=data, capture_output=True, cwd=cwd)
    if r.returncode:
        raise RuntimeError(r.stderr.decode())
    return r.stdout


def unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def raw_to_der(sig):
    def i(b):
        b = b.lstrip(b"\x00") or b"\x00"
        b = b"\x00" + b if b[0] & 0x80 else b
        return b"\x02" + bytes([len(b)]) + b
    body = i(sig[:32]) + i(sig[32:])
    return b"\x30" + bytes([len(body)]) + body


class FakeCA(http.server.BaseHTTPRequestHandler):
    d = None  # working directory with the CA files
    issued = {}

    def log_message(self, *a):
        pass

    def reply(self, code, obj=None, raw=None, ctype="application/json"):
        b = raw if raw is not None else json.dumps(obj or {}).encode()
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def verify(self, tok, path):
        h, c, s = tok.split(".")
        hdr, claims = json.loads(unb64(h)), json.loads(unb64(c))
        open(f"{self.d}/sig.der", "wb").write(raw_to_der(unb64(s)))
        open(f"{self.d}/msg", "wb").write(f"{h}.{c}".encode())
        ok = subprocess.run(["openssl", "dgst", "-sha256", "-verify", f"{self.d}/prov.pub", "-signature", f"{self.d}/sig.der", f"{self.d}/msg"], capture_output=True).returncode == 0
        TOKENS.append({"hdr": hdr, "claims": claims, "sig_ok": ok, "path": path})
        return ok and hdr.get("kid") == "test-kid" and claims.get("iss") == "icc" and claims.get("aud") == f"http://127.0.0.1:{CA_PORT}{path}" and claims["exp"] > time.time()

    def do_GET(self):
        root = open(f"{self.d}/ca.crt").read()
        if self.path in ("/1.0/roots", "/1.0/intermediates"):
            return self.reply(200, {"crts": [root]})
        if self.path == "/1.0/crl":
            ossl("ca", "-config", "ca.cnf", "-gencrl", "-out", "crl.pem", cwd=self.d)
            return self.reply(200, raw=ossl("crl", "-in", "crl.pem", "-outform", "DER", cwd=self.d), ctype="application/pkix-crl")
        self.reply(404, {"message": "not found"})

    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/1.0/sign":
            if not self.verify(b["ott"], "/1.0/sign"):
                return self.reply(401, {"message": "bad token"})
            claims = TOKENS[-1]["claims"]
            sans = ",".join(("URI:" if ":" in s else "DNS:") + s for s in claims["sans"])
            open(f"{self.d}/req.csr", "w").write(b["csr"])
            eku = "serverAuth" if claims.get("icc_kind") == "server" else "clientAuth"  # like the template from icc_pki_init.sh
            open(f"{self.d}/ext", "w").write(f"subjectAltName={sans}\nextendedKeyUsage={eku}\n")
            pem = ossl("x509", "-req", "-in", "req.csr", "-CA", "ca.crt", "-CAkey", "ca.key", "-days", "30", "-set_serial", str(int.from_bytes(os.urandom(15), "big")),
                       "-extfile", "ext", "-subj", "/CN=" + claims["sub"], cwd=self.d).decode()
            serial = ossl("x509", "-noout", "-serial", data=pem.encode()).decode().split("=")[1].strip()
            FakeCA.issued[str(int(serial, 16))] = pem
            return self.reply(201, {"crt": pem, "ca": open(f"{self.d}/ca.crt").read()})
        if self.path == "/1.0/revoke":
            if not self.verify(b["ott"], "/1.0/revoke") or TOKENS[-1]["claims"]["sub"] != b["serial"] or b["serial"] not in FakeCA.issued:
                return self.reply(401, {"message": "bad token"})
            open(f"{self.d}/rev.pem", "w").write(FakeCA.issued[b["serial"]])
            ossl("ca", "-config", "ca.cnf", "-revoke", "rev.pem", cwd=self.d)
            return self.reply(200, {"status": "ok"})
        self.reply(404, {"message": "not found"})


def main():
    tmp = tempfile.mkdtemp(prefix="icc-pki-")
    d = os.path.join(tmp, "ca"); os.makedirs(d)
    ossl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.crt", "-days", "30", "-subj", "/CN=Test CA", cwd=d)
    open(f"{d}/index.txt", "w").close(); open(f"{d}/crlnumber", "w").write("01\n")
    open(f"{d}/ca.cnf", "w").write("[ca]\ndefault_ca=c\n[c]\ndatabase=index.txt\ncrlnumber=crlnumber\ncertificate=ca.crt\nprivate_key=ca.key\n"
                                   "default_md=sha256\ndefault_crl_days=7\n")
    ossl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", "prov.key", cwd=d)
    ossl("ec", "-in", "prov.key", "-pubout", "-out", "prov.pub", cwd=d)
    FakeCA.d = d
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", CA_PORT), FakeCA)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    data = os.path.join(tmp, "data")
    env = dict(os.environ, ICC_DATA_DIR=data, ICC_SEED_DIR=os.path.join(ROOT, "example", "config"), ICC_API_PORT=str(PORT), ICC_COOKIE_SECURE="false",
               ICC_ADMIN_USER="admin", ICC_ADMIN_PASSWORD="pki-test-pw", ICC_AUTH_PROVIDERS="local", ICC_PUBLIC_URL="https://icc.example.com",
               ICC_PKI_URL=f"http://127.0.0.1:{CA_PORT}", ICC_PKI_PROVISIONER_KID="test-kid", ICC_PKI_PROVISIONER_KEY_FILE=f"{d}/prov.key")
    api = subprocess.Popen([sys.executable, os.path.join(ROOT, "app", "api", "icc_api.py")], env=env)
    jar = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def call(method, path, body=None, raw=False):
        req = urllib.request.Request(B + path, method=method, headers={"Content-Type": "application/json", "X-ICC": "1"},
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with op.open(req, timeout=30) as r:
                b = r.read()
                return r.status, (b if raw else json.loads(b or b"null"))
        except urllib.error.HTTPError as e:
            b = e.read()
            return e.code, (b if raw else json.loads(b or b"null"))

    try:
        for _ in range(80):
            try:
                if call("GET", "/papi/health")[0] == 200:
                    break
            except Exception:  # noqa: BLE001
                time.sleep(0.25)
        check("PKI needs a session", call("GET", "/papi/pki")[0] == 401)
        st, _ = call("POST", "/papi/login", {"user": "admin", "password": "pki-test-pw"})
        check("login", st == 200, st)
        st, inv = call("GET", "/papi/inventory.json")
        check("feature flag", inv["icc"]["features"].get("pki") is True, inv["icc"]["features"])
        st, v = call("GET", "/papi/pki")
        check("view: configured, admin, CA cert cached", st == 200 and v["configured"] and v["canManage"] and v["ca"]["root"]["subject"] == "CN=Test CA", (st, v))
        check("view: CRL fetched", (v["ca"]["crl"] or {}).get("revoked") == 0, v["ca"])

        # issue from a CSR
        key_csr = ossl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", os.path.join(tmp, "d.key"), "-subj", "/CN=pve01.acme.lan",
                       "-addext", "subjectAltName=DNS:pve01.acme.lan").decode()
        st, r = call("POST", "/papi/pki/issue", {"device": "pve01-hq", "mode": "csr", "csr": key_csr})
        check("issue from CSR", st == 200 and r["cert"]["device"] == "pve01-hq" and "BEGIN CERTIFICATE" in r["pem"], (st, r))
        t = TOKENS[-1]
        check("sign token: ES256 signature, kid, iss, aud", t["sig_ok"] and t["hdr"]["alg"] == "ES256" and t["path"] == "/1.0/sign", t)
        check("sign token: subject = CSR CN, SANs bind the device", t["claims"]["sub"] == "pve01.acme.lan"
              and t["claims"]["sans"] == ["pve01.acme.lan", "urn:icc:device:pve01-hq"], t["claims"])
        serial = r["cert"]["serial"]
        rec = os.path.join(data, "repo", "pki", "certs", serial + ".yaml")
        check("record committed to the config repo", os.path.exists(rec) and "PRIVATE KEY" not in open(rec).read())
        log = subprocess.run(["git", "log", "-3", "--format=%s"], cwd=os.path.join(data, "repo"), capture_output=True, text=True).stdout
        check("commit message", f"pki: issued certificate {serial} for pve01-hq" in log, log)

        # issue with a generated key (PKCS#12)
        st, r2 = call("POST", "/papi/pki/issue", {"device": "nas01-hq", "mode": "keygen", "password": "short"})
        check("keygen: password length enforced", st == 400, (st, r2))
        st, r2 = call("POST", "/papi/pki/issue", {"device": "nas01-hq", "mode": "keygen", "password": "printer-pass-1", "dns": ["nas01.acme.lan"]})
        p12 = base64.b64decode(r2.get("p12", "")) if st == 200 else b""
        ok = bool(p12) and b"BEGIN CERTIFICATE" in ossl("pkcs12", "-in", "/dev/stdin", "-nokeys", "-passin", "pass:printer-pass-1", data=p12)
        check("keygen: PKCS#12 with the certificate", ok, (st, r2))

        # bad input
        st, e = call("POST", "/papi/pki/issue", {"device": "no-such-device", "mode": "csr", "csr": key_csr})
        check("unknown device refused", st == 400, (st, e))
        st, e = call("POST", "/papi/pki/issue", {"device": "pve01-hq", "mode": "csr", "csr": "not a csr"})
        check("bad CSR refused", st == 400, (st, e))

        # list + filter by device
        st, v = call("GET", "/papi/pki?device=pve01-hq")
        check("device filter", st == 200 and [c["serial"] for c in v["certs"]] == [serial] and "pem" not in v["certs"][0], v.get("certs"))
        st, c = call("GET", f"/papi/pki/cert?serial={serial}")
        check("certificate detail", st == 200 and c["info"]["serial"] == serial and c["state"] == "active", (st, c))
        check("unknown serial -> 404", call("GET", "/papi/pki/cert?serial=abcd")[0] == 404)

        # revoke
        st, e = call("POST", "/papi/pki/revoke", {"serial": serial, "reason": "keyCompromise"})
        check("revoke needs confirm", st == 400, (st, e))
        st, rv = call("POST", "/papi/pki/revoke", {"serial": serial, "reason": "keyCompromise", "confirm": True})
        check("revoke", st == 200 and rv["status"] == "revoked" and rv["reason"] == "keyCompromise", (st, rv))
        check("revoke token: subject = decimal serial", TOKENS[-1]["claims"]["sub"] == str(int(serial, 16)) and TOKENS[-1]["sig_ok"], TOKENS[-1])
        check("revoke twice -> 409", call("POST", "/papi/pki/revoke", {"serial": serial, "reason": "keyCompromise", "confirm": True})[0] == 409)
        crl = b""
        for _ in range(20):
            time.sleep(0.25)
            st, crl = call("GET", "/papi/pki/public/intermediate.crl", raw=True)
            if st == 200 and serial.upper() in ossl("crl", "-inform", "DER", "-noout", "-text", data=crl).decode().upper():
                break
        check("CRL lists the revoked serial (public, no session)", st == 200 and serial.upper() in ossl("crl", "-inform", "DER", "-noout", "-text", data=crl).decode().upper())
        st, v = call("GET", "/papi/pki")
        states = {c["serial"]: c["state"] for c in v["certs"]}
        check("states", states.get(serial) == "revoked" and list(states.values()).count("active") == 1, states)
        st, root = call("GET", "/papi/pki/public/root.crt", raw=True)
        check("root.crt public", st == 200 and b"BEGIN CERTIFICATE" in root)
        check("other public names -> 404", call("GET", "/papi/pki/public/ca.key", raw=True)[0] == 404)
    finally:
        api.terminate(); api.wait(10); srv.shutdown()
    print("all checks passed" if not FAILS else f"{len(FAILS)} check(s) FAILED: {', '.join(FAILS)}")
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
