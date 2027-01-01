#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""API smoke test: starts icc_api.py (local config repo seeded from example/config) and a mock OIDC
provider, then exercises sign-in (local + OIDC), inventory, probes, planner edits, settings, chat
folders, config history and activity. Needs PyYAML. Exit code 0 = all good.

    python3 tests/smoke_test.py
"""
import http.client, http.cookiejar, json, os, subprocess, sys, tempfile, time, urllib.error, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
API_PORT, OIDC_PORT = 18190, 18999
B = f"http://127.0.0.1:{API_PORT}"
FAILS = []


def check(name, cond, info=""):
    print(("ok   " if cond else "FAIL ") + name + (f"  ({info})" if info and not cond else ""))
    if not cond:
        FAILS.append(name)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def opener(jar, follow=True):
    hs = [urllib.request.HTTPCookieProcessor(jar)] + ([] if follow else [NoRedirect()])
    return urllib.request.build_opener(*hs)


def call(op, method, path, body=None, icc=True):
    h = {"Content-Type": "application/json"}
    if icc:
        h["X-ICC"] = "1"
    req = urllib.request.Request(B + path if path.startswith("/") else path, method=method, headers=h,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with op.open(req, timeout=20) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw and r.headers.get("Content-Type", "").startswith("application/json") else raw), r.headers
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw), e.headers
        except ValueError:
            return e.code, raw, e.headers


def main():
    data = tempfile.mkdtemp(prefix="icc-smoke-")
    env = dict(os.environ, ICC_DATA_DIR=data, ICC_SEED_DIR=os.path.join(ROOT, "example", "config"), ICC_API_PORT=str(API_PORT),
               ICC_COOKIE_SECURE="false", ICC_ADMIN_USER="admin", ICC_ADMIN_PASSWORD="smoke-test-pw", ICC_AUTH_PROVIDERS="local,oidc",
               ICC_OIDC_ISSUER=f"http://127.0.0.1:{OIDC_PORT}", ICC_OIDC_CLIENT_ID="icc", ICC_OIDC_CLIENT_SECRET="s",
               ICC_OIDC_ALLOWED_GROUPS="icc-admins", ICC_PUBLIC_URL=B)
    procs = [subprocess.Popen([sys.executable, os.path.join(ROOT, "tests", "mock_oidc.py"), str(OIDC_PORT)]),
             subprocess.Popen([sys.executable, os.path.join(ROOT, "app", "api", "icc_api.py")], env=env)]
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen(B + "/papi/health", timeout=1)
                break
            except Exception:
                time.sleep(0.2)
        anon = opener(http.cookiejar.CookieJar())
        st, d, _ = call(anon, "GET", "/papi/auth/methods")
        check("auth methods", st == 200 and d["local"] and d["oidc"] and d["name"] == "ACME Ltd", d)
        check("inventory needs a session", call(anon, "GET", "/papi/inventory.json")[0] == 401)
        st, d, _ = call(anon, "POST", "/papi/login", {"user": "admin", "password": "nope"})
        check("wrong password rejected", st == 401)
        jar = http.cookiejar.CookieJar()
        op = opener(jar)
        st, d, _ = call(op, "POST", "/papi/login", {"user": "admin", "password": "smoke-test-pw"})
        check("local sign-in", st == 200 and d["user"] == "admin", d)
        st, inv, _ = call(op, "GET", "/papi/inventory.json")
        check("inventory", st == 200 and len(inv["nodes"]) == 15 and len(inv["services"]) == 8 and inv["icc"]["instance"]["name"] == "ACME Ltd")
        st, d, _ = call(op, "GET", "/papi/sd/probes")
        check("probe targets", st == 200 and {x["labels"]["probe_id"] for x in d} == {"config-repo", "website", "wiki"}, d)
        st, d, _ = call(op, "GET", "/papi/sd/proxmox")
        check("proxmox targets: every node", st == 200 and [(x["targets"], x["labels"]["pve_node"]) for x in d] == [([f"10.10.0.1{i}"], f"node/PVE0{i}-HQ") for i in (1, 2, 3)], d)
        st, d, _ = call(op, "GET", "/papi/changelog")
        check("changelog parsed", st == 200 and len(d["entries"]) == 1 and d["entries"][0]["href"], d)
        st, d, _ = call(op, "GET", "/papi/todo")
        check("planner parsed", st == 200 and len(d["tasks"]) == 6 and d["sections"] == ["HQ", "Branch", "Monitoring"], d.get("sections"))
        check("write needs X-ICC", call(op, "POST", "/papi/todo", {"section": "HQ", "title": "x"}, icc=False)[0] == 403)
        st, d, _ = call(op, "POST", "/papi/todo", {"section": "Network", "title": "Smoke task", "prio": "P1", "owner": "Ops"})
        t = [x for x in d.get("tasks", []) if x["title"] == "Smoke task"]
        check("planner add", st == 200 and t and t[0]["owner"] == "Ops", d)
        st, d, _ = call(op, "POST", f"/papi/todo/{t[0]['i']}", {"expectTitle": "Smoke task", "status": "done"})
        check("planner done", st == 200 and [x for x in d["tasks"] if x["title"] == "Smoke task"][0]["status"] == "done", d)
        st, d, _ = call(op, "DELETE", f"/papi/todo/{t[0]['i']}", {"expectTitle": "Smoke task"})
        check("planner delete", st == 200 and not [x for x in d["tasks"] if x["title"] == "Smoke task"], d)
        st, d, _ = call(op, "POST", "/papi/todo", {"section": "Network", "title": "Lines", "details": "First\n- one\n- two"})
        t = next((x for x in d.get("tasks", []) if x["title"] == "Lines"), {})
        check("planner keeps line breaks, one line in Git", t.get("details") == "First\n- one\n- two"
              and "First<br>- one<br>- two" in open(os.path.join(data, "repo", "planner.md")).read(), t)
        call(op, "DELETE", f"/papi/todo/{t.get('i')}", {"expectTitle": "Lines"})
        hc = http.client.HTTPConnection(*B[7:].split(":"), timeout=5)  # keep-alive: the body of a refused POST must not become the next request
        hc.request("POST", "/papi/todo", body=json.dumps({"title": "x" * 500}), headers={"Content-Type": "application/json"})
        r1 = hc.getresponse(); r1.read()
        hc.request("GET", "/papi/health"); r2 = hc.getresponse()
        check("refused POST leaves the connection usable", r1.status == 401 and r2.status == 200, (r1.status, r2.status))
        hc.close()
        st, d, _ = call(op, "POST", "/papi/prefs", {"theme": "light", "tz": "Europe/Vienna"})
        check("settings saved", st == 200 and d["prefs"]["tz"] == "Europe/Vienna", d)
        st, d, _ = call(op, "POST", "/papi/hermes/folders", {"op": "create", "name": "Branch"})
        check("chat folder", st == 200 and d["folders"][0]["name"] == "Branch", d)
        st, d, _ = call(op, "GET", "/papi/access")
        check("access page data", st == 200 and d["access"]["people"]["discord"] == [] and "local" in d["signin"]["providers"], d)
        def access(ids, tools=(), blocked=(), etag=None):
            v = call(op, "GET", "/papi/access")[1]
            icc = v["access"]["people"]["icc"]
            return call(op, "POST", "/papi/access", {"etag": v["etag"] if etag is None else etag, "default": icc["default"], "rules": icc["rules"], "blocked": list(blocked),
                                                     "discord": [{"id": x, "name": "U" + x[0]} for x in ids], "disabledToolsets": list(tools)})[:2]
        one, two = "111111111111111111", "222222222222222222"
        st, d = access(["123"])
        check("access: bad Discord id refused", st == 400, d)
        st, d = access([one, two])
        check("access: Discord users added", st == 200 and [x["id"] for x in d["access"]["people"]["discord"]] == [one, two], d)
        st, d = access([one])
        st2, d2 = access([])
        check("access: remove, but never the last Discord user", st == 200 and st2 == 400 and len(d["access"]["people"]["discord"]) == 1, (d, d2))
        st, d = access([one], blocked=["admin"])
        check("access: cannot remove own access", st == 400, d)
        st, d = access([one], ["browser"])
        check("access: toolset off + history", st == 200 and d["access"]["agent"]["disabledToolsets"] == ["browser"] and d["history"], d)
        access([one])
        st, d, _ = call(op, "GET", "/papi/config")
        check("config files + history", st == 200 and any(f["path"] == "planner.md" and f["history"] for f in d["files"]), d)
        st, d, _ = call(op, "GET", "/papi/ipam")
        check("ipam plan (no controller credentials -> plan only)", st == 200 and len(d["networks"]) == 3 and d["controllers"][0]["error"]
              and d["networks"][1]["vlan"] == 20 and d["networks"][0]["dhcp"]["size"] == 151 and any(l["type"] == "reserved" for l in d["networks"][0]["leases"]), d)
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "api"))
        import icc_ipam
        check("a DHCP range without enabled counts as on, end = stop", icc_ipam._dhcp({"dhcp": {"start": "10.0.0.5", "end": "10.0.0.9"}})
              == {"enabled": True, "start": "10.0.0.5", "stop": "10.0.0.9"} and not icc_ipam._dhcp({"dhcp": {"enabled": False, "start": "a", "stop": "b"}})["enabled"])
        check("ipam push needs confirm", call(op, "POST", "/papi/ipam/apply", {"ids": ["x"]})[0] == 400)
        check("ipam push of unknown change refused", call(op, "POST", "/papi/ipam/apply", {"ids": ["x"], "confirm": True})[0] == 409)
        st, d, _ = call(op, "GET", "/papi/activity")
        subj = [c["subject"] for c in d.get("changes", [])]
        check("activity attribution", st == 200 and any(s.startswith("planner: remove") for s in subj) and all(c["via"] in ("portal", "git") for c in d["changes"]), subj)
        log = subprocess.run(["git", "-C", os.path.join(data, "repo"), "log", "--format=%an|%s"], capture_output=True, text=True).stdout
        check("commits authored as '<name> via ICC'", "Administrator via ICC|planner: add" in log, log)
        check("missing repo icon -> 404", call(op, "GET", "/papi/icons/nope.svg")[0] == 404)
        check("icon path traversal refused", call(op, "GET", "/papi/icons/..%2Ficc.yaml")[0] == 404)
        st, d, _ = call(op, "GET", "/papi/docs/nav")
        check("docs nav (nav.yml)", st == 200 and d["nav"][0]["path"] == "index.md" and d["pages"] == 5, d)
        dd = os.path.join(data, "repo", "docs", "unlisted.md")
        open(dd, "w").write("# Not in the nav\n")
        st, d, _ = call(op, "GET", "/papi/docs/nav")
        check("docs nav: a page that nav.yml does not name is listed", any(x["title"] == "Other pages" and x["children"][0]["path"] == "unlisted.md" for x in d["nav"]), d["nav"])
        os.remove(dd)
        st, d, _ = call(op, "GET", "/papi/docs/page?path=network.md")
        check("docs page: mermaid + tabs", st == 200 and d["mermaid"] and "tabbed-set" in d["html"] and d["toc"], str(d)[:200])
        st, d, _ = call(op, "GET", "/papi/docs/page?path=index.md")
        check("docs: relative links -> ICC routes, icons inlined", st == 200 and "#/docs?p=network.md" in d["html"] and "<svg" in d["html"], str(d)[:300])
        st, d, _ = call(op, "GET", "/papi/docs/search?q=restore%20backup")
        check("docs search", st == 200 and d["hits"] and d["hits"][0]["path"] == "runbooks/restore-vm.md", d)
        check("docs asset traversal refused", call(op, "GET", "/papi/docs/asset/..%2Ficc.yaml")[0] == 404)
        st, d, _ = call(op, "GET", "/papi/docs/raw?path=runbooks/wifi-password.md")
        st2, d2, _ = call(op, "POST", "/papi/docs/page", {"path": "runbooks/wifi-password.md", "text": d["text"] + "\n4. Done.\n", "sha": d["sha"]})
        check("docs edit commits", st2 == 200 and d2.get("commit"), d2)
        st3, d3, _ = call(op, "POST", "/papi/docs/page", {"path": "runbooks/wifi-password.md", "text": "stale", "sha": d["sha"]})
        check("docs stale edit refused", st3 == 409, d3)
        st4, d4, _ = call(op, "POST", "/papi/docs/page", {"path": "runbooks/new-page.md", "text": "# New\n", "sha": ""})
        check("docs new page", st4 == 200 and call(op, "GET", "/papi/docs/page?path=runbooks/new-page.md")[1].get("title") == "New", d4)
        st5, _, _ = call(op, "POST", "/papi/docs/page", {"path": "../icc.yaml", "text": "x", "sha": ""})
        check("docs path outside refused", st5 == 400)
        # blueprints
        st, d, _ = call(op, "GET", "/papi/blueprints")
        check("blueprints list", st == 200 and [f["group"] for f in d["files"]] == ["Standards", "Standards", "Sites", "Template: web-app"] and d["files"][1]["desc"] == "Network of a new site", d)
        bf = "/papi/blueprints/file"
        st, d, _ = call(op, "GET", bf + "?path=network.yaml")
        check("blueprint: parsed, with history", st == 200 and d["data"]["vlans"][1]["vlan"] == 10 and d["editable"] and len(d["history"]) == 1, d)
        st2, d2, _ = call(op, "POST", bf, {"path": "network.yaml", "text": d["text"].replace("vlan: 20", "vlan: 30"), "sha": d["sha"]})
        st3, d3, _ = call(op, "GET", bf + "?path=network.yaml")
        check("blueprint edit commits", st2 == 200 and d3["data"]["vlans"][2]["vlan"] == 30 and len(d3["history"]) == 2 and d3["sha"] == d2["sha"], (d2, d3))
        check("blueprint stale edit refused", call(op, "POST", bf, {"path": "network.yaml", "text": "a: 1", "sha": d["sha"]})[0] == 409)
        st4, d4, _ = call(op, "POST", bf, {"path": "network.yaml", "text": "a: [1", "sha": d3["sha"]})
        check("blueprint: broken YAML refused", st4 == 400 and "line" in d4["error"], d4)
        tp = "templates/web-app/compose.yaml"
        st, d, _ = call(op, "GET", bf + "?path=" + tp)
        st2, d2, _ = call(op, "POST", bf, {"path": tp, "text": d["text"] + "# end\n", "sha": d["sha"]})
        check("blueprint template: placeholders can be saved", d["template"] and d["data"] is None and st2 == 200, (d, d2))
        bd = os.path.join(data, "repo", "blueprints")
        os.makedirs(os.path.join(bd, "templates", "x", "app_[[name]]"))
        for n, t in (("build.py", "print(1)\n"), ("templates/x/app_[[name]]/v.yaml", "a: 1\n")):
            with open(os.path.join(bd, n), "w") as fh:
                fh.write(t)
        os.symlink(os.path.join(data, "repo", "icc.yaml"), os.path.join(bd, "link.yaml"))
        tq = "templates/x/app_[[name]]/v.yaml"
        st, d, _ = call(op, "GET", bf + "?path=" + urllib.parse.quote(tq))
        st2, d2, _ = call(op, "POST", bf, {"path": tq, "text": "a: 2\n", "sha": d["sha"]})
        st3, d3, _ = call(op, "GET", bf + "?path=" + urllib.parse.quote(tq))
        check("blueprint: [[name]] in the path", st == 200 and st2 == 200 and d3["data"] == {"a": 2} and len(d3["history"]) == 1, (d, d2, d3))
        st, d, _ = call(op, "GET", bf + "?path=build.py")
        check("blueprint script: shown, not editable", st == 200 and not d["editable"] and call(op, "POST", bf, {"path": "build.py", "text": "x", "sha": d["sha"]})[0] == 400, d)
        check("blueprint path outside refused", all(call(op, "GET", bf + "?path=" + x)[0] == 404 for x in ("../icc.yaml", "sites/../../icc.yaml", "link.yaml", "/etc/passwd", "", "sites"))
              and call(op, "POST", bf, {"path": "../icc.yaml", "text": "a: 1", "sha": ""})[0] == 404)
        st, d, _ = call(op, "GET", "/papi/hermes/health")
        check("no agent -> health false", st == 200 and d["ok"] is False)
        # OIDC: /papi/oidc/login -> mock /authorize -> /papi/oidc/callback -> session cookie
        ojar = http.cookiejar.CookieJar()
        nr = opener(ojar, follow=False)
        st, _, h = call(nr, "GET", "/papi/oidc/login")
        check("oidc redirect", st == 302 and "code_challenge=" in h["Location"], st)
        st, _, h = call(nr, "GET", h["Location"])
        check("mock idp approves", st == 302 and "/papi/oidc/callback" in h["Location"], st)
        st, _, h = call(nr, "GET", h["Location"])
        check("oidc callback signs in", st == 302 and h["Location"] == "/", h.get("Location"))
        st, d, _ = call(nr, "GET", "/papi/me")
        check("oidc session", st == 200 and d.get("user") == "jdoe" and d.get("via") == "oidc", d)
    finally:
        for p in procs:
            p.terminate()
    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
