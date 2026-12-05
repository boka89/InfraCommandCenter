#!/usr/bin/env python3
"""scripts/hermes_access_sync.py against a throwaway repo and agent home (no network, no real agent)."""
import os
import subprocess
import sys
import tempfile

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "hermes_access_sync.py")
fails = []


def check(name, ok, info=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  ({info})"))
    if not ok:
        fails.append(name)


def sh(*a, cwd=None):
    return subprocess.run(a, cwd=cwd, capture_output=True, text=True, check=True).stdout


t = tempfile.mkdtemp(prefix="icc-access-")
bare, work, clone, home = (os.path.join(t, x) for x in ("remote.git", "work", "clone", "home"))
sh("git", "init", "-q", "--bare", "-b", "main", bare)
sh("git", "clone", "-q", bare, work)
for r in (work,):
    sh("git", "-C", r, "config", "user.email", "t@t"), sh("git", "-C", r, "config", "user.name", "t")


def write_access(discord, disabled):
    os.makedirs(os.path.join(work, "cfg"), exist_ok=True)
    with open(os.path.join(work, "cfg", "access.yaml"), "w") as f:
        yaml.safe_dump({"people": {"discord": [{"id": i, "name": n} for i, n in discord], "icc": {"groups": [], "users": [], "blocked": []}},
                        "agent": {"disabledToolsets": disabled}}, f)
    sh("git", "-C", work, "add", "-A"), sh("git", "-C", work, "commit", "-qm", "access"), sh("git", "-C", work, "push", "-q", "origin", "HEAD:main")


write_access([("111111111111111111", "A"), ("222222222222222222", "B")], ["web"])
sh("git", "clone", "-q", bare, clone)
os.makedirs(os.path.join(home, "hermes-agent"))
open(os.path.join(home, "hermes-agent", "toolsets.py"), "w").write(
    'def _ts(d, tools=()):\n    return {}\nTOOLSETS = {\n    "web": _ts("Web research"),\n    "terminal": _ts("Shell"),\n    "hermes-cli": {"x": 1},\n}\n')
open(os.path.join(home, ".env"), "w").write("# comment\nDISCORD_BOT_TOKEN=abc\nDISCORD_ALLOWED_USERS=111111111111111111\nHASS_TOKEN=x\nEMPTY_TOKEN=\n")
CFG = "model: x\n# keep me\nagent:\n  max_turns: 5\n  disabled_toolsets: []\n  verbose: false\ntoolsets:\n  - hermes-cli\n"
open(os.path.join(home, "config.yaml"), "w").write(CFG)
marker = os.path.join(t, "restarted")


def run(*extra):
    return subprocess.run([sys.executable, SCRIPT, "--repo", clone, "--file", "cfg/access.yaml", "--hermes-home", home,
                           "--restart", f"touch {marker}", *extra], capture_output=True, text=True)


r = run("--dry-run")
check("dry run exits 0", r.returncode == 0, r.stderr)
check("dry run writes nothing", "222222222222222222" not in open(os.path.join(home, ".env")).read() and not os.path.exists(marker))
r = run()
check("apply exits 0", r.returncode == 0, r.stderr)
env = open(os.path.join(home, ".env")).read()
check("discord list applied", "DISCORD_ALLOWED_USERS=111111111111111111,222222222222222222" in env, env)
check(".env other lines kept", "DISCORD_BOT_TOKEN=abc" in env and "# comment" in env)
cfg = open(os.path.join(home, "config.yaml")).read()
check("toolset disabled in config.yaml", "  disabled_toolsets: [web]\n" in cfg, cfg)
check("config.yaml comments kept", "# keep me" in cfg and "  verbose: false" in cfg)
check("gateway restarted", os.path.exists(marker))
st = yaml.safe_load(sh("git", "-C", work, "pull", "-q") or "") or yaml.safe_load(open(os.path.join(work, "cfg", "access-status.yaml")))
check("status pushed", st["applied"]["discord"] == ["111111111111111111", "222222222222222222"] and st["applied"]["disabledToolsets"] == ["web"], st)
check("status lists credentials, no values", [c["name"] for c in st["facts"]["credentials"]] == ["DISCORD_BOT_TOKEN", "HASS_TOKEN"]
      and "abc" not in open(os.path.join(work, "cfg", "access-status.yaml")).read(), st["facts"]["credentials"])
check("toolsets discovered (basic only)", sorted(st["facts"]["toolsets"]) == ["terminal", "web"], st["facts"]["toolsets"])
n1 = sh("git", "-C", work, "rev-list", "--count", "origin/main").strip()
os.remove(marker)
r = run()
sh("git", "-C", work, "fetch", "-q")
check("second run: no change, no restart, no commit", r.returncode == 0 and not os.path.exists(marker)
      and sh("git", "-C", work, "rev-list", "--count", "origin/main").strip() == n1, r.stdout + r.stderr)
sh("git", "-C", work, "pull", "-q")
write_access([], ["web", "nosuch"])
r = run()
env = open(os.path.join(home, ".env")).read()
check("empty discord list never applied", "DISCORD_ALLOWED_USERS=111111111111111111,222222222222222222" in env, env)
sh("git", "-C", work, "pull", "-q")
st = yaml.safe_load(open(os.path.join(work, "cfg", "access-status.yaml")))
check("errors reported", any("empty" in e for e in st["errors"]) and any("nosuch" in e for e in st["errors"]), st["errors"])
sh("git", "-C", work, "pull", "-q")
write_access([("111111111111111111", "A")], [])
r = run()
cfg = open(os.path.join(home, "config.yaml")).read()
check("toolset switched back on", "  disabled_toolsets: []\n" in cfg and os.path.exists(marker), cfg)
check("discord user removed", "DISCORD_ALLOWED_USERS=111111111111111111\n" in open(os.path.join(home, ".env")).read())
print("all checks passed" if not fails else f"{len(fails)} failure(s)")
sys.exit(1 if fails else 0)
