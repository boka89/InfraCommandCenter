#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""RADIUS test: policy decisions, ICC's RADIUS API and bundle, the agent, and (when installed) real EAP-TLS logins
through FreeRADIUS with eapol_test.

Uses the fake step-ca from pki_test.py. The FreeRADIUS part needs `freeradius` (with rlm_rest) and `eapol_test`
(Debian/Ubuntu: apt install freeradius freeradius-rest eapoltest); without them it is skipped, unless
ICC_RADIUS_TEST_REQUIRE=1 (CI).

    python3 tests/radius_test.py
"""
import http.server, json, os, shutil, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "api"))
import yaml  # noqa: E402
import pki_test as P  # noqa: E402
import icc_radius_policy as pol  # noqa: E402

ROOT = P.ROOT
PORT, CA_PORT = P.PORT, P.CA_PORT
AGENT_PORT, AUTH_PORT = 18195, 18196
TOKEN = "radius-test-token-0123456789"
check = P.check


def unit():
    b = {"defaults": {"unmatched": "reject", "staleCrl": "reject"},
         "policies": [{"id": "cams", "name": "Cameras", "match": {"types": ["camera"]}, "action": "reject"},
                      {"id": "corp", "name": "Corp Wi-Fi", "match": {"ssids": ["Corp"], "sites": ["hq"]}, "action": "accept", "vlan": 20,
                       "filterId": "corp-acl", "sessionTimeout": 3600},
                      {"id": "off", "enabled": False, "match": {}, "action": "accept", "vlan": 99},
                      {"id": "guest", "match": {}, "action": "accept", "vlan": 50}],
         "devices": {"pc1": {"type": "physical", "site": "hq"}, "cam1": {"type": "camera", "site": "hq"},
                     "pc2": {"type": "physical", "site": "hq", "enabled": False}, "pc3": {"type": "vm", "site": "br", "policy": "corp", "vlan": 30}},
         "certs": {"0a": {"device": "pc1", "status": "active", "notAfter": "2999-01-01T00:00:00Z"},
                   "0b": {"device": "cam1", "status": "active", "notAfter": "2999-01-01T00:00:00Z"},
                   "0c": {"device": "pc2", "status": "active", "notAfter": "2999-01-01T00:00:00Z"},
                   "0d": {"device": "pc3", "status": "active", "notAfter": "2999-01-01T00:00:00Z"},
                   "0e": {"device": "pc1", "status": "revoked", "notAfter": "2999-01-01T00:00:00Z"},
                   "0f": {"device": "pc1", "status": "active", "notAfter": "2000-01-01T00:00:00Z"},
                   "10": {"device": "gone", "status": "active", "notAfter": "2999-01-01T00:00:00Z"},
                   "11": {"device": "", "kind": "server", "status": "active", "notAfter": "2999-01-01T00:00:00Z"}},
         "crl": {"nextUpdate": "2999-01-01T00:00:00Z", "serials": ["12"]}}
        # 0x12 is in the CRL but not in certs
    b["certs"]["12"] = {"device": "pc1", "status": "active", "notAfter": "2999-01-01T00:00:00Z"}

    def d(serial, ssid="", nas="", **kw):
        return pol.decide(dict(b, **kw), {"serial": serial, "ssid": ssid, "nas": nas})
    r = d("0A", "Corp")
    check("unit: first matching rule, reply attributes", r["decision"] == "accept" and r["policy"] == "corp"
          and r["reply"] == {"Tunnel-Type": "VLAN", "Tunnel-Medium-Type": "IEEE-802", "Tunnel-Private-Group-Id": "20", "Filter-Id": "corp-acl",
                             "Session-Timeout": "3600"}, r)
    check("unit: serial spellings", d("0x00:0a", "Corp")["decision"] == "accept" and pol.norm_serial("ABC") == "0abc")
    check("unit: falls through disabled rule to guest", d("0a", "Other")["policy"] == "guest" and d("0a", "Other")["reply"]["Tunnel-Private-Group-Id"] == "50")
    check("unit: reject rule", d("0b", "Corp")["decision"] == "reject" and d("0b")["policy"] == "cams")
    check("unit: device switched off", d("0c", "Corp")["decision"] == "reject" and "off" in d("0c")["reason"])
    r = d("0d", "")
    check("unit: device rule + VLAN override", r["decision"] == "accept" and r["policy"] == "corp" and r["reply"]["Tunnel-Private-Group-Id"] == "30", r)
    check("unit: revoked record", "revoked" in d("0e", "Corp")["reason"])
    check("unit: revoked in CRL", "CRL" in d("12", "Corp")["reason"])
    check("unit: expired", "expired" in d("0f", "Corp")["reason"])
    check("unit: device gone", d("10")["decision"] == "reject" and "no longer" in d("10")["reason"])
    check("unit: server cert can't log in", "server" in d("11")["reason"])
    check("unit: unknown cert", "Unknown" in d("99")["reason"] and "certificate" in d("")["reason"].lower())
    check("unit: stale CRL rejects", "CRL expired" in d("0a", "Corp", crl={"nextUpdate": "2001-01-01T00:00:00Z"})["reason"])
    check("unit: stale CRL accepted when configured", d("0a", "Corp", crl={"nextUpdate": "2001-01-01T00:00:00Z"},
                                                        defaults={"staleCrl": "accept"})["decision"] == "accept")
    nb = dict(b, policies=[b["policies"][0]])
    check("unit: unmatched default", pol.decide(nb, {"serial": "0a"})["decision"] == "reject"
          and pol.decide(dict(nb, defaults={"unmatched": "accept"}), {"serial": "0a"})["decision"] == "accept")
    check("unit: SSID from Called-Station-Id", pol.ssid_of("AA-BB-CC-DD-EE-FF:Corp WiFi") == "Corp WiFi" and pol.ssid_of("aabbccddeeff") == "")
    check("unit: NAS match", pol.decide(dict(b, policies=[{"id": "x", "match": {"nas": ["sw1"]}, "action": "accept"}]),
                                         {"serial": "0a", "nas": "sw1"})["decision"] == "accept")


def eapol(tmp, name, cert, key, ca, ident="host"):
    conf = os.path.join(tmp, f"eapol-{name}.conf")
    open(conf, "w").write(f'network={{\n key_mgmt=WPA-EAP\n eap=TLS\n identity="{ident}"\n ca_cert="{ca}"\n client_cert="{cert}"\n'
                          f' private_key="{key}"\n eapol_flags=0\n}}\n')
    r = subprocess.run(["eapol_test", "-c", conf, "-a", "127.0.0.1", "-p", str(AUTH_PORT), "-s", "testing123", "-t", "10"],
                       capture_output=True, text=True, timeout=60)
    return r.returncode == 0 and "SUCCESS" in r.stdout, r.stdout


def main():
    unit()
    tmp = tempfile.mkdtemp(prefix="icc-radius-")
    d = os.path.join(tmp, "ca"); os.makedirs(d)
    P.ossl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.crt", "-days", "30", "-subj", "/CN=Test CA", cwd=d)
    open(f"{d}/index.txt", "w").close(); open(f"{d}/crlnumber", "w").write("01\n")
    open(f"{d}/ca.cnf", "w").write("[ca]\ndefault_ca=c\n[c]\ndatabase=index.txt\ncrlnumber=crlnumber\ncertificate=ca.crt\nprivate_key=ca.key\n"
                                   "default_md=sha256\ndefault_crl_days=7\n")
    P.ossl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", "prov.key", cwd=d)
    P.ossl("ec", "-in", "prov.key", "-pubout", "-out", "prov.pub", cwd=d)
    P.FakeCA.d = d
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", CA_PORT), P.FakeCA)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    data = os.path.join(tmp, "data")
    env = dict(os.environ, ICC_DATA_DIR=data, ICC_SEED_DIR=os.path.join(ROOT, "example", "config"), ICC_API_PORT=str(PORT), ICC_COOKIE_SECURE="false",
               ICC_ADMIN_USER="admin", ICC_ADMIN_PASSWORD="radius-test-pw", ICC_AUTH_PROVIDERS="local", ICC_PUBLIC_URL="https://icc.example.com",
               ICC_PKI_URL=f"http://127.0.0.1:{CA_PORT}", ICC_PKI_PROVISIONER_KID="test-kid", ICC_PKI_PROVISIONER_KEY_FILE=f"{d}/prov.key",
               ICC_RADIUS_AGENT_TOKEN=TOKEN, ICC_RADIUS_SERVER_NAME="radius.test")
    api = subprocess.Popen([sys.executable, os.path.join(ROOT, "app", "api", "icc_api.py")], env=env)
    procs = [api]
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(P.http.cookiejar.CookieJar()))

    def call(method, path, body=None, headers=None):
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}" + path, method=method,
                                     headers={"Content-Type": "application/json", "X-ICC": "1", **(headers or {})},
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with op.open(req, timeout=60) as r:
                b = r.read()
                return r.status, (json.loads(b) if b else None), r.headers
        except urllib.error.HTTPError as e:
            b = e.read()
            return e.code, (json.loads(b) if b else None), e.headers

    def key_csr(name, cn):
        k = os.path.join(tmp, name + ".key")
        csr = P.ossl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", k, "-subj", "/CN=" + cn).decode()
        return k, csr

    try:
        for _ in range(80):
            try:
                if call("GET", "/papi/health")[0] == 200:
                    break
            except Exception:  # noqa: BLE001
                time.sleep(0.25)
        check("bundle needs the agent token", call("GET", "/papi/sd/radius/bundle")[0] == 401
              and call("GET", "/papi/sd/radius/bundle", headers={"Authorization": "Bearer wrong"})[0] == 401)
        check("RADIUS view needs a session", call("GET", "/papi/radius")[0] == 401)
        st, _, _ = call("POST", "/papi/login", {"user": "admin", "password": "radius-test-pw"})
        check("login", st == 200, st)
        st, inv, _ = call("GET", "/papi/inventory.json")
        check("feature flag", inv["icc"]["features"].get("radius") is True)

        # configuration
        st, e, _ = call("POST", "/papi/radius/save", {"section": "nasClients", "value": [{"device": "no-such", "ip": "127.0.0.1"}]})
        check("NAS must be an inventory device", st == 400, (st, e))
        st, v, _ = call("POST", "/papi/radius/save", {"section": "nasClients", "value": [{"device": "ap01-hq", "ip": "127.0.0.1", "secret": "ap01-hq"}]})
        check("save NAS clients", st == 200 and v["nasClients"] == [{"device": "ap01-hq", "ip": "127.0.0.1", "secret": "ap01-hq"}], (st, v))
        st, e, _ = call("POST", "/papi/radius/save", {"section": "policies", "value": [{"id": "Bad Id"}]})
        check("rule id validated", st == 400, (st, e))
        rules = [{"id": "nas-reject", "name": "NAS boxes", "match": {"types": ["nas"]}, "action": "reject"},
                 {"id": "servers", "name": "Servers", "match": {"types": ["physical"], "sites": ["hq"]}, "action": "accept", "vlan": 20,
                  "filterId": "srv-acl", "sessionTimeout": 7200}]
        st, v, _ = call("POST", "/papi/radius/save", {"section": "policies", "value": rules})
        check("save rules", st == 200 and [p["id"] for p in v["policies"]] == ["nas-reject", "servers"], (st, v))
        st, v, _ = call("POST", "/papi/radius/save", {"section": "defaults", "value": {"unmatched": "reject", "staleCrl": "reject"}})
        check("save defaults", st == 200 and v["defaults"] == {"unmatched": "reject", "staleCrl": "reject"}, (st, v))
        st, v, _ = call("POST", "/papi/radius/device", {"device": "pve02-hq", "enabled": False})
        check("device switched off", st == 200 and v["device"]["settings"]["enabled"] is False, (st, v))
        st, v, _ = call("POST", "/papi/radius/device", {"device": "pve03-hq", "policy": "servers", "vlan": 33})
        check("device rule + VLAN", st == 200 and v["device"]["settings"] == {"enabled": True, "policy": "servers", "vlan": 33}, (st, v))
        st, e, _ = call("POST", "/papi/radius/device", {"device": "pve03-hq", "policy": "nope"})
        check("device rule must exist", st == 400, (st, e))
        st, e, _ = call("POST", "/papi/radius/save", {"section": "policies", "value": rules[:1]})
        check("rule in use cannot be deleted", st == 400 and "pve03-hq" in e["error"], (st, e))
        st, t, _ = call("POST", "/papi/radius/test", {"device": "pve01-hq", "nas": "ap01-hq"})
        check("which rule matches", st == 200 and t["decision"] == "accept" and t["policy"] == "servers", (st, t))
        st, t, _ = call("POST", "/papi/radius/test", {"device": "nas01-hq"})
        check("which rule matches (reject)", st == 200 and t["decision"] == "reject" and t["policy"] == "nas-reject", (st, t))
        repo = os.path.join(data, "repo")
        y = open(os.path.join(repo, "radius.yaml")).read()
        log = subprocess.run(["git", "log", "-8", "--format=%s"], cwd=repo, capture_output=True, text=True).stdout
        check("radius.yaml committed, no secret values", "ap01-hq" in y and "testing123" not in y and "radius: saved 2 rule(s)" in log, log)

        # certificates for the logins
        certs = {}
        for dev in ("pve01-hq", "pve02-hq", "pve03-hq", "nas01-hq", "dc01-hq"):
            k, csr = key_csr(dev, dev + ".acme.lan")
            st, r, _ = call("POST", "/papi/pki/issue", {"device": dev, "mode": "csr", "csr": csr})
            check(f"issue {dev}", st == 200, (st, r))
            cf = os.path.join(tmp, dev + ".crt"); open(cf, "w").write(r["pem"])
            certs[dev] = (cf, k, r["cert"]["serial"])
        st, r, _ = call("POST", "/papi/pki/revoke", {"serial": certs["dc01-hq"][2], "reason": "keyCompromise", "confirm": True})
        check("revoke dc01-hq", st == 200, (st, r))
        time.sleep(1.5)

        # bundle
        auth = {"Authorization": "Bearer " + TOKEN}
        st, bnd, h = call("GET", "/papi/sd/radius/bundle", headers=auth)
        check("bundle", st == 200 and bnd["version"] == 1 and bnd["serverName"] == "radius.test" and len(bnd["certs"]) == 5
              and bnd["devices"]["pve02-hq"]["enabled"] is False and bnd["nas"][0]["secret"] == "ap01-hq" and "secret" not in json.dumps(bnd["defaults"]), bnd)
        check("bundle: CRL serials", certs["dc01-hq"][2] in bnd["crl"]["serials"], bnd["crl"])
        check("bundle: ETag / 304", call("GET", "/papi/sd/radius/bundle", headers=dict(auth, **{"If-None-Match": h["ETag"]}))[0] == 304)

        # agent
        state, run, nas = (os.path.join(tmp, x) for x in ("state", "run", "nas"))
        os.makedirs(nas)
        open(os.path.join(nas, "ap01-hq"), "w").write("testing123\n")
        aenv = dict(os.environ, ICC_RADIUS_ICC_URL=f"http://127.0.0.1:{PORT}/papi/sd/radius", ICC_RADIUS_AGENT_TOKEN=TOKEN, ICC_RADIUS_AGENT_NAME="radius-0",
                    ICC_RADIUS_STATE_DIR=state, ICC_RADIUS_RUN_DIR=run, ICC_RADIUS_NAS_SECRETS_DIR=nas, ICC_RADIUS_LISTEN=f"127.0.0.1:{AGENT_PORT}",
                    ICC_RADIUS_METRICS_LISTEN=f"127.0.0.1:{AGENT_PORT + 10}", ICC_RADIUS_POLL_S="5", ICC_RADIUS_REPORT_S="5")
        agent = subprocess.Popen([sys.executable, os.path.join(ROOT, "app", "api", "icc_radius_agent.py")], env=aenv)
        procs.append(agent)
        for _ in range(120):
            if all(os.path.exists(os.path.join(run, f)) for f in ("clients.conf", "ca.pem", "server.pem", "server.key")):
                break
            time.sleep(0.25)
        cc = open(os.path.join(run, "clients.conf")).read() if os.path.exists(os.path.join(run, "clients.conf")) else ""
        check("agent: clients.conf with the NAS secret from the secrets dir", "client ap01-hq" in cc and '"testing123"' in cc, cc)
        sp = os.path.join(run, "server.pem")
        txt = P.ossl("x509", "-noout", "-text", "-subject", "-nameopt", "RFC2253", "-in", sp).decode() if os.path.exists(sp) else ""
        check("agent: server certificate (serverAuth, CN = server name)", "TLS Web Server Authentication" in txt and "CN=radius.test" in txt
              and "TLS Web Client Authentication" not in txt, txt[-400:])
        check("agent: server key stays in the pod", not os.path.exists(os.path.join(repo, "pki", "certs", "server.key"))
              and oct(os.stat(os.path.join(state, "server.key")).st_mode & 0o777) == "0o600")
        st, recs, _ = call("GET", "/papi/pki")
        check("server certificates stay off the Certificates page", all(c.get("kind") != "server" for c in recs["certs"]), recs["certs"])
        rec_files = [n for n in os.listdir(os.path.join(repo, "pki", "certs")) if n.endswith(".yaml")]
        srv_rec = []
        for n in rec_files:
            with open(os.path.join(repo, "pki", "certs", n)) as f:
                r = yaml.safe_load(f) or {}
            if r.get("kind") == "server":
                srv_rec.append(r)
        check("server certificate recorded (renewable on the RADIUS node)", len(srv_rec) == 1 and srv_rec[0]["agent"] == "radius-0", srv_rec)
        st, _, _ = call("POST", "/papi/sd/radius/server-cert", {"csr": "x"}, headers={"Authorization": "Bearer nope"})
        check("server-cert needs the token", st == 401)

        def authz(serial, ssid="", nas="ap01-hq"):
            req = urllib.request.Request(f"http://127.0.0.1:{AGENT_PORT}/authz", method="POST", headers={"Content-Type": "application/json"},
                                         data=json.dumps({"TLS-Client-Cert-Serial": {"type": "string", "value": [serial]},
                                                          "ICC-NAS": {"type": "string", "value": [nas]},
                                                          "Called-Station-Id": {"type": "string", "value": ["AA-BB-CC-DD-EE-FF:" + ssid]}}).encode())
            return json.loads(urllib.request.urlopen(req, timeout=5).read())
        r = authz(certs["pve01-hq"][2].upper())
        check("agent: accept with VLAN", r.get("request:ICC-Decision") == "accept" and r.get("reply:Tunnel-Private-Group-Id") == "20"
              and r.get("reply:Filter-Id") == "srv-acl", r)
        check("agent: revoked -> reject", authz(certs["dc01-hq"][2])["request:ICC-Decision"] == "reject")
        try:
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{AGENT_PORT + 10}/authz", method="POST", data=b"{}"), timeout=5)
            check("metrics port does not answer decisions", False)
        except urllib.error.HTTPError as ex:
            check("metrics port does not answer decisions", ex.code == 404)
        m = urllib.request.urlopen(f"http://127.0.0.1:{AGENT_PORT + 10}/metrics", timeout=5).read().decode()
        check("agent metrics", 'icc_radius_logins_total{agent="radius-0",decision="accept"} 1' in m, m)

        # real EAP-TLS through FreeRADIUS
        have = shutil.which("freeradius") or shutil.which("radiusd")
        if have and shutil.which("eapol_test"):
            rad = os.path.join(ROOT, "charts", "infra-command-center", "files", "radius")
            renv = dict(os.environ, ICC_RADIUS_RUN_DIR=run, ICC_RADIUS_AGENT_URL=f"http://127.0.0.1:{AGENT_PORT}", ICC_RADIUS_AUTH_PORT=str(AUTH_PORT),
                        ICC_RADIUS_ACCT_PORT=str(AUTH_PORT + 1), ICC_RADIUS_RADDB=rad)
            chk = subprocess.run([have, "-d", rad, "-C"], env=renv, capture_output=True, text=True)
            check("radiusd -C accepts the config", chk.returncode == 0, chk.stdout[-1500:] + chk.stderr[-500:])
            fr = subprocess.Popen(["sh", os.path.join(rad, "run.sh")], env=renv, stdout=open(os.path.join(tmp, "radiusd.log"), "w"), stderr=subprocess.STDOUT)
            procs.append(fr)
            time.sleep(3)
            ca = os.path.join(d, "ca.crt")
            ok, out = eapol(tmp, "pve01", *certs["pve01-hq"][:2], ca)
            check("EAP-TLS: pve01-hq accepted", ok, out[-1500:] + open(os.path.join(tmp, "radiusd.log")).read()[-2500:])
            acc = out.split("Access-Accept")[-1] if "Access-Accept" in out else ""
            check("EAP-TLS: VLAN 20, Filter-Id, Session-Timeout in Access-Accept", "Attribute 64 (Tunnel-Type)" in acc and "3230" in acc.split("Attribute 81")[1][:120]
                  and "Attribute 11 " in acc and "7200" in acc.split("Attribute 27")[1][:80], acc[:2500])
            ok, out = eapol(tmp, "pve03", *certs["pve03-hq"][:2], ca)
            check("EAP-TLS: device VLAN override 33", ok and "3333" in out.split("Access-Accept")[-1].split("Attribute 81")[1][:120], out[-1500:])
            check("EAP-TLS: device switched off -> reject", not eapol(tmp, "pve02", *certs["pve02-hq"][:2], ca)[0])
            check("EAP-TLS: reject rule (NAS type) -> reject", not eapol(tmp, "nas01", *certs["nas01-hq"][:2], ca)[0])
            check("EAP-TLS: revoked certificate -> reject", not eapol(tmp, "dc01", *certs["dc01-hq"][:2], ca)[0])
            # a certificate from another CA never reaches the policy
            P.ossl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "rogue.key", "-out", "rogue.crt", "-days", "2", "-subj", "/CN=rogue", cwd=tmp)
            check("EAP-TLS: untrusted CA -> reject", not eapol(tmp, "rogue", os.path.join(tmp, "rogue.crt"), os.path.join(tmp, "rogue.key"), ca)[0])
            # policy change without a FreeRADIUS restart: switch pve01 off, wait for the agent's next poll
            call("POST", "/papi/radius/device", {"device": "pve01-hq", "enabled": False})
            time.sleep(7)
            check("EAP-TLS: policy change applies without restart", not eapol(tmp, "pve01b", *certs["pve01-hq"][:2], ca)[0])
            time.sleep(6)
            st, v, _ = call("GET", "/papi/radius")
            evs = v.get("events") or []
            check("login events reach ICC", any(e.get("device") == "pve01-hq" and e["decision"] == "accept" and e.get("vlan") == "20" for e in evs)
                  and any(e.get("device") == "dc01-hq" and "revoked" in e["reason"].lower() for e in evs)
                  and any(e["decision"] == "reject" and not e.get("device") for e in evs), evs[:8])
            check("agent health in ICC", any(a["name"] == "radius-0" and a["online"] and a["current"] for a in v.get("agents") or []), v.get("agents"))
            st, v, _ = call("GET", "/papi/radius?device=pve01-hq")
            check("device view: last logins + settings", st == 200 and v["events"] and v["device"]["settings"]["enabled"] is False, (st, v.get("device")))
            st, v, _ = call("GET", "/papi/radius?device=ap01-hq")
            check("device view: NAS card", st == 200 and v["nas"]["ip"] == "127.0.0.1" and v["nasEvents"], (st, v.get("nas")))
        elif os.environ.get("ICC_RADIUS_TEST_REQUIRE") == "1":
            check("freeradius + eapol_test installed", False)
        else:
            print("skip EAP-TLS logins: freeradius or eapol_test not installed")
    finally:
        for p in reversed(procs):
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
        srv.shutdown()
    print("all checks passed" if not P.FAILS else f"{len(P.FAILS)} check(s) FAILED: {', '.join(P.FAILS)}")
    sys.exit(1 if P.FAILS else 0)


if __name__ == "__main__":
    main()
