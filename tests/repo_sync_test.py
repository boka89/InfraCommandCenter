#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Config repo sync test: ICC against a real (file://) Git remote.

Requests must read the local clone and never wait for the network; a background thread pulls
changes pushed by others; writes still pull first and push; with the remote gone, pages keep
working from the local copy.

    python3 tests/repo_sync_test.py
"""
import http.cookiejar, json, os, shutil, subprocess, sys, tempfile, time, urllib.error, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 18191
B = f"http://127.0.0.1:{PORT}"
FAILS = []


def check(name, cond, info=None):
    print(("ok   " if cond else "FAIL ") + name + (f"  ({info})" if info and not cond else ""))
    if not cond:
        FAILS.append(name)


def git(*a, cwd):
    return subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, check=True,
                          env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@x", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@x")).stdout


def main():
    tmp = tempfile.mkdtemp(prefix="icc-sync-")
    remote, work, data = (os.path.join(tmp, d) for d in ("remote.git", "work", "data"))
    git("init", "-q", "--bare", "-b", "main", remote, cwd=tmp)
    git("clone", "-q", remote, work, cwd=tmp)
    shutil.copytree(os.path.join(ROOT, "example", "config"), work, dirs_exist_ok=True)
    git("checkout", "-q", "-b", "main", cwd=work)
    git("add", "-A", cwd=work); git("commit", "-q", "-m", "seed", cwd=work); git("push", "-q", "origin", "main", cwd=work)

    env = dict(os.environ, ICC_DATA_DIR=data, ICC_CONFIG_REPO=remote, ICC_CONFIG_BRANCH="main", ICC_API_PORT=str(PORT), ICC_GIT_SYNC_S="5",
               ICC_COOKIE_SECURE="false", ICC_ADMIN_USER="admin", ICC_ADMIN_PASSWORD="sync-test-pw", ICC_AUTH_PROVIDERS="local")
    api = subprocess.Popen([sys.executable, os.path.join(ROOT, "app", "api", "icc_api.py")], env=env)
    jar = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def call(method, path, body=None):
        req = urllib.request.Request(B + path, method=method, headers={"Content-Type": "application/json", "X-ICC": "1"},
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with op.open(req, timeout=20) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")

    try:
        for _ in range(60):
            try:
                if call("GET", "/papi/health")[0] == 200:
                    break
            except Exception:  # noqa: BLE001
                time.sleep(0.25)
        st, _ = call("POST", "/papi/login", {"user": "admin", "password": "sync-test-pw"})
        check("login", st == 200, st)
        st, d = call("GET", "/papi/todo"); n0 = len(d.get("tasks", [])) if st == 200 else -1
        check("planner read", st == 200 and n0 > 0, (st, d))

        # someone else pushes a new task -> visible after the background sync, without a write on our side
        todo = next(os.path.join(dp, f) for dp, _, fs in os.walk(work) for f in fs if f == "planner.md")
        with open(todo, "a") as f:
            f.write("\n- [ ] Pushed by someone else (sync test)\n")
        git("commit", "-qam", "external change", cwd=work); git("push", "-q", "origin", "main", cwd=work)
        seen = False
        for _ in range(30):
            time.sleep(0.5)
            st, d = call("GET", "/papi/todo")
            if st == 200 and any("Pushed by someone else" in t["title"] for t in d["tasks"]):
                seen = True; break
        check("background pull picks up a remote commit", seen)
        st, h = call("GET", "/papi/health")
        check("health reports the sync", h.get("repo", {}).get("synced") is True, h)

        # reads are local: fast even with many in a row
        t0 = time.time()
        for _ in range(20):
            call("GET", "/papi/todo"); call("GET", "/papi/inventory.json")
        dt = (time.time() - t0) / 40
        check("reads do not fetch (avg < 150 ms)", dt < 0.15, f"{dt * 1000:.0f} ms")

        # a write pulls first and pushes
        st, d = call("POST", "/papi/todo", {"title": "Created in ICC (sync test)", "section": d["tasks"][0]["section"]})
        check("write ok", st == 200, (st, d))
        git("pull", "-q", "origin", "main", cwd=work)
        check("write reached the remote", "Created in ICC (sync test)" in open(todo).read())

        # remote gone: pages keep working from the local copy
        os.rename(remote, remote + ".gone")
        time.sleep(6)
        st, d = call("GET", "/papi/todo")
        check("remote down: reads still work", st == 200 and any("Created in ICC" in t["title"] for t in d["tasks"]), st)
        st, h = call("GET", "/papi/health")
        check("remote down: health shows the sync error", h.get("repo", {}).get("synced") is False, h)
        os.rename(remote + ".gone", remote)
        time.sleep(6)
        st, h = call("GET", "/papi/health")
        check("remote back: sync recovers", h.get("repo", {}).get("synced") is True, h)
    finally:
        api.terminate()
        shutil.rmtree(tmp, ignore_errors=True)
    print("all checks passed" if not FAILS else f"{len(FAILS)} failure(s)")
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
