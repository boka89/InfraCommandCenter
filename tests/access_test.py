#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Access test: roles, AI access, the directory view and private AI chats, against a real OpenLDAP server.

    sudo apt-get install slapd ldap-utils && python3 tests/access_test.py
"""
import http.cookiejar
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

import ldap_server as L

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT, LDAP_PORT, AI_PORT = 18210, 18211, 18212
FAILS = []


def check(name, cond, info=""):
    print(("ok   " if cond else "FAIL ") + name + (f"  ({info})" if info != "" and not cond else ""))
    if not cond:
        FAILS.append(name)


class FakeAgent(http.server.BaseHTTPRequestHandler):
    """the parts of the Hermes API ICC uses; every run waits for an answer"""
    posts = []

    def log_message(self, *a):
        pass

    def reply(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path.endswith("/events"):
            return self.reply({}, 404)
        self.reply({"status": "running", "output": "", "pending_controls": [{"kind": "clarify", "prompt_id": "p1", "question": "Which host?", "choices": ["a", "b"]}]})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.posts.append(self.path)
        self.reply({"run_id": "r1"})


class Client:
    def __init__(self):
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def __call__(self, method, path, body=None):
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}/papi{path}", method=method, headers={"Content-Type": "application/json", "X-ICC": "1"},
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with self.op.open(req, timeout=30) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def login(self, user, pw):
        return self("POST", "/login", {"user": user, "password": pw})


def main():
    if not L.available():
        print("slapd is not installed: skipped")
        sys.exit(1 if os.environ.get("ICC_ACCESS_TEST_REQUIRE") else 0)
    d = tempfile.mkdtemp(prefix="icc-access-")
    slapd, url, ca = L.start(d, LDAP_PORT)
    threading.Thread(target=http.server.ThreadingHTTPServer(("127.0.0.1", AI_PORT), FakeAgent).serve_forever, daemon=True).start()
    env = dict(os.environ, ICC_DATA_DIR=f"{d}/data", ICC_SEED_DIR=os.path.join(ROOT, "example", "config"), ICC_API_PORT=str(PORT), ICC_COOKIE_SECURE="false",
               ICC_ADMIN_USER="admin", ICC_ADMIN_PASSWORD="admin-pw-1", ICC_AUTH_PROVIDERS="local,ldap", ICC_LDAP_MODE="search",
               ICC_LDAP_URLS=f"ldaps://localhost:1 {url}", ICC_LDAP_BASE_DN=L.BASE, ICC_LDAP_BIND_DN=L.SVC[0], ICC_LDAP_BIND_PASSWORD=L.SVC[1], ICC_LDAP_CA_FILE=ca,
               ICC_LDAP_GROUP_DN=L.gdn("IT Team"), ICC_HERMES_URL=f"http://127.0.0.1:{AI_PORT}", ICC_HERMES_API_KEY="k")
    api = subprocess.Popen([sys.executable, os.path.join(ROOT, "app", "api", "icc_api.py")], env=env, stdout=open(f"{d}/api.log", "w"), stderr=subprocess.STDOUT)
    adm, ada, ben, cleo, dan = (Client() for _ in range(5))
    try:
        for _ in range(100):
            try:
                if adm("GET", "/health")[0] == 200:
                    break
            except OSError:
                time.sleep(0.1)
        check("break-glass admin signs in", adm.login("admin", "admin-pw-1")[0] == 200)
        st, me = adm("GET", "/me")
        check("break-glass admin is an administrator with AI access", me["role"] == "admin" and me["ai"], me)

        # today's behaviour is kept until somebody changes it: the sign-in group, everyone an administrator
        st, r = ada.login("ada", "pw-ada")
        check("LDAP sign-in over verified TLS (first server down)", st == 200 and r["name"] == "Ada Admin", r)
        check("no rules yet: an administrator with AI access", (ada("GET", "/me")[1]["role"], ada("GET", "/me")[1]["ai"]) == ("admin", True))
        st, r = cleo.login("cleo", "pw-cleo")
        check("outside the sign-in group: refused", st == 401 and "no access" in r["error"], r)
        check("wrong password refused", Client().login("ada", "nope")[0] == 401)

        # directory view
        st, x = adm("GET", "/access/directory")
        s = {i["url"]: i for i in x["servers"]}
        check("directory: server states", st == 200 and not s["ldaps://localhost:1"]["ok"] and s[url]["ok"] and s[url]["bind"] == "service account" and s[url]["certNotAfter"], x)
        check("directory: the bind password never leaves the server", L.SVC[1] not in json.dumps(x), x)
        st, x = adm("GET", "/access/search?q=team")
        check("directory: find a group", [g["dn"].lower() for g in x["results"]] == [L.gdn("IT Team").lower()], x)
        st, x = adm("GET", "/access/search?q=cle")
        check("directory: find a user, with groups and role", [(u["login"], u["name"], sorted(u["groups"]), u["role"]) for u in x["results"]] == [("cleo", "Cleo Clark", ["Helpdesk", "Staff"], "admin")], x)
        check("directory: a filter cannot be injected", adm("GET", "/access/search?q=*)(uid=*")[1] == {"results": []})
        st, x = adm("GET", "/access/members?dn=" + urllib.request.quote(L.gdn("Helpdesk")))
        check("directory: group members", [u["login"] for u in x["members"]] == ["ben", "cleo"], x)

        # rules
        _, v = adm("GET", "/access")
        check("access view: people with their groups", any(p["login"] == "ada" and "IT Team" in [g["cn"] for g in p["groups"]] for p in v["people"]), v["people"])

        def save(c, etag, rules, default=("none", False), blocked=(), **k):
            return c("POST", "/access", {"etag": etag, "default": {"role": default[0], "ai": default[1]}, "blocked": list(blocked), "discord": [], "disabledToolsets": [],
                                         "rules": [{"type": t, "name": n, "role": r, "ai": a} for t, n, r, a in rules], **k})
        IT, HD = ("group", L.gdn("IT Team"), "admin", True), ("group", L.gdn("Helpdesk").upper(), "operator", False)
        st, r = save(ada, v["etag"], [HD])
        check("nobody can take their own administrator role away", st == 400 and "no longer be an administrator" in r["error"], r)
        st, r = save(adm, "stale", [IT, HD])
        check("a stale page cannot overwrite somebody else's change", st == 409, r)
        st, v = save(adm, v["etag"], [IT, HD, ("user", "dan", "viewer", True)])
        check("rules saved in one commit", st == 200 and len(v["history"]) == 1 and v["history"][0]["subject"].startswith("access: everyone else: no access"), v)
        check("AI access needs at least the role operator", next(x for x in v["access"]["people"]["icc"]["rules"] if x["name"] == "dan")["ai"] is False)
        check("a group with a rule may sign in", cleo.login("cleo", "pw-cleo")[0] == 200)
        m = cleo("GET", "/me")[1]
        check("group rule: operator without AI", (m["role"], m["ai"]) == ("operator", False), m)
        ben.login("ben", "pw-ben")
        m = ben("GET", "/me")[1]
        check("two groups: the strongest role and any AI grant", (m["role"], m["ai"]) == ("admin", True), m)
        check("a user with an own rule may sign in", dan.login("dan", "pw-dan")[0] == 200)
        check("everyone else: refused", Client().login("eve", "pw-eve")[0] == 401)

        # what the roles may do
        check("viewer reads", dan("GET", "/inventory.json")[0] == 200 and dan("GET", "/todo")[0] == 200)
        check("viewer keeps own settings", dan("POST", "/prefs", {"theme": "light"})[0] == 200)
        task = {"title": "x", "section": "HQ"}
        check("viewer cannot edit", dan("POST", "/todo", task)[0] == 403 and dan("POST", "/docs/page", {"path": "a.md", "text": "x"})[0] == 403)
        check("operator edits the Planner", cleo("POST", "/todo", task)[0] == 200)
        for p in ("/access", "/pki/issue", "/pki/revoke", "/radius/save", "/radius/psk", "/netgroups", "/netgroups/secret", "/endpoints/save", "/ipam/apply", "/backup", "/alerts/test", "/something/new"):
            check(f"operator cannot POST {p}", cleo("POST", p, {})[0] == 403)
        check("only administrators see the Access page", cleo("GET", "/access")[0] == 403 and cleo("GET", "/access/search?q=ada")[0] == 403)
        check("sign-in log for administrators only", cleo("GET", "/activity")[1]["auth"] == [] and adm("GET", "/activity")[1]["auth"] != [])

        # AI access and private chats
        check("no AI access: no chats, no runs", cleo("GET", "/hermes/chats")[0] == 403 and cleo("POST", "/todo/0/execute", {"expectTitle": "x"})[0] == 403
              and cleo("POST", "/alarm/fix", {"key": "a", "title": "a"})[0] == 403 and cleo("GET", "/hermes/activity")[1] == {"jobs": []})
        _, c = ada("POST", "/hermes/chats", {"title": "Private"})
        st, r = ada("POST", f"/hermes/chats/{c['id']}/messages", {"message": "my secret question"})
        jid = r["job"]["id"]
        for _ in range(60):
            if ada("GET", f"/hermes/jobs/{jid}")[1].get("input"):
                break
            time.sleep(0.2)
        check("the owner sees the chat and its question", ada("GET", f"/hermes/jobs/{jid}")[1]["input"]["question"] == "Which host?")
        n = len(FakeAgent.posts)
        codes = [ben("GET", f"/hermes/jobs/{jid}")[0], ben("GET", f"/hermes/jobs/{jid}/events")[0], ben("POST", f"/hermes/jobs/{jid}/answer", {"answer": "a"})[0], ben("POST", f"/hermes/jobs/{jid}/stop", {})[0]]
        check("another administrator cannot read, answer or stop it", codes == [404] * 4 and len(FakeAgent.posts) == n, codes)
        check("it is not listed for others", ben("GET", "/hermes/activity")[1]["jobs"] == [] and "secret question" not in json.dumps(ben("GET", "/activity")[1]))
        check("the owner can answer", ada("POST", f"/hermes/jobs/{jid}/answer", {"answer": "a"})[0] == 200)

        # revoke AI for one member of a group, then block: both at once, without a new sign-in
        st, v = save(adm, v["etag"], [IT, HD, ("user", "ben", "admin", False)])
        check("changelog says what was revoked", "user ben: admin" in v["history"][0]["subject"], v["history"][0])
        check("AI access revoked at once, role kept", ben("GET", "/hermes/chats")[0] == 403 and ben("GET", "/access")[0] == 200)
        st, v = save(adm, v["etag"], [IT, HD, ("user", "ben", "admin", True)])
        check("AI access granted again", ben("GET", "/hermes/chats")[0] == 200 and "AI access granted" in v["history"][0]["subject"], v["history"][0])
        st, v = save(adm, v["etag"], [IT, HD], blocked=["ben"])
        check("block ends the open session", ben("GET", "/inventory.json")[0] == 401 and ben.login("ben", "pw-ben")[0] == 401)
        check("the break-glass admin cannot be blocked", save(ada, v["etag"], [IT], blocked=["admin"])[0] == 400)
        check("removed rule: access gone at once", dan("GET", "/inventory.json")[0] == 401)

        # files written by ICC <= 0.6
        sys.path.insert(0, os.path.join(ROOT, "app", "api"))
        import icc_access as A
        old = A.parse({"groups": ["CN=Old,DC=x"], "users": ["Joe"], "blocked": ["bob"]})
        check("0.6 file: same rights as before", A.effective(old, "joe", [])["role"] == "admin" and A.effective(old, "bob", [])["role"] == "none" and A.effective(old, "z", [])["ai"])
        check("unknown role in the file: least access", A.effective(A.parse({"rules": [{"type": "user", "name": "joe", "role": "admn", "ai": True}]}), "joe", []) ["role"] == "viewer")
    finally:
        api.terminate()
        slapd.terminate()
        if FAILS:
            print(open(f"{d}/api.log").read()[-3000:])
    print("all checks passed" if not FAILS else f"{len(FAILS)} failure(s)")
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
