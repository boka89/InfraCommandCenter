#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Onboarding test: endpoints, one-time links, the public onboarding API and every deliverable (Apple profile, Windows
script + CSR, PKCS#12), superseding and removal. Part 1 runs against the fake step-ca from pki_test.py.

Part 2 needs the real step-ca, step and scepclient (github.com/micromdm/scep) on PATH: it creates a PKI with
scripts/icc_pki_init.sh --webhook-url, starts step-ca with the SCEP provisioner and enrolls like an iPhone would, with
ICC's webhook deciding on the challenge and fixing the certificate's name. Skipped without them, unless
ICC_ONBOARD_TEST_REQUIRE=1.

    python3 tests/onboard_test.py
"""
import base64, http.cookiejar, http.server, json, os, plistlib, re, shutil, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pki_test as P  # noqa: E402

ROOT = P.ROOT
check, ossl = P.check, P.ossl
PORT = 18201
REAL = {"ca": 18197, "hook": 18198, "icc": 18199, "scep": 18200}


def client(port):
    jar = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def call(method, path, body=None, raw=False, session=True, headers=None):
        h = {"Content-Type": "application/json", **({"X-ICC": "1"} if session else {}), **(headers or {})}
        req = urllib.request.Request(f"http://127.0.0.1:{port}" + path, method=method, headers=h, data=json.dumps(body).encode() if body is not None else None)
        opener = op if session else urllib.request.build_opener()
        try:
            with opener.open(req, timeout=60) as r:
                b = r.read()
                return r.status, (b if raw else json.loads(b or b"null"))
        except urllib.error.HTTPError as e:
            b = e.read()
            return e.code, (b if raw else json.loads(b or b"null"))
    return call


def start_icc(env, port):
    api = subprocess.Popen([sys.executable, os.path.join(ROOT, "app", "api", "icc_api.py")], env=env)
    call = client(port)
    for _ in range(120):
        try:
            if call("GET", "/papi/health")[0] == 200:
                break
        except Exception:  # noqa: BLE001
            time.sleep(0.25)
    st, _ = call("POST", "/papi/login", {"user": "admin", "password": "onboard-test-pw"})
    check("login", st == 200, st)
    return api, call


def token_of(link):
    return link.split("#", 1)[1]


def p12_certs(p12, pw, legacy=True):
    return ossl("pkcs12", "-in", "/dev/stdin", "-nokeys", "-passin", "pass:" + pw, data=p12).decode()


def repo_has_secret(repo, needles):
    out = subprocess.run(["git", "grep", "-l", "-F", *sum((["-e", n] for n in needles), []), "HEAD"], cwd=repo, capture_output=True, text=True).stdout
    hist = subprocess.run(["git", "log", "-p", "--all"], cwd=repo, capture_output=True, text=True).stdout
    return bool(out.strip()) or any(n in hist for n in needles)


def part1(tmp):
    d = os.path.join(tmp, "ca"); os.makedirs(d)
    ossl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.crt", "-days", "30", "-subj", "/CN=Test CA", cwd=d)
    open(f"{d}/index.txt", "w").close(); open(f"{d}/crlnumber", "w").write("01\n")
    open(f"{d}/ca.cnf", "w").write("[ca]\ndefault_ca=c\n[c]\ndatabase=index.txt\ncrlnumber=crlnumber\ncertificate=ca.crt\nprivate_key=ca.key\n"
                                   "default_md=sha256\ndefault_crl_days=7\n")
    ossl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", "prov.key", cwd=d)
    ossl("ec", "-in", "prov.key", "-pubout", "-out", "prov.pub", cwd=d)
    P.FakeCA.d = d
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", P.CA_PORT), P.FakeCA)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    data = os.path.join(tmp, "data")
    env = dict(os.environ, ICC_DATA_DIR=data, ICC_SEED_DIR=os.path.join(ROOT, "example", "config"), ICC_API_PORT=str(PORT), ICC_COOKIE_SECURE="false",
               ICC_ADMIN_USER="admin", ICC_ADMIN_PASSWORD="onboard-test-pw", ICC_AUTH_PROVIDERS="local", ICC_PUBLIC_URL="https://icc.example.com",
               ICC_PKI_URL=f"http://127.0.0.1:{P.CA_PORT}", ICC_PKI_PROVISIONER_KID="test-kid", ICC_PKI_PROVISIONER_KEY_FILE=f"{d}/prov.key",
               ICC_RADIUS_AGENT_TOKEN="onboard-test-agent-token", ICC_RADIUS_SERVER_NAME="radius.example.com")
    api, call = start_icc(env, PORT)
    repo = os.path.join(data, "repo")
    try:
        check("endpoints need a session", client(PORT)("GET", "/papi/endpoints", session=False)[0] == 401)
        st, inv = call("GET", "/papi/inventory.json")
        check("feature flag", inv["icc"]["features"].get("endpoints") is True, inv["icc"]["features"])
        st, v = call("GET", "/papi/endpoints")
        check("view: empty, no SCEP", st == 200 and v["endpoints"] == [] and v["scep"] is False and v["canManage"], (st, v))
        st, e = call("POST", "/papi/endpoints/settings", {"value": {"ssid": "Bad<SSID"}})
        check("settings: SSID characters checked", st == 400, (st, e))
        st, v = call("POST", "/papi/endpoints/settings", {"value": {"ssid": "Corp WiFi", "wired": True, "linkDays": 3, "certDays": 200}})
        check("settings saved to radius.yaml", st == 200 and v["settings"]["ssid"] == "Corp WiFi" and "onboarding:" in open(os.path.join(repo, "radius.yaml")).read(), (st, v))

        # --- Apple, PKCS#12 inside the profile (no SCEP configured)
        st, e = call("POST", "/papi/endpoints/create", {"name": "", "platform": "ios"})
        check("create: name required", st == 400, (st, e))
        st, r = call("POST", "/papi/endpoints/create", {"name": "Anna's iPhone", "owner": "anna", "platform": "ios"})
        check("create endpoint + link", st == 200 and r["endpoint"]["id"] == "anna-s-iphone" and r["link"].startswith("https://icc.example.com/onboard/#"), (st, r))
        tok = token_of(r["link"])
        st, r2 = call("POST", "/papi/endpoints/create", {"name": "Anna's iPhone", "platform": "ios"})
        check("create: id made unique", st == 200 and r2["endpoint"]["id"] == "anna-s-iphone-2", (st, r2))
        st, e = call("POST", "/papi/endpoints/create", {"id": "pve01-hq", "name": "clash", "platform": "ios"})
        check("create: inventory id refused", st == 400, (st, e))
        pub = client(PORT)
        st, e = pub("POST", "/papi/onboard/info", {"token": "nope"}, session=False)
        check("public: bad token 404", st == 404, (st, e))
        st, info = pub("POST", "/papi/onboard/info", {"token": tok}, session=False)
        check("public: info", st == 200 and info["endpoint"]["name"] == "Anna's iPhone" and info["ssid"] == "Corp WiFi" and info["serverName"] == "radius.example.com"
              and info["scep"] is False and len(info["rootSha256"]) == 64, (st, info))
        st, a = pub("POST", "/papi/onboard/apple", {"token": tok, "platform": "ios"}, session=False)
        check("public: Apple profile ticket", st == 200 and a["url"].startswith("/papi/onboard/dl/") and a["enrolled"], (st, a))
        st, prof = pub("GET", a["url"], raw=True, session=False)
        pl = plistlib.loads(prof) if st == 200 else {}
        types = [x["PayloadType"] for x in pl.get("PayloadContent", [])]
        check("profile: root, intermediate, PKCS#12, Wi-Fi", types == ["com.apple.security.root", "com.apple.security.pkcs1", "com.apple.security.pkcs12", "com.apple.wifi.managed"], types)
        wifi = next((x for x in pl.get("PayloadContent", []) if x["PayloadType"] == "com.apple.wifi.managed"), {})
        pk = next((x for x in pl.get("PayloadContent", []) if x["PayloadType"] == "com.apple.security.pkcs12"), {})
        check("profile: EAP-TLS pinned to the RADIUS name and the CA", wifi.get("SSID_STR") == "Corp WiFi" and wifi["EAPClientConfiguration"]["AcceptEAPTypes"] == [13]
              and wifi["EAPClientConfiguration"]["TLSTrustedServerNames"] == ["radius.example.com"] and wifi["PayloadCertificateUUID"] == pk.get("PayloadUUID"), wifi)
        certs = p12_certs(pk.get("PayloadContent", b""), pk.get("Password", "x")) if pk else ""
        check("profile: PKCS#12 holds the endpoint's certificate", "CN=anna-s-iphone" in certs.replace(" = ", "=") and "urn:icc:device:anna-s-iphone" in ossl("x509", "-noout", "-text", data=certs.encode()).decode(), certs[:300])
        check("download ticket is single use", pub("GET", a["url"], raw=True, session=False)[0] == 404)
        check("link closed after enrollment", pub("POST", "/papi/onboard/info", {"token": tok}, session=False)[0] == 404)
        st, v = call("GET", "/papi/endpoints")
        ep = next(x for x in v["endpoints"] if x["id"] == "anna-s-iphone")
        check("endpoint enrolled, link used, one active cert", ep["status"] == "enrolled" and ep["link"]["state"] == "used" and ep["activeCerts"] == 1, ep)

        # --- Windows: script + CSR
        st, r = call("POST", "/papi/endpoints/create", {"name": "Laptop Bob", "owner": "bob", "platform": "windows"})
        wtok = token_of(r["link"])
        st, w = pub("POST", "/papi/onboard/windows", {"token": wtok}, session=False)
        st, ps = pub("GET", w["url"], raw=True, session=False)
        ps = ps.decode("utf-8-sig")
        check("windows script: token, SSID, EAP-TLS machine profile, root pin", st == 200 and wtok in ps and "<name>Corp WiFi</name>" in ps and "<authMode>machine</authMode>" in ps
              and "<ServerNames>radius.example.com</ServerNames>" in ps and "LANProfile" in ps and "\r\n" in ps, ps[:400])
        sha1 = ossl("x509", "-noout", "-fingerprint", "-sha1", data=open(f"{d}/ca.crt", "rb").read()).decode().split("=")[1].strip().replace(":", " ").lower()
        check("windows script: TrustedRootCA = root SHA-1", f"<TrustedRootCA>{sha1}</TrustedRootCA>" in ps, sha1)
        bad = ossl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", os.path.join(tmp, "w0.key"), "-subj", "/CN=someone-else").decode()
        st, e = pub("POST", "/papi/onboard/csr", {"token": wtok, "csr": bad}, session=False)
        check("csr: other name refused", st == 400, (st, e))
        bad2 = ossl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", os.path.join(tmp, "w1.key"), "-subj", "/CN=laptop-bob", "-addext", "subjectAltName=DNS:evil.example.com").decode()
        st, e = pub("POST", "/papi/onboard/csr", {"token": wtok, "csr": bad2}, session=False)
        check("csr: extra SAN refused", st == 400, (st, e))
        csr = ossl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", os.path.join(tmp, "w.key"), "-subj", "/CN=laptop-bob").decode()
        csr = csr.replace("CERTIFICATE REQUEST", "NEW CERTIFICATE REQUEST")  # how certreq.exe writes it
        st, c = pub("POST", "/papi/onboard/csr", {"token": wtok, "csr": csr}, session=False)
        txt = ossl("x509", "-noout", "-text", data=c["pem"].encode()).decode() if st == 200 else ""
        check("csr: certificate for the endpoint", st == 200 and "urn:icc:device:laptop-bob" in txt and "BEGIN CERTIFICATE" in c["root"], (st, c))
        check("csr: token works once", pub("POST", "/papi/onboard/csr", {"token": wtok, "csr": csr}, session=False)[0] == 404)

        # --- Android: PKCS#12 with a one-time password
        st, r = call("POST", "/papi/endpoints/create", {"name": "Pixel Carol", "platform": "android"})
        atok = token_of(r["link"])
        st, a = pub("POST", "/papi/onboard/p12", {"token": atok}, session=False)
        st2, p12 = pub("GET", a["url"], raw=True, session=False)
        certs = p12_certs(p12, a["password"]) if st2 == 200 else ""
        again = [pub("GET", a["url"], raw=True, session=False) for _ in range(3)]
        check("p12: can be downloaded again twice, then no more", [x[0] for x in again] == [200, 200, 404] and again[0][1] == p12, [x[0] for x in again])
        check("p12: password, identity, server name", st == 200 and re.fullmatch(r"[a-z0-9]{4}(-[a-z0-9]{4}){3}", a["password"]) and a["identity"] == "pixel-carol"
              and a["serverName"] == "radius.example.com", (st, a))
        check("p12: endpoint cert + CA chain (root included)", certs.count("BEGIN CERTIFICATE") >= 2 and "Test CA" in certs, certs[:200])
        alg = subprocess.run(["openssl", "pkcs12", "-in", "/dev/stdin", "-info", "-noout", "-passin", "pass:" + a["password"]], input=p12, capture_output=True).stderr.decode()
        check("p12: 3DES/SHA-1 for older phones", "3DES" in alg or "pbeWithSHA1And3-KeyTripleDES-CBC" in alg, alg)

        # --- new link for the iPhone, enroll again: the old certificate is superseded
        st, v = call("GET", "/papi/endpoints")
        old_serials = [c["serial"] for c in call("GET", "/papi/pki?device=anna-s-iphone")[1]["certs"]]
        st, l = call("POST", "/papi/endpoints/link", {"id": "anna-s-iphone"})
        check("new link", st == 200 and l["link"] != r["link"], (st, l))
        st, a = pub("POST", "/papi/onboard/p12", {"token": token_of(l["link"])}, session=False)
        for _ in range(40):
            certs = call("GET", "/papi/pki?device=anna-s-iphone")[1]["certs"]
            if any(c["serial"] in old_serials and c["state"] == "revoked" for c in certs):
                break
            time.sleep(0.25)
        check("re-enrollment revokes the older certificate (superseded)", st == 200 and [c.get("reason") for c in certs if c["serial"] in old_serials] == ["superseded"]
              and sum(c["state"] == "active" for c in certs) == 1, certs)
        st, l2 = call("POST", "/papi/endpoints/link", {"id": "anna-s-iphone-2", "revoke": True})
        ep2 = next(x for x in l2["view"]["endpoints"] if x["id"] == "anna-s-iphone-2")
        check("link revoked", st == 200 and ep2["link"]["state"] == "none", ep2)

        # --- RADIUS sees endpoints; removal
        st, rv = call("GET", "/papi/radius")
        check("RADIUS: endpoints are devices", rv["devices"].get("laptop-bob", {}).get("kind") == "endpoint", rv.get("devices"))
        st, e = call("POST", "/papi/endpoints/delete", {"id": "pixel-carol"})
        check("delete needs confirm", st == 400, (st, e))
        serial = call("GET", "/papi/pki?device=pixel-carol")[1]["certs"][0]["serial"]
        st, v = call("POST", "/papi/endpoints/delete", {"id": "pixel-carol", "confirm": True})
        check("delete: gone, certificate revoked", st == 200 and "pixel-carol" not in [x["id"] for x in v["view"]["endpoints"]]
              and call("GET", f"/papi/pki/cert?serial={serial}")[1]["state"] == "revoked", (st, v))
        check("endpoints.yaml in Git, no tokens or passwords in the repo", "laptop-bob" in open(os.path.join(repo, "endpoints.yaml")).read()
              and not repo_has_secret(repo, [tok, wtok, atok, a["password"]]))
        log = subprocess.run(["git", "log", "-12", "--format=%an|%s"], cwd=repo, capture_output=True, text=True).stdout
        check("commits: admin adds, Onboarding enrolls", "endpoints: added laptop-bob" in log and "Onboarding via ICC|endpoints: laptop-bob enrolled (windows-csr)" in log, log)
        st, e = pub("POST", "/papi/endpoints/create", {"name": "x", "platform": "ios"}, session=False)
        check("admin API needs a session", st == 401, (st, e))
    finally:
        api.terminate(); api.wait(10); srv.shutdown()


def part2(tmp):
    need = [shutil.which(x) for x in ("step", "step-ca", "scepclient")]
    if not all(need):
        msg = "part 2 (real step-ca + SCEP) skipped: needs step, step-ca and scepclient on PATH"
        if os.environ.get("ICC_ONBOARD_TEST_REQUIRE") == "1":
            check(msg, False)
        else:
            print("SKIP", msg)
        return
    out = os.path.join(tmp, "pki")
    pw = os.path.join(tmp, "rootpw"); open(pw, "w").write("onboard-test-root-pw")
    r = subprocess.run(["bash", os.path.join(ROOT, "scripts", "icc_pki_init.sh"), "--name", "Onboard Test", "--dns", "localhost", "--public-url",
                        f"http://127.0.0.1:{REAL['icc']}", "--webhook-url", f"https://localhost:{REAL['hook']}", "--out", out],
                       env=dict(os.environ, ICC_PKI_ROOT_PASSWORD_FILE=pw), capture_output=True, text=True)
    check("init script with --webhook-url", r.returncode == 0, r.stderr[-500:])
    c = os.path.join(out, "cluster")
    cfg = json.load(open(os.path.join(c, "ca.json")))
    check("ca.json has the SCEP provisioner with both webhooks", [p["type"] for p in cfg["authority"]["provisioners"]] == ["JWK", "SCEP"]
          and [w["kind"] for w in cfg["authority"]["provisioners"][1]["options"]["webhooks"]] == ["SCEPCHALLENGE", "NOTIFYING"])
    sp = cfg["authority"]["provisioners"][1]
    ra = base64.b64decode(sp.get("decrypterCertificate", "")) if sp.get("decrypterCertificate") else b""
    check("SCEP provisioner has an RA (decrypter) certificate signed by the intermediate, no key files left behind",
          ra and subprocess.run(["openssl", "verify", "-CAfile", f"{c}/root_ca.crt", "-untrusted", f"{c}/intermediate_ca.crt", "/dev/stdin"], input=ra,
                                capture_output=True).returncode == 0 and not [f for f in os.listdir(c) if f.startswith(".scep") or f.endswith(".srl")], os.listdir(c))
    old = dict(cfg, authority=dict(cfg["authority"], provisioners=cfg["authority"]["provisioners"][:1]))
    json.dump(old, open(os.path.join(tmp, "old-ca.json"), "w"))
    r = subprocess.run(["bash", os.path.join(ROOT, "scripts", "icc_pki_init.sh"), "--add-scep", os.path.join(tmp, "old-ca.json"), "--ca-dir", c,
                        "--webhook-url", "https://icc:8444", "--public-url", "https://icc.example.com"], capture_output=True, text=True)
    new = json.load(open(os.path.join(tmp, "old-ca.json.new"))) if r.returncode == 0 else {}
    check("--add-scep --ca-dir adds the provisioner with its RA certificate", r.returncode == 0
          and new["authority"]["provisioners"][1].get("decrypterKeyPEM") and not [f for f in os.listdir(c) if f.startswith(".scep")], r.stderr[-300:])
    cfg.update(root=f"{c}/root_ca.crt", crt=f"{c}/intermediate_ca.crt", key=f"{c}/intermediate_ca_key", address=f"127.0.0.1:{REAL['ca']}",
               insecureAddress=f"127.0.0.1:{REAL['scep']}", db={"type": "badgerv2", "dataSource": os.path.join(tmp, "db")})
    json.dump(cfg, open(os.path.join(tmp, "ca.json"), "w"))
    calog = open(os.path.join(tmp, "ca.log"), "w")
    ca = subprocess.Popen(["step-ca", "--password-file", f"{c}/password", os.path.join(tmp, "ca.json")], stdout=calog, stderr=subprocess.STDOUT)
    data = os.path.join(tmp, "data2")
    env = dict(os.environ, ICC_DATA_DIR=data, ICC_SEED_DIR=os.path.join(ROOT, "example", "config"), ICC_API_PORT=str(REAL["icc"]), ICC_COOKIE_SECURE="false",
               ICC_ADMIN_USER="admin", ICC_ADMIN_PASSWORD="onboard-test-pw", ICC_AUTH_PROVIDERS="local", ICC_PUBLIC_URL=f"http://127.0.0.1:{REAL['icc']}",
               ICC_PKI_URL=f"https://localhost:{REAL['ca']}", ICC_PKI_ROOT_FILE=f"{c}/root_ca.crt", ICC_PKI_PROVISIONER_KID_FILE=f"{c}/provisioner.kid",
               ICC_PKI_PROVISIONER_KEY_FILE=f"{c}/provisioner.key", ICC_PKI_SCEP_PROVISIONER="icc-scep", ICC_ONBOARD_WEBHOOK_HOST="localhost",
               ICC_ONBOARD_WEBHOOK_PORT=str(REAL["hook"]), ICC_ONBOARD_WEBHOOK_BIND="127.0.0.1", ICC_RADIUS_SERVER_NAME="radius.example.com", ICC_PKI_CRL_REFRESH_S="5")
    time.sleep(2)
    api, call = start_icc(env, REAL["icc"])
    try:
        for _ in range(120):  # the webhook listener needs its certificate from the CA
            if "onboarding webhook listening" in open(os.path.join(tmp, "ca.log")).read() or _port_open(REAL["hook"]):
                break
            time.sleep(0.25)
        check("webhook listener up (TLS, certificate from the CA)", _port_open(REAL["hook"]))
        call("POST", "/papi/endpoints/settings", {"value": {"ssid": "Corp"}})
        st, r = call("POST", "/papi/endpoints/create", {"name": "Dan's iPad", "owner": "dan", "platform": "ios"})
        tok = token_of(r["link"])
        pub = client(REAL["icc"])
        st, info = pub("POST", "/papi/onboard/info", {"token": tok}, session=False)
        check("real: SCEP offered", st == 200 and info["scep"] is True, (st, info))
        st, a = pub("POST", "/papi/onboard/apple", {"token": tok, "platform": "ios"}, session=False)
        prof = plistlib.loads(pub("GET", a["url"], raw=True, session=False)[1])
        scep = next(x for x in prof["PayloadContent"] if x["PayloadType"] == "com.apple.security.scep")["PayloadContent"]
        check("real: profile carries SCEP, not a key", not a["enrolled"] and scep["URL"].endswith("/scep/icc-scep") and scep["Subject"] == [[["CN", "dan-s-ipad"]]]
              and len(scep["Challenge"]) > 20, scep)

        def enroll(name, challenge, cn):
            wd = os.path.join(tmp, name); os.makedirs(wd)
            p = subprocess.run(["scepclient", "-server-url", f"http://127.0.0.1:{REAL['scep']}/scep/icc-scep", "-challenge", challenge, "-cn", cn,
                                "-private-key", "k.pem", "-certificate", "c.pem"], cwd=wd, capture_output=True, text=True, timeout=60)
            crt = os.path.join(wd, "c.pem")
            return (open(crt).read() if os.path.exists(crt) else ""), p.stdout + p.stderr
        pem, outp = enroll("bad", "wrong-challenge", "dan-s-ipad")
        check("real: wrong challenge refused", not pem, outp[-300:])
        pem, outp = enroll("good", scep["Challenge"], "evil-name")
        txt = ossl("x509", "-noout", "-text", "-subject", "-nameopt", "RFC2253", data=pem.encode()).decode() if pem else ""
        check("real: SCEP certificate named by ICC, not by the device", "CN=dan-s-ipad" in txt and "URI:urn:icc:device:dan-s-ipad" in txt
              and "TLS Web Client Authentication" in txt and "evil" not in txt, outp[-400:] + txt[:400])
        ep = {}
        for _ in range(60):
            ep = next((x for x in call("GET", "/papi/endpoints")[1]["endpoints"] if x["id"] == "dan-s-ipad"), {})
            if ep.get("status") == "enrolled":
                break
            time.sleep(0.25)
        check("real: notify webhook recorded the certificate, link closed", ep.get("status") == "enrolled" and ep.get("enrolledVia") == "scep"
              and ep["link"]["state"] == "used" and ep["activeCerts"] == 1, ep)
        pem2, outp = enroll("again", scep["Challenge"], "dan-s-ipad")
        check("real: challenge dead after enrollment", not pem2, outp[-300:])
        # Windows path against the real CA (JWK provisioner, CN/SAN checks of step-ca)
        st, r = call("POST", "/papi/endpoints/create", {"name": "Win Erin", "platform": "windows"})
        csr = ossl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", os.path.join(tmp, "e.key"), "-subj", "/CN=win-erin").decode()
        st, cr = pub("POST", "/papi/onboard/csr", {"token": token_of(r["link"]), "csr": csr.replace("CERTIFICATE REQUEST", "NEW CERTIFICATE REQUEST")}, session=False)
        txt = ossl("x509", "-noout", "-text", data=cr["pem"].encode()).decode() if st == 200 else ""
        check("real: Windows CSR signed by step-ca", st == 200 and "URI:urn:icc:device:win-erin" in txt and "TLS Web Client Authentication" in txt, (st, cr))
        st, r = call("POST", "/papi/endpoints/create", {"name": "Phone Finn", "platform": "android"})
        st, a = pub("POST", "/papi/onboard/p12", {"token": token_of(r["link"])}, session=False)
        p12 = pub("GET", a["url"], raw=True, session=False)[1] if st == 200 else b""
        check("real: Android PKCS#12 from step-ca", st == 200 and "Onboard Test Root CA" in p12_certs(p12, a["password"]), (st, a))
    finally:
        api.terminate(); api.wait(10); ca.terminate(); ca.wait(10)


def _port_open(port):
    import socket
    s = socket.socket()
    s.settimeout(0.5)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def main():
    tmp = tempfile.mkdtemp(prefix="icc-onboard-")
    try:
        part1(tmp)
        part2(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{'FAILED: ' + str(len(P.FAILS)) if P.FAILS else 'all onboarding checks passed'}")
    sys.exit(1 if P.FAILS else 0)


if __name__ == "__main__":
    main()
