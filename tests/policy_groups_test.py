#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Policy test: the group hierarchy for endpoints and network devices, the signing templates and free CSR signing.

Runs ICC against the fake step-ca from pki_test.py and a seeded example config repo.

    python3 tests/policy_groups_test.py
"""
import base64, http.cookiejar, http.server, json, os, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pki_test as P  # noqa: E402  (FakeCA, ossl, check, FAILS, B, PORT, CA_PORT)

ROOT = P.ROOT
B = P.B


def csr_and_key(cn, cwd, san=None):
    san = san or f"DNS:{cn}"
    ext = f"subjectAltName={san}"
    P.ossl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", "k.pem", "-out", "r.csr", "-subj", f"/CN={cn}",
           "-addext", ext, cwd=cwd)
    return open(os.path.join(cwd, "r.csr")).read()


def main():
    # pki_test.main() would run the PKI checks and sys.exit; we only reuse its harness (FakeCA, ossl, check)
    tmp = tempfile.mkdtemp(prefix="icc-policy-")
    d = os.path.join(tmp, "ca"); os.makedirs(d)
    P.ossl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.crt", "-days", "30", "-subj", "/CN=Test CA", cwd=d)
    open(f"{d}/index.txt", "w").close(); open(f"{d}/crlnumber", "w").write("01\n")
    open(f"{d}/ca.cnf", "w").write("[ca]\ndefault_ca=c\n[c]\ndatabase=index.txt\ncrlnumber=crlnumber\ncertificate=ca.crt\nprivate_key=ca.key\n"
                                   "default_md=sha256\ndefault_crl_days=7\n")
    P.ossl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", "prov.key", cwd=d)
    P.ossl("ec", "-in", "prov.key", "-pubout", "-out", "prov.pub", cwd=d)
    P.FakeCA.d = d
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", P.CA_PORT), P.FakeCA)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    data = os.path.join(tmp, "data")
    env = dict(os.environ, ICC_DATA_DIR=data, ICC_SEED_DIR=os.path.join(ROOT, "example", "config"), ICC_API_PORT=str(P.PORT), ICC_COOKIE_SECURE="false",
               ICC_ADMIN_USER="admin", ICC_ADMIN_PASSWORD="pki-test-pw", ICC_AUTH_PROVIDERS="local", ICC_PUBLIC_URL="https://icc.example.com",
               ICC_PKI_URL=f"http://127.0.0.1:{P.CA_PORT}", ICC_PKI_PROVISIONER_KID="test-kid", ICC_PKI_PROVISIONER_KEY_FILE=f"{d}/prov.key")
    api = subprocess.Popen([sys.executable, os.path.join(ROOT, "app", "api", "icc_api.py")], env=env)
    jar = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def call(method, path, body=None):
        req = urllib.request.Request(B + path, method=method, headers={"Content-Type": "application/json", "X-ICC": "1"},
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with op.open(req, timeout=30) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")

    try:
        for _ in range(80):
            try:
                if call("GET", "/papi/health")[0] == 200:
                    break
            except Exception:  # noqa: BLE001
                time.sleep(0.25)
        call("POST", "/papi/login", {"user": "admin", "password": "pki-test-pw"})

        # ---- network device groups
        st, v = call("GET", "/papi/netgroups")
        check1 = st == 200 and v["canManage"] and isinstance(v["devices"], list)
        P.check("netgroups: view with inventory network devices", check1 and len(v["devices"]) > 0, (st, len(v.get("devices", []))))
        st, r = call("POST", "/papi/netgroups", {"groups": [{"id": "campus", "name": "Campus", "parent": ""},
                                                            {"id": "campus-wifi", "name": "Wi-Fi", "parent": "campus"}],
                                                 "assign": {v["devices"][0]["id"]: "campus-wifi"}})
        P.check("netgroups: save a nested tree + assignment", st == 200 and r["groups"][1]["parent"] == "campus", (st, r))
        st, v = call("GET", "/papi/netgroups")
        P.check("netgroups: saved to the config repo", st == 200 and any(g["id"] == "campus-wifi" for g in v["groups"])
                and any(a == "campus-wifi" for a in v["assign"].values()), (st, v.get("assign")))
        st, e = call("POST", "/papi/netgroups", {"groups": [{"id": "a", "name": "A", "parent": "b"}, {"id": "b", "name": "B", "parent": "a"}]})
        P.check("netgroups: loop -> 400", st == 400, (st, e))
        st, e = call("POST", "/papi/netgroups", {"groups": [{"id": "a", "name": "A", "parent": "ghost"}]})
        P.check("netgroups: unknown parent -> 400", st == 400, (st, e))

        # ---- netgroups v2: overrides + NAS clients
        st, v = call("POST", "/papi/netgroups", {"groups": [{"id": "campus", "name": "Campus", "parent": ""}],
                                                 "assign": {}, "overrides": {}, "nas": []})
        P.check("netgroups: v2 save (no nas changes)", st == 200, (st,))
        st, r = call("POST", "/papi/netgroups", {"groups": [{"id": "campus", "name": "Campus", "parent": ""}],
                                                 "assign": {}, "overrides": {}, "nas": [{"device": "ghost-sw", "ip": "10.0.0.0/24", "secret": "x"}]})
        P.check("netgroups: NAS client must be an inventory device -> 400", st == 400, (st, r))
        with open(os.path.join(data, "repo", "netgroups.yaml")) as f:
            P.check("netgroups: overrides persisted", "overrides:" in f.read(), "netgroups.yaml")

        # ---- signing templates
        st, v = call("GET", "/papi/pki")
        P.check("pki view carries the templates", st == 200 and len(v["templates"]["preset"]) == 3 and v["templates"]["custom"] == [], (st,))
        st, r = call("POST", "/papi/pki/templates", {"value": [{"id": "guest-30d", "name": "Guest", "days": 30, "cn": "guest", "sans": ["dns:guest.acme.lan"]}]})
        P.check("templates: save a custom one", st == 200 and r["custom"][0]["id"] == "guest-30d", (st, r))
        st, e = call("POST", "/papi/pki/templates", {"value": [{"id": "x", "name": "X", "days": 30}, {"id": "x", "name": "X2", "days": 30}]})
        P.check("templates: duplicate id -> 400", st == 400, (st, e))
        st, e = call("POST", "/papi/pki/templates", {"value": [{"id": "y", "name": "Y", "days": 30, "sans": ["plain-host"]}]})
        P.check("templates: SAN without prefix -> 400", st == 400, (st, e))

        # ---- free CSR signing (no device), template applied
        csr = csr_and_key("anna-laptop", tmp, "DNS:anna-laptop.acme.lan")
        st, r = call("POST", "/papi/pki/issue", {"mode": "csr", "csr": csr, "template": "guest-30d"})
        pem = r.get("pem") or ""
        P.check("issue from a CSR without a device", st == 200 and r["cert"]["subject"] == "CN=anna-laptop", (st, r.get("cert") if st == 200 else r))
        P.check("the template filled the validity and SANs", "30 days" in pem or "notAfter" in r["cert"]
                and "dns:guest.acme.lan" in r["cert"]["sans"] and not any(s.startswith("uri:urn:icc:device") for s in r["cert"]["sans"]),
                r["cert"]["sans"] if st == 200 else r)
        st, e = call("POST", "/papi/pki/issue", {"mode": "csr", "csr": csr, "template": "no-such"})
        P.check("unknown template -> 400", st == 400, (st, e))

        # ---- endpoint groups
        st, r = call("POST", "/papi/endpoints/create", {"name": "Anna's iPhone", "owner": "Anna", "platform": "ios"})
        P.check("endpoint created", st == 200, (st, r))
        eid = (r.get("endpoint") or {}).get("id") if st == 200 else ""
        st, r = call("POST", "/papi/endpoints/groups", {"groups": [{"id": "phones", "name": "Phones", "parent": ""},
                                                                   {"id": "exec", "name": "Executives", "parent": "phones"}],
                                                         "assign": {eid: "exec"}})
        P.check("endpoint groups: tree + assignment", st == 200 and r["groups"][1]["parent"] == "phones", (st, r))
        st, v = call("GET", "/papi/endpoints")
        ep = next((e for e in v["endpoints"] if e["id"] == eid), {})
        P.check("endpoint keeps its group in the view", ep.get("group") == "exec" and any(g["id"] == "phones" for g in v["groups"]), (v,))
        with open(os.path.join(data, "repo", "endpoints.yaml")) as f:
            raw = f.read()
        P.check("endpoints.yaml keeps the groups", "groups:" in raw and "exec" in raw, raw[:200])
        st, r = call("POST", "/papi/endpoints/groups", {"groups": [{"id": "phones", "name": "Phones", "parent": ""}],
                                                        "assign": {eid: ""}})
        P.check("unassigning persists", st == 200 and all(e["id"] != eid or not e.get("group") for e in r["endpoints"]), (st,))

        # ---- the Endpoints page's one Save: groups, assignment, an endpoint edit and onboarding settings = one commit
        git = lambda *a: subprocess.run(["git", "-C", os.path.join(data, "repo"), *a], capture_output=True, text=True).stdout.strip()  # noqa: E731
        n0 = int(git("rev-list", "--count", "HEAD"))
        st, r = call("POST", "/papi/endpoints/save", {"groups": [{"id": "phones", "name": "Phones", "parent": ""}, {"id": "lab", "name": "Lab", "parent": "phones"}],
                                                      "assign": {eid: "lab"}, "edits": {eid: {"owner": "Anna B.", "mac": "3c:22:fb:00:00:01"}},
                                                      "settings": {"ssid": "Corp", "linkDays": 3, "certDays": 365}})
        ep = next((e for e in (r.get("endpoints") or []) if e["id"] == eid), {}) if st == 200 else {}
        P.check("endpoints save: everything applied", st == 200 and ep.get("group") == "lab" and ep.get("owner") == "Anna B." and r["settings"]["ssid"] == "Corp", (st, r))
        P.check("endpoints save: one commit", int(git("rev-list", "--count", "HEAD")) == n0 + 1
                and set(git("show", "--name-only", "--format=", "HEAD").split()) >= {"endpoints.yaml", "radius.yaml"}, git("log", "-3", "--stat"))
        st, e = call("POST", "/papi/endpoints/save", {"assign": {eid: "ghost"}})
        P.check("endpoints save: unknown group -> 400", st == 400, (st, e))
        st, e = call("POST", "/papi/endpoints/save", {"edits": {eid: {"name": ""}}})
        P.check("endpoints save: empty name -> 400, nothing committed", st == 400 and int(git("rev-list", "--count", "HEAD")) == n0 + 1, (st, e))
        st, r = call("POST", "/papi/endpoints/save", {})
        P.check("endpoints save: nothing to do -> no commit", st == 200 and int(git("rev-list", "--count", "HEAD")) == n0 + 1, (st,))

        # ---- the RADIUS policy page's one Save: profiles + policy sets + defaults = one commit
        st, v = call("GET", "/papi/radius")
        sets = v["policySets"]
        prof = {"id": "staff", "name": "Staff", "action": "accept", "vlan": 20}
        sets[-1] = dict(sets[-1], default="staff")  # uses the profile saved in the same request
        n0 = int(git("rev-list", "--count", "HEAD"))
        st, r = call("POST", "/papi/radius/save", {"sections": {"profiles": [prof], "policySets": sets, "defaults": {"staleCrl": "accept"}}})
        P.check("radius sections: saved together", st == 200 and any(p["id"] == "staff" for p in r["profiles"]) and r["policySets"][-1]["default"] == "staff"
                and r["defaults"]["staleCrl"] == "accept", (st, r if st != 200 else ""))
        P.check("radius sections: one commit", int(git("rev-list", "--count", "HEAD")) == n0 + 1, git("log", "-3", "--oneline"))
        st, e = call("POST", "/papi/radius/save", {"sections": {"profiles": []}})
        P.check("radius sections: removing a profile in use -> 400", st == 400 and "still" in e.get("error", ""), (st, e))
        sets[-1] = dict(sets[-1], default="deny")
        st, r = call("POST", "/papi/radius/save", {"sections": {"profiles": [], "policySets": sets}})
        P.check("radius sections: profile removed with the rule that used it", st == 200 and not any(p["id"] == "staff" for p in r["profiles"]), (st, r if st != 200 else ""))
        hole = dict(sets[-1], rules=[{"id": "r1", "name": "Office only", "enabled": True, "match": {"sites": []}, "profile": "permit"}])
        st, e = call("POST", "/papi/radius/save", {"sections": {"policySets": sets[:-1] + [hole]}})
        P.check("radius rule: a condition without a value -> 400, not a rule for everyone", st == 400 and "no value" in e.get("error", ""), (st, e))
        st, e = call("POST", "/papi/radius/save", {"sections": {"bogus": 1}})
        P.check("radius sections: unknown section -> 400", st == 400, (st, e))
    finally:
        api.terminate(); api.wait(10); srv.shutdown()
    print("all checks passed" if not P.FAILS else f"{len(P.FAILS)} check(s) FAILED: {', '.join(P.FAILS)}")
    sys.exit(1 if P.FAILS else 0)


if __name__ == "__main__":
    main()
