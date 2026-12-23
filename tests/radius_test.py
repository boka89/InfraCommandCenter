#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""RADIUS test: policy decisions, ICC's RADIUS API and bundle, the agent, and (when installed) real EAP-TLS logins
through FreeRADIUS with eapol_test.

Uses the fake step-ca from pki_test.py. The FreeRADIUS part needs `freeradius` (with rlm_rest) and `eapol_test`
(Debian/Ubuntu: apt install freeradius freeradius-rest eapoltest); without them it is skipped, unless
ICC_RADIUS_TEST_REQUIRE=1 (CI).

    python3 tests/radius_test.py
"""
import http.server, json, os, shutil, socket, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "api"))
import yaml  # noqa: E402
import pki_test as P  # noqa: E402
import icc_radius_policy as pol  # noqa: E402
import icc_radius  # noqa: E402
import icc_radius_agent  # noqa: E402

ROOT = P.ROOT
PORT, CA_PORT = P.PORT, P.CA_PORT
AGENT_PORT, AUTH_PORT = 18195, 18196
TOKEN = "radius-test-token-0123456789"
PSK = "Staff-Phones-2026!"
check = P.check


def unit():
    A = "2999-01-01T00:00:00Z"
    b = {"defaults": {"staleCrl": "reject"},
         "profiles": [{"id": "corp", "name": "Corp", "action": "accept", "vlan": 20, "filterId": "corp-acl", "sessionTimeout": 3600},
                      {"id": "guest", "name": "Guest", "action": "accept", "vlan": 50},
                      {"id": "cams", "name": "No cameras", "action": "reject"},
                      {"id": "iot", "name": "IoT", "action": "accept", "vlan": 40},
                      {"id": "staff-psk", "name": "Staff iPSK", "action": "accept", "vlan": 60, "psk": True},
                      {"id": "nopsk", "name": "PSK missing", "action": "accept", "psk": True}],
         "policySets": [
             {"id": "psk", "name": "iPSK Wi-Fi", "match": {"ssids": ["Staff-PSK"]}, "methods": ["mab"], "unknownMac": "reject",
              "rules": [{"id": "phones", "match": {"identityGroups": ["phones"]}, "profile": "staff-psk"},
                        {"id": "broken", "match": {"identityGroups": ["broken"]}, "profile": "nopsk"}], "default": "deny"},
             {"id": "guest", "name": "Guest", "match": {"ssids": ["Guest"]}, "methods": ["mab"], "unknownMac": "continue",
              "rules": [{"id": "unknown", "match": {"identityGroups": ["unknown"]}, "profile": "guest"}], "default": "deny"},
             {"id": "off", "name": "Off", "enabled": False, "match": {}, "methods": ["eap-tls", "mab"], "rules": [], "default": "permit"},
             {"id": "default", "name": "Default", "match": {}, "methods": ["eap-tls", "mab"],
              "rules": [{"id": "cams", "match": {"types": ["camera"]}, "profile": "cams"},
                        {"id": "corp", "name": "Corp Wi-Fi", "match": {"ssids": ["Corp"], "sites": ["hq"], "methods": ["eap-tls"]}, "profile": "corp"},
                        {"id": "off", "enabled": False, "match": {}, "profile": "permit"},
                        {"id": "iot", "match": {"identityGroups": ["iot"]}, "profile": "iot"},
                        {"id": "core", "match": {"nasGroups": ["core"]}, "profile": "guest"},
                        {"id": "any-eap", "match": {"methods": ["eap-tls"]}, "profile": "guest"}], "default": "deny"}],
         "nas": [{"device": "sw1", "groups": ["core-hq", "core"]}, {"device": "ap1", "groups": []}],
         "devices": {"pc1": {"type": "physical", "site": "hq"}, "cam1": {"type": "camera", "site": "hq"},
                     "pc2": {"type": "physical", "site": "hq", "enabled": False}, "pc3": {"type": "vm", "site": "br", "profile": "corp", "vlan": 30},
                     "printer": {"type": "endpoint", "identityGroups": ["printers", "iot"], "mac": "3c:22:fb:00:00:01"},
                     "phone": {"type": "endpoint", "identityGroups": ["phones"], "mac": "3c:22:fb:00:00:02"},
                     "odd": {"type": "endpoint", "identityGroups": ["broken"], "mac": "3c:22:fb:00:00:03"}},
         "macs": {"3c:22:fb:00:00:01": "printer", "3c:22:fb:00:00:02": "phone", "3c:22:fb:00:00:03": "odd"},
         "psk": {"staff-psk": "Staff-Phones-2026"},
         "certs": {"0a": {"device": "pc1", "status": "active", "notAfter": A}, "0b": {"device": "cam1", "status": "active", "notAfter": A},
                   "0c": {"device": "pc2", "status": "active", "notAfter": A}, "0d": {"device": "pc3", "status": "active", "notAfter": A},
                   "0e": {"device": "pc1", "status": "revoked", "notAfter": A}, "0f": {"device": "pc1", "status": "active", "notAfter": "2000-01-01T00:00:00Z"},
                   "10": {"device": "gone", "status": "active", "notAfter": A}, "11": {"device": "", "kind": "server", "status": "active", "notAfter": A},
                   "12": {"device": "pc1", "status": "active", "notAfter": A}},
         "crl": {"nextUpdate": A, "serials": ["12"]}}

    def d(serial, ssid="", nas="", **kw):
        return pol.decide(dict(b, **kw), {"serial": serial, "ssid": ssid, "nas": nas})

    def mab(mac, ssid="", nas="", user=None):
        return pol.decide(b, {"mac": mac, "user": mac if user is None else user, "ssid": ssid, "nas": nas})
    r = d("0A", "Corp")
    check("unit: first matching rule, reply attributes", r["decision"] == "accept" and r["policySet"] == "default" and r["rule"] == "corp"
          and r["profile"] == "corp" and r["method"] == "eap-tls"
          and r["reply"] == {"Tunnel-Type": "VLAN", "Tunnel-Medium-Type": "IEEE-802", "Tunnel-Private-Group-Id": "20", "Filter-Id": "corp-acl",
                             "Session-Timeout": "3600"}, r)
    check("unit: serial spellings", d("0x00:0a", "Corp")["decision"] == "accept" and pol.norm_serial("ABC") == "0abc")
    check("unit: disabled rule skipped", d("0a", "Other")["rule"] == "any-eap" and d("0a", "Other")["reply"]["Tunnel-Private-Group-Id"] == "50")
    check("unit: reject profile", d("0b", "Corp")["decision"] == "reject" and d("0b")["rule"] == "cams")
    check("unit: device switched off", d("0c", "Corp")["decision"] == "reject" and "off" in d("0c")["reason"])
    r = d("0d", "")
    check("unit: device pinned profile + VLAN override", r["decision"] == "accept" and r["profile"] == "corp" and r["reply"]["Tunnel-Private-Group-Id"] == "30", r)
    check("unit: revoked record", "revoked" in d("0e", "Corp")["reason"])
    check("unit: revoked in CRL", "CRL" in d("12", "Corp")["reason"])
    check("unit: expired", "expired" in d("0f", "Corp")["reason"])
    check("unit: device gone", d("10")["decision"] == "reject" and "no longer" in d("10")["reason"])
    check("unit: server cert can't log in", "server" in d("11")["reason"])
    check("unit: unknown cert", "Unknown" in d("99")["reason"] and "certificate" in pol.decide(b, {"method": "eap-tls"})["reason"].lower())
    check("unit: stale CRL rejects", "CRL expired" in d("0a", "Corp", crl={"nextUpdate": "2001-01-01T00:00:00Z"})["reason"])
    check("unit: stale CRL accepted when configured", d("0a", "Corp", crl={"nextUpdate": "2001-01-01T00:00:00Z"},
                                                        defaults={"staleCrl": "accept"})["decision"] == "accept")
    check("unit: SSID from Called-Station-Id", pol.ssid_of("AA-BB-CC-DD-EE-FF:Corp WiFi") == "Corp WiFi" and pol.ssid_of("aabbccddeeff") == "")
    check("unit: MAC spellings", pol.norm_mac("3C-22-FB-00-00-01") == pol.norm_mac("3c22.fb00.0001") == pol.norm_mac("3c22fb000001")
          == "3c:22:fb:00:00:01" and pol.norm_mac("printer") == "" and pol.norm_mac("3c:22:fb:00:00") == "")
    r = mab("3C-22-FB-00-00-01")
    check("unit: MAB, identity group via parent group", r["decision"] == "accept" and r["method"] == "mab" and r["device"] == "printer"
          and r["rule"] == "iot" and r["reply"]["Tunnel-Private-Group-Id"] == "40", r)
    check("unit: MAB needs user name = MAC", mab("3c:22:fb:00:00:01", user="bob")["decision"] == "reject")
    icc_radius_agent.notice("Error: Ignoring request to auth address * port 1812 bound to server default from unknown client 10.0.0.9 port 4 proto udp", 1000)
    check("unit: repeated notices are sent once in 5 minutes", icc_radius_agent.notice("from unknown client 10.0.0.9 port 5 proto udp", 1200) is None
          and icc_radius_agent.notice("from unknown client 10.0.0.9 port 6 proto udp", 1400) and not icc_radius_agent.notice("Info: Ready to process requests"))
    check("unit: MAB unknown MAC rejected", "unknown MAC" in mab("3c:22:fb:00:00:99")["reason"])
    r = mab("3c:22:fb:00:00:99", "Guest")
    check("unit: unknown MAC continues in a set that allows it", r["decision"] == "accept" and r["policySet"] == "guest" and r["rule"] == "unknown", r)
    r = mab("3c:22:fb:00:00:02", "Staff-PSK")
    check("unit: iPSK in the Access-Accept", r["decision"] == "accept" and r["profile"] == "staff-psk"
          and r["reply"]["Cisco-AVPair"] == ["psk-mode=ascii", "psk=Staff-Phones-2026"] and r["reply"]["Tunnel-Password"] == "Staff-Phones-2026"
          and r["reply"]["Aruba-MPSK-Passphrase"] == "Staff-Phones-2026" and r["reply"]["Tunnel-Private-Group-Id"] == "60", r)
    check("unit: profile with a missing PSK rejects", "PSK" in mab("3c:22:fb:00:00:03", "Staff-PSK")["reason"])
    check("unit: method not allowed by the set", "does not allow EAP-TLS" in d("0a", "Staff-PSK")["reason"])
    check("unit: set default result", mab("3c:22:fb:00:00:02")["decision"] == "reject" and mab("3c:22:fb:00:00:02")["rule"] == "default")
    r = mab("3c:22:fb:00:00:02", nas="sw1")
    check("unit: network device group of the NAS (parent group)", r["decision"] == "accept" and r["rule"] == "core", r)
    check("unit: no policy set", "No policy set" in pol.decide(dict(b, policySets=[]), {"serial": "0a"})["reason"])
    # radius.yaml written before policy sets keeps working
    old = {"defaults": {"unmatched": "accept"}, "policies": [{"id": "srv", "name": "Servers", "match": {"types": ["physical"]}, "action": "accept", "vlan": 7}]}
    n = icc_radius.normalize(old)
    check("unit: old radius.yaml -> Default policy set (EAP-TLS only)", n["policySets"][0]["methods"] == ["eap-tls"] and n["policySets"][0]["default"] == "permit"
          and n["policySets"][0]["rules"][0] == {"id": "srv", "name": "Servers", "enabled": True, "match": {"types": ["physical"]}, "profile": "srv"}
          and n["profiles"][0]["vlan"] == 7, n)
    check("unit: old device rule pin -> profile pin", icc_radius.normalize_devices({"devices": {"x": {"policy": "srv"}}})["devices"]["x"] == {"profile": "srv"})


def radclient(port, attrs, secret="testing123"):
    body = "\n".join(f'{k} = "{v}"' for k, v in attrs.items()) + "\n"
    r = subprocess.run(["radclient", "-x", "-r", "1", "-t", "4", f"127.0.0.1:{port}", "auth", secret], input=body, capture_output=True, text=True)
    return "Access-Accept" in r.stdout, r.stdout + r.stderr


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
        check("save NAS clients (the view shows no secret key)", st == 200 and v["nasClients"] == [{"device": "ap01-hq", "ip": "127.0.0.1", "secretSet": False}], (st, v))
        profiles = [{"id": "nas-deny", "name": "No NAS boxes", "action": "reject"},
                    {"id": "srv", "name": "Servers", "action": "accept", "vlan": 20, "filterId": "srv-acl", "sessionTimeout": 7200},
                    {"id": "iot", "name": "IoT VLAN", "action": "accept", "vlan": 40},
                    {"id": "staff-psk", "name": "Staff iPSK", "action": "accept", "vlan": 50, "psk": True, "pskValue": PSK}]
        st, e, _ = call("POST", "/papi/radius/save", {"section": "profiles", "value": [{"id": "Bad Id"}]})
        check("profile id validated", st == 400, (st, e))
        st, e, _ = call("POST", "/papi/radius/save", {"section": "profiles", "value": [dict(profiles[3], pskValue="short")]})
        check("PSK length validated", st == 400 and "PSK" in e["error"], (st, e))
        st, v, _ = call("POST", "/papi/radius/save", {"section": "profiles", "value": profiles})
        check("save authorization profiles", st == 200 and [p["id"] for p in v["profiles"]] == ["permit", "deny", "nas-deny", "srv", "iot", "staff-psk"]
              and v["profiles"][-1]["pskSet"] is True and PSK not in json.dumps(v), (st, v))
        sets = [{"id": "ipsk", "name": "Staff iPSK Wi-Fi", "match": {"ssids": ["Staff-PSK"]}, "methods": ["mab"],
                 "rules": [{"id": "phones", "name": "Phones", "match": {"identityGroups": ["phones"]}, "profile": "staff-psk"}], "default": "deny"},
                {"id": "default", "name": "Default", "match": {}, "methods": ["eap-tls", "mab"],
                 "rules": [{"id": "nas-reject", "name": "NAS boxes", "match": {"types": ["nas"]}, "profile": "nas-deny"},
                           {"id": "servers", "name": "Servers", "match": {"types": ["physical"], "sites": ["hq"]}, "profile": "srv"},
                           {"id": "iot", "name": "IoT", "match": {"identityGroups": ["iot"], "methods": ["mab"]}, "profile": "iot"}],
                 "default": "deny"}]
        st, e, _ = call("POST", "/papi/radius/save", {"section": "policySets", "value": [dict(sets[1], rules=[dict(sets[1]["rules"][0], profile="nope")])]})
        check("rule result must be a profile", st == 400, (st, e))
        st, v, _ = call("POST", "/papi/radius/save", {"section": "policySets", "value": sets})
        check("save policy sets", st == 200 and [x["id"] for x in v["policySets"]] == ["ipsk", "default"]
              and [r["id"] for r in v["policySets"][1]["rules"]] == ["nas-reject", "servers", "iot"], (st, v))
        st, v, _ = call("POST", "/papi/radius/save", {"section": "defaults", "value": {"staleCrl": "reject"}})
        check("save defaults", st == 200 and v["defaults"]["staleCrl"] == "reject", (st, v))
        st, v, _ = call("POST", "/papi/radius/device", {"device": "pve02-hq", "enabled": False})
        check("device switched off", st == 200 and v["device"]["settings"]["enabled"] is False, (st, v))
        st, v, _ = call("POST", "/papi/radius/device", {"device": "pve03-hq", "profile": "srv", "vlan": 33})
        check("device profile + VLAN", st == 200 and v["device"]["settings"] == {"enabled": True, "profile": "srv", "vlan": 33}, (st, v))
        st, e, _ = call("POST", "/papi/radius/device", {"device": "pve03-hq", "profile": "nope"})
        check("device profile must exist", st == 400, (st, e))
        st, e, _ = call("POST", "/papi/radius/save", {"section": "profiles", "value": profiles[:1] + profiles[2:]})
        check("profile in use cannot be deleted", st == 400 and "pve03-hq" in e["error"] or "Servers" in e["error"], (st, e))
        st, t, _ = call("POST", "/papi/radius/test", {"device": "pve01-hq", "nas": "ap01-hq"})
        check("which rule matches", st == 200 and t["decision"] == "accept" and t["rule"] == "servers" and t["policySet"] == "default", (st, t))
        st, t, _ = call("POST", "/papi/radius/test", {"device": "nas01-hq"})
        check("which rule matches (reject)", st == 200 and t["decision"] == "reject" and t["rule"] == "nas-reject", (st, t))

        # MAB endpoints in identity groups (no onboarding link)
        st, v, _ = call("POST", "/papi/endpoints/groups", {"groups": [{"id": "iot", "name": "IoT"}, {"id": "printers", "name": "Printers", "parent": "iot"},
                                                                       {"id": "phones", "name": "Staff phones"}], "assign": {}})
        check("identity groups", st == 200 and len(v["groups"]) == 3, (st, v))
        st, e, _ = call("POST", "/papi/endpoints/create", {"mode": "mab", "mac": "not-a-mac"})
        check("MAB endpoint: MAC validated", st == 400, (st, e))
        st, r, _ = call("POST", "/papi/endpoints/create", {"mode": "mab", "mac": "3C-22-FB-00-00-01", "name": "Printer 1", "platform": "iot", "group": "printers"})
        check("MAB endpoint added without a link", st == 200 and r["endpoint"]["mac"] == "3c:22:fb:00:00:01" and "link" not in r
              and r["endpoint"]["status"] == "mab", (st, r))
        st, r, _ = call("POST", "/papi/endpoints/create", {"mode": "mab", "mac": "3c22.fb00.0002", "group": "phones"})
        check("MAB endpoint named after its MAC", st == 200 and r["endpoint"]["name"] == "3c:22:fb:00:00:02", (st, r))
        phone = r["endpoint"]["id"]
        st, e, _ = call("POST", "/papi/endpoints/create", {"mode": "mab", "mac": "3c:22:fb:00:00:01"})
        check("MAC addresses are unique", st == 400 and "printer-1" in e["error"], (st, e))
        st, v, _ = call("POST", "/papi/endpoints/update", {"id": phone, "name": "Anna's phone", "owner": "anna"})
        check("endpoint edit", st == 200 and any(x["id"] == phone and x["name"] == "Anna's phone" and x["mac"] == "3c:22:fb:00:00:02" for x in v["view"]["endpoints"]), (st, v))
        st, t, _ = call("POST", "/papi/radius/test", {"method": "mab", "mac": "3c:22:fb:00:00:01"})
        check("MAB test: printer via IoT parent group", st == 200 and t["decision"] == "accept" and t["rule"] == "iot"
              and t["reply"]["Tunnel-Private-Group-Id"] == "40", (st, t))
        st, t, _ = call("POST", "/papi/radius/test", {"method": "mab", "mac": "3c:22:fb:00:00:02", "ssid": "Staff-PSK"})
        check("iPSK test (PSK masked)", st == 200 and t["decision"] == "accept" and t["profile"] == "staff-psk" and PSK not in json.dumps(t)
              and "psk-mode=ascii" in t["reply"]["Cisco-AVPair"], (st, t))
        st, t, _ = call("POST", "/papi/radius/test", {"method": "mab", "mac": "3c:22:fb:00:00:77"})
        check("MAB test: unknown MAC", st == 200 and t["decision"] == "reject" and "unknown MAC" in t["reason"], (st, t))
        st, k, _ = call("POST", "/papi/radius/psk", {"profile": "staff-psk"})
        check("PSK readable by PKI admins", st == 200 and k["psk"] == PSK, (st, k))
        repo = os.path.join(data, "repo")
        y = open(os.path.join(repo, "radius.yaml")).read()
        log = subprocess.run(["git", "log", "-8", "--format=%s"], cwd=repo, capture_output=True, text=True).stdout
        check("radius.yaml committed, no secret values", "ap01-hq" in y and "testing123" not in y and PSK not in y and "policySets" in y
              and "radius: saved 2 policy set(s) with 4 rule(s)" in log, log)
        psk_file = os.path.join(data, "radius-psk.json")
        check("PSK kept on the data volume (0600)", json.load(open(psk_file)) == {"staff-psk": PSK} and oct(os.stat(psk_file).st_mode & 0o777) == "0o600")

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
        check("bundle", st == 200 and bnd["version"] == 1 and bnd["schema"] == 2 and bnd["serverName"] == "radius.test" and len(bnd["certs"]) == 5
              and bnd["devices"]["pve02-hq"]["enabled"] is False and bnd["nas"][0]["secret"] == "ap01-hq" and "secret" not in json.dumps(bnd["defaults"]), bnd)
        check("bundle: MACs, identity groups, PSK", bnd["macs"].get("3c:22:fb:00:00:01") == "printer-1"
              and bnd["devices"]["printer-1"]["identityGroups"] == ["printers", "iot"] and bnd["psk"] == {"staff-psk": PSK}, {k: bnd.get(k) for k in ("macs", "psk")})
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
        req = urllib.request.Request(f"http://127.0.0.1:{AGENT_PORT}/authz", method="POST", headers={"Content-Type": "application/json"},
                                     data=json.dumps({"User-Name": {"value": ["3c22fb000002"]}, "Calling-Station-Id": {"value": ["3C-22-FB-00-00-02"]},
                                                      "Called-Station-Id": {"value": ["AA-BB-CC-DD-EE-FF:Staff-PSK"]}, "ICC-NAS": {"value": ["ap01-hq"]}}).encode())
        r = json.loads(urllib.request.urlopen(req, timeout=5).read())
        check("agent: iPSK reply (Cisco-AVPair added twice)", r.get("request:ICC-Decision") == "accept"
              and r.get("reply:Cisco-AVPair") == {"op": "+=", "value": ["psk-mode=ascii", "psk=" + PSK]}, r)
        try:
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{AGENT_PORT + 10}/authz", method="POST", data=b"{}"), timeout=5)
            check("metrics port does not answer decisions", False)
        except urllib.error.HTTPError as ex:
            check("metrics port does not answer decisions", ex.code == 404)
        m = urllib.request.urlopen(f"http://127.0.0.1:{AGENT_PORT + 10}/metrics", timeout=5).read().decode()
        check("agent metrics", 'icc_radius_logins_total{agent="radius-0",decision="accept"} 2' in m, m)

        # NAS shared secrets typed in ICC (0.6.1): data volume, bundle, agent; the RADIUS servers list names the NAS without one
        NAS_PW = "Sw1tch-Shared-S3cret"
        st, ng, _ = call("GET", "/papi/netgroups")
        nas_in = [{"device": "ap01-hq", "ip": "127.0.0.1", "secret": "ap01-hq"}, {"device": "sw01-hq", "ip": "10.10.0.2", "sharedSecret": NAS_PW},
                  {"device": "fw01-hq", "ip": "10.10.0.1", "secret": "fw01-hq"}]
        st, e, _ = call("POST", "/papi/netgroups", {"groups": ng["groups"], "assign": ng["assign"], "overrides": ng["overrides"],
                                                   "nas": [dict(nas_in[1], sharedSecret="short")]})
        check("NAS secret: too short -> 400", st == 400, (st, e))
        st, ng2, _ = call("POST", "/papi/netgroups", {"groups": ng["groups"], "assign": ng["assign"], "overrides": ng["overrides"], "nas": nas_in})
        check("NAS secret: saved, the view only says it is set", st == 200 and NAS_PW not in json.dumps(ng2)
              and {n["device"]: n["secretSet"] for n in ng2["nas"]} == {"ap01-hq": False, "sw01-hq": True, "fw01-hq": False}, (st, ng2.get("nas")))
        y = open(os.path.join(repo, "radius.yaml")).read()
        nf = os.path.join(data, "radius-nas-secrets.json")
        check("NAS secret: not in Git, on the data volume (0600)", NAS_PW not in y and "sw01-hq" in y
              and json.load(open(nf)) == {"sw01-hq": NAS_PW} and oct(os.stat(nf).st_mode & 0o777) == "0o600", y)
        st, k, _ = call("POST", "/papi/netgroups/secret", {"device": "sw01-hq"})
        check("NAS secret: shown on request", st == 200 and k["secret"] == NAS_PW, (st, k))
        st, k, _ = call("POST", "/papi/netgroups/secret", {"device": "fw01-hq"})
        check("NAS secret: none stored -> 400", st == 400, (st, k))
        st, bnd, _ = call("GET", "/papi/sd/radius/bundle", headers=auth)
        check("NAS secret: in the bundle", {n["device"]: n.get("sharedSecret") for n in bnd["nas"]} == {"ap01-hq": None, "sw01-hq": NAS_PW, "fw01-hq": None}, bnd["nas"])
        for _ in range(60):
            cc = open(os.path.join(run, "clients.conf")).read()
            if "client sw01-hq" in cc:
                break
            time.sleep(0.5)
        check("agent: clients.conf with the secret typed in ICC", f'"{NAS_PW}"' in cc and '"testing123"' in cc and "client fw01-hq" not in cc, cc)
        miss = []
        for _ in range(40):
            st, v, _ = call("GET", "/papi/radius")
            miss = next((a.get("missingNas") for a in v.get("agents") or [] if a["name"] == "radius-0"), [])
            if miss:
                break
            time.sleep(0.5)
        check("RADIUS servers: names the NAS without a secret", miss == [{"device": "fw01-hq", "name": "FW01-HQ"}]
              and NAS_PW not in json.dumps(v) and all("secret" not in n for n in v["nasClients"]), (miss, v.get("nasClients")))

        # real EAP-TLS through FreeRADIUS
        have = shutil.which("freeradius") or shutil.which("radiusd")
        if have and shutil.which("eapol_test") and shutil.which("radclient"):
            rad = os.path.join(ROOT, "charts", "infra-command-center", "files", "radius")
            renv = dict(os.environ, ICC_RADIUS_RUN_DIR=run, ICC_RADIUS_AGENT_URL=f"http://127.0.0.1:{AGENT_PORT}", ICC_RADIUS_AUTH_PORT=str(AUTH_PORT),
                        ICC_RADIUS_ACCT_PORT=str(AUTH_PORT + 1), ICC_RADIUS_RADDB=rad)
            chk = subprocess.run([have, "-d", rad, "-C"], env=renv, capture_output=True, text=True)
            check("radiusd -C accepts the config", chk.returncode == 0, chk.stdout[-1500:] + chk.stderr[-500:])
            k8s = os.path.join(tmp, "raddb-k8s")  # as Kubernetes mounts the ConfigMap: a directory open to everyone
            shutil.copytree(rad, k8s); os.chmod(k8s, 0o777)
            renv.update(ICC_RADIUS_RADDB=k8s, ICC_RADIUS_PRIV_RADDB=os.path.join(tmp, "raddb-private"))
            fr = subprocess.Popen(["sh", os.path.join(k8s, "run.sh")], env=renv, stdout=open(os.path.join(tmp, "radiusd.log"), "w"), stderr=subprocess.STDOUT)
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
            # MAB and iPSK through FreeRADIUS (PAP and CHAP, the password is the MAC)
            ok, out = radclient(AUTH_PORT, {"User-Name": "3c-22-fb-00-00-01", "User-Password": "3c-22-fb-00-00-01", "Calling-Station-Id": "3C-22-FB-00-00-01",
                                            "Service-Type": "Call-Check", "NAS-Port-Type": "Ethernet"})
            check("MAB: printer accepted, IoT VLAN 40", ok and 'Tunnel-Private-Group-Id:0 = "40"' in out, out[-1500:] + open(os.path.join(tmp, "radiusd.log")).read()[-2000:])
            ok, out = radclient(AUTH_PORT, {"User-Name": "3c22fb000001", "CHAP-Password": "3c22fb000001", "Calling-Station-Id": "3c22fb000001"})
            check("MAB: CHAP works too", ok, out[-1200:])
            ok, out = radclient(AUTH_PORT, {"User-Name": "3c22fb000001", "User-Password": "guess", "Calling-Station-Id": "3c22fb000001"})
            check("MAB: password must be the MAC", not ok, out[-800:])
            ok, out = radclient(AUTH_PORT, {"User-Name": "3c22fb000099", "User-Password": "3c22fb000099", "Calling-Station-Id": "3c22fb000099"})
            check("MAB: unknown MAC rejected", not ok, out[-800:])
            ok, out = radclient(AUTH_PORT, {"User-Name": "alice", "User-Password": "alice", "Calling-Station-Id": "3c22fb000001"})
            check("PAP with a user name is not MAB -> reject", not ok, out[-800:])
            ok, out = radclient(AUTH_PORT, {"User-Name": "3c22fb000002", "User-Password": "3c22fb000002", "Calling-Station-Id": "3C-22-FB-00-00-02",
                                            "Called-Station-Id": "AA-BB-CC-DD-EE-FF:Staff-PSK"})
            check("iPSK: Access-Accept carries the PSK (Cisco, Aruba, Tunnel-Password) and VLAN 50",
                  ok and 'Cisco-AVPair = "psk-mode=ascii"' in out and f'Cisco-AVPair = "psk={PSK}"' in out and "Aruba-MPSK-Passphrase" in out
                  and "Tunnel-Password" in out and 'Tunnel-Private-Group-Id:0 = "50"' in out, out[-2000:] + open(os.path.join(tmp, "radiusd.log")).read()[-2000:])
            ok, out = radclient(AUTH_PORT, {"User-Name": "3c22fb000001", "User-Password": "3c22fb000001", "Calling-Station-Id": "3c22fb000001",
                                            "Called-Station-Id": "AA-BB-CC-DD-EE-FF:Staff-PSK"})
            check("iPSK: a MAC outside the identity group gets the set's default (deny)", not ok, out[-800:])
            # policy change without a FreeRADIUS restart: switch pve01 off, wait for the agent's next poll
            call("POST", "/papi/radius/device", {"device": "pve01-hq", "enabled": False})
            time.sleep(7)
            check("EAP-TLS: policy change applies without restart", not eapol(tmp, "pve01b", *certs["pve01-hq"][:2], ca)[0])
            st, t1, _ = call("POST", "/papi/radius/test", {"method": "eap-tls", "device": "dc01-hq"})
            st, t2, _ = call("POST", "/papi/radius/test", {"method": "eap-tls", "device": "pve01-hq"})
            check("rule test: says when the device has no valid certificate", t1.get("validCert") is False and t2.get("validCert") is True, (t1, t2))
            # requests FreeRADIUS drops before any policy (0.7.1: only in the container log): wrong secret, unknown NAS
            radclient(AUTH_PORT, {"User-Name": "x", "Calling-Station-Id": "3c22fb000001"}, "not-the-secret")
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
                u.bind(("127.0.0.9", 0))
                u.sendto(b"\x01\x07\x00\x17" + b"\x11" * 16 + b"\x01\x03x", ("127.0.0.1", AUTH_PORT))
            time.sleep(7)
            st, v, _ = call("GET", "/papi/radius")
            evs = v.get("events") or []
            check("a wrong shared secret shows up in ICC", any(e["reason"].startswith("Wrong shared secret") and e["nas"] == "ap01-hq" for e in evs), evs[:4])
            check("an unknown NAS shows up in ICC", any("127.0.0.9, which is not a NAS client" in e["reason"] for e in evs), evs[:4])
            check("login events reach ICC", any(e.get("device") == "pve01-hq" and e["decision"] == "accept" and e.get("vlan") == "20" for e in evs)
                  and any(e.get("device") == "dc01-hq" and "revoked" in e["reason"].lower() for e in evs)
                  and any(e["decision"] == "reject" and not e.get("device") for e in evs), evs[:8])
            check("agent health in ICC", any(a["name"] == "radius-0" and a["online"] and a["current"] for a in v.get("agents") or []), v.get("agents"))
            st, v, _ = call("GET", "/papi/radius?device=pve01-hq")
            check("device view: last logins + settings", st == 200 and v["events"] and v["device"]["settings"]["enabled"] is False, (st, v.get("device")))
            st, v, _ = call("GET", "/papi/radius?device=ap01-hq")
            check("device view: NAS card", st == 200 and v["nas"]["ip"] == "127.0.0.1" and v["nasEvents"], (st, v.get("nas")))
            # a new shared secret reaches the running FreeRADIUS (0.7.0: only after a pod restart)
            st, ng, _ = call("GET", "/papi/netgroups")
            st, v, _ = call("POST", "/papi/netgroups", {"groups": ng["groups"], "assign": ng["assign"], "overrides": ng["overrides"],
                                                        "nas": [dict(nas_in[0], sharedSecret="a-new-secret-42")] + nas_in[1:]})
            mab, ok = {"User-Name": "3c-22-fb-00-00-01", "User-Password": "3c-22-fb-00-00-01", "Calling-Station-Id": "3C-22-FB-00-00-01"}, False
            for _ in range(8):
                ok, out = radclient(AUTH_PORT, mab, "a-new-secret-42")
                if ok:
                    break
                time.sleep(1)
            check("a new NAS secret is loaded without a restart", st == 200 and ok, out[-600:] + open(os.path.join(tmp, "radiusd.log")).read()[-1500:])
        elif os.environ.get("ICC_RADIUS_TEST_REQUIRE") == "1":
            check("freeradius + eapol_test + radclient installed", False)
        else:
            print("skip EAP-TLS / MAB logins: freeradius, eapol_test or radclient not installed")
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
