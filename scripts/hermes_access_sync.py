#!/usr/bin/env python3
"""Apply ICC's access.yaml on the Hermes Agent host and report back.

ICC's Access page writes the wanted state to access.yaml in the config repo. This script runs on the host where
Hermes runs (systemd timer, every minute) and:

  1. pulls a dedicated clone of the config repo (it hard-resets that clone: don't point it at a working copy),
  2. sets DISCORD_ALLOWED_USERS in <hermes home>/.env from people.discord,
  3. sets agent.disabled_toolsets in <hermes home>/config.yaml from agent.disabledToolsets,
  4. restarts the Hermes gateway when 2 or 3 changed (--restart),
  5. writes access-status.yaml next to access.yaml: what is applied, plus what the agent can reach on this host
     (Kubernetes contexts, SSH keys and hosts, names of credential variables, GitHub CLI accounts, toolsets).
     Never secret values. Committed and pushed only when something changed.

Safety: an empty Discord list is never applied (Hermes would fall back to its own defaults), unknown toolsets are
skipped, and .env / config.yaml are backed up once per change (*.bak-access).

  hermes_access_sync.py --repo ~/.hermes/icc-access/config --file icc/access.yaml \\
      --restart "systemctl --user restart hermes-gateway"

Requires Python 3.8+ and PyYAML (the Hermes venv has it).
"""
import argparse
import ast
import glob
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time

import yaml

CRED_RX = re.compile(r"(TOKEN|_KEY|SECRET|PASSWORD|_PASS|_PAT|_CREDENTIALS?)$")
SYSTEM_HINTS = [  # variable name prefix -> what it gives access to (display only)
    ("HASS_", "Home Assistant"), ("HOMEASSISTANT", "Home Assistant"), ("GITHUB", "GitHub"), ("GH_", "GitHub"),
    ("DISCORD", "Discord"), ("SLACK", "Slack"), ("TELEGRAM", "Telegram"), ("API_SERVER", "Agent API (ICC → agent)"),
    ("OPENAI", "OpenAI"), ("ANTHROPIC", "Anthropic"), ("OPENROUTER", "OpenRouter"), ("GOOGLE", "Google"), ("GEMINI", "Google"),
    ("BW_", "Bitwarden / Vaultwarden"), ("VAULT", "Vault"), ("PROXMOX", "Proxmox"), ("PVE", "Proxmox"), ("UNIFI", "UniFi"),
    ("FIRECRAWL", "Firecrawl"), ("TAVILY", "Tavily"), ("EXA", "Exa"), ("ELEVENLABS", "ElevenLabs"), ("XAI", "xAI"),
    ("BROWSER", "Browser automation"), ("SPOTIFY", "Spotify"), ("LINEAR", "Linear"), ("NOTION", "Notion"), ("WANDB", "Weights & Biases"),
    ("HF_", "Hugging Face"), ("AWS", "AWS"), ("AZURE", "Azure"), ("CLOUDFLARE", "Cloudflare"),
]


def git(repo, *a, check=True):
    r = subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, timeout=120)
    if check and r.returncode:
        raise RuntimeError(f"git {' '.join(a)}: {r.stderr.strip()[:300]}")
    return r.stdout


def read_env(path):
    try:
        return open(path, encoding="utf-8").read().splitlines()
    except FileNotFoundError:
        return []


def env_get(lines, key):
    for ln in lines:
        m = re.match(rf"^\s*{re.escape(key)}\s*=\s*(.*)$", ln)
        if m:
            return m.group(1).strip().strip('"').strip("'")
    return None


def backup(path):
    if os.path.exists(path):
        shutil.copy2(path, path + ".bak-access")


def set_env(path, key, value, dry):
    lines = read_env(path)
    out, done = [], False
    for ln in lines:
        if re.match(rf"^\s*{re.escape(key)}\s*=", ln):
            if not done:
                out.append(f"{key}={value}")
                done = True
            continue
        out.append(ln)
    if not done:
        out.append(f"{key}={value}")
    if not dry:
        backup(path)
        tmp = path + ".tmp-access"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("\n".join(out) + "\n")
        os.chmod(tmp, os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o600)
        os.replace(tmp, path)


def cfg_disabled(path):
    try:
        d = yaml.safe_load(open(path, encoding="utf-8")) or {}
    except FileNotFoundError:
        return []
    v = (d.get("agent") or {}).get("disabled_toolsets") or []
    return sorted(str(x) for x in (v if isinstance(v, list) else str(v).split(",")) if str(x).strip())


def set_cfg_disabled(path, names, dry):
    """targeted edit of agent.disabled_toolsets: keeps the rest of config.yaml (comments, order) as it is"""
    text = open(path, encoding="utf-8").read()
    m = re.search(r"(?m)^agent:\s*\n((?:[ \t]+.*\n|\s*\n)*)", text)
    if not m:
        raise RuntimeError("config.yaml has no agent: section")
    block = m.group(1)
    ind = (re.match(r"([ \t]+)", block) or [None, "  "])[1]
    val = "[" + ", ".join(names) + "]"
    rx = re.compile(rf"(?m)^{ind}disabled_toolsets:[^\n]*\n(?:{ind}[ \t]+- [^\n]*\n|{ind}- [^\n]*\n)*")
    nb = rx.sub(f"{ind}disabled_toolsets: {val}\n", block, count=1) if rx.search(block) else f"{ind}disabled_toolsets: {val}\n" + block
    new = text[:m.start(1)] + nb + text[m.end(1):]
    chk = (yaml.safe_load(new) or {}).get("agent") or {}
    if sorted(chk.get("disabled_toolsets") or []) != sorted(names):
        raise RuntimeError("config.yaml edit did not verify; nothing written")
    if not dry:
        backup(path)
        tmp = path + ".tmp-access"
        open(tmp, "w", encoding="utf-8").write(new)
        os.chmod(tmp, os.stat(path).st_mode & 0o777)
        os.replace(tmp, path)


def toolsets(agent_dir):
    """basic toolsets of the installed agent (name -> description), read from toolsets.py without importing it"""
    out = {}
    try:
        tree = ast.parse(open(os.path.join(agent_dir, "toolsets.py"), encoding="utf-8").read())
    except Exception:
        return out
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "TOOLSETS" for t in node.targets) and isinstance(node.value, ast.Dict):
            for k, v in zip(node.value.keys, node.value.values):
                if isinstance(k, ast.Constant) and isinstance(v, ast.Call) and getattr(v.func, "id", "") == "_ts" \
                        and not str(k.value).startswith("hermes-"):  # hermes-<platform> are per-channel composites
                    desc = v.args[0].value if v.args and isinstance(v.args[0], ast.Constant) else ""
                    d = re.sub(r"\s+", " ", str(desc)).strip()
                    out[str(k.value)] = d if len(d) <= 160 else d[:157].rstrip() + "…"
    return out


def facts(home, env_lines, agent_dir):
    f = {"host": socket.gethostname().split(".")[0], "kubernetes": [], "ssh": {"keys": [], "hosts": []}, "credentials": [], "github": [], "toolsets": {}}
    kc = os.environ.get("KUBECONFIG", os.path.expanduser("~/.kube/config")).split(":")[0]
    try:
        k = yaml.safe_load(open(kc, encoding="utf-8")) or {}
        cl = {c.get("name"): (c.get("cluster") or {}).get("server", "") for c in k.get("clusters") or []}
        for c in k.get("contexts") or []:
            cx = c.get("context") or {}
            f["kubernetes"].append({"context": c.get("name"), "server": cl.get(cx.get("cluster"), ""), "user": cx.get("user", ""),
                                    "current": c.get("name") == k.get("current-context")})
    except Exception:
        pass
    for pub in sorted(glob.glob(os.path.expanduser("~/.ssh/*.pub"))):
        r = subprocess.run(["ssh-keygen", "-lf", pub], capture_output=True, text=True)
        parts = r.stdout.split()
        if len(parts) >= 3:
            f["ssh"]["keys"].append({"file": os.path.basename(pub)[:-4], "fingerprint": parts[1], "comment": " ".join(parts[2:-1]), "type": parts[-1].strip("()")})
    try:
        for ln in open(os.path.expanduser("~/.ssh/config"), encoding="utf-8"):
            m = re.match(r"^\s*Host\s+(.+)$", ln, re.I)
            if m:
                f["ssh"]["hosts"] += [h for h in m.group(1).split() if "*" not in h]
    except FileNotFoundError:
        pass
    for ln in env_lines:
        m = re.match(r"^\s*([A-Z][A-Z0-9_]+)\s*=\s*(.+)$", ln)
        if m and CRED_RX.search(m.group(1)) and m.group(2).strip().strip('"\''):
            name = m.group(1)
            sysname = next((s for p, s in SYSTEM_HINTS if name.startswith(p)), "")
            f["credentials"].append({"name": name, "system": sysname})
    try:
        gh = yaml.safe_load(open(os.path.expanduser("~/.config/gh/hosts.yml"), encoding="utf-8")) or {}
        f["github"] = [{"host": h, "user": (v or {}).get("user", "")} for h, v in gh.items()]
    except Exception:
        pass
    f["toolsets"] = toolsets(agent_dir)
    try:
        c = yaml.safe_load(open(os.path.join(home, "config.yaml"), encoding="utf-8")) or {}
        f["enabledToolsets"] = [str(x) for x in c.get("toolsets") or []]
        # toolsets per channel (only channels that list real toolsets, not just their default bundle)
        f["platformToolsets"] = {str(k): [str(x) for x in v] for k, v in (c.get("platform_toolsets") or {}).items()
                                 if isinstance(v, list) and any(not str(x).startswith("hermes-") for x in v)}
        f["platforms"] = sorted(str(k) for k, v in (c.get("platforms") or {}).items() if isinstance(v, dict) and v.get("enabled"))
    except Exception:
        f["enabledToolsets"] = []
    return f


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", required=True, help="dedicated clone of the ICC config repo (hard-reset to the remote)")
    ap.add_argument("--file", required=True, help="repo path of access.yaml (as ICC_ACCESS_FILE / <config path>/access.yaml)")
    ap.add_argument("--status", help="repo path of the status file (default: access-status.yaml next to --file)")
    ap.add_argument("--hermes-home", default=os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes")))
    ap.add_argument("--agent-dir", help="Hermes Agent checkout (default: <hermes home>/hermes-agent)")
    ap.add_argument("--restart", default="", help="command that restarts the gateway after a change, e.g. 'systemctl --user restart hermes-gateway'")
    ap.add_argument("--dry-run", action="store_true", help="show what would change; write nothing")
    ap.add_argument("--no-push", action="store_true", help="write the status file but do not commit/push it")
    a = ap.parse_args()
    home = os.path.expanduser(a.hermes_home)
    agent_dir = a.agent_dir or os.path.join(home, "hermes-agent")
    status_rel = a.status or os.path.join(os.path.dirname(a.file), "access-status.yaml")
    repo = os.path.expanduser(a.repo)
    branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    git(repo, "fetch", "-q", "origin")
    git(repo, "reset", "-q", "--hard", f"origin/{branch}")

    try:
        want = yaml.safe_load(open(os.path.join(repo, a.file), encoding="utf-8")) or {}
    except FileNotFoundError:
        want = None
    env_path = os.path.join(home, ".env")
    cfg_path = os.path.join(home, "config.yaml")
    errors, changes = [], []
    tsets = toolsets(agent_dir)

    if want is not None:
        ids = [str(x.get("id")) for x in ((want.get("people") or {}).get("discord") or []) if isinstance(x, dict) and re.fullmatch(r"\d{15,21}", str(x.get("id")))]
        cur = env_get(read_env(env_path), "DISCORD_ALLOWED_USERS")
        cur_ids = [x.strip() for x in (cur or "").split(",") if x.strip()]
        if not ids:
            errors.append("people.discord is empty: not applied (the agent keeps its current allow-list)")
        elif sorted(set(ids)) != sorted(set(cur_ids)):
            set_env(env_path, "DISCORD_ALLOWED_USERS", ",".join(ids), a.dry_run)
            changes.append(f"discord {sorted(set(cur_ids))} -> {sorted(set(ids))}")
        dis = sorted({str(t) for t in ((want.get("agent") or {}).get("disabledToolsets") or [])})
        unknown = [t for t in dis if tsets and t not in tsets]
        if unknown:
            errors.append("unknown toolsets not applied: " + ", ".join(unknown))
            dis = [t for t in dis if t not in unknown]
        if os.path.exists(cfg_path) and dis != cfg_disabled(cfg_path):
            try:
                set_cfg_disabled(cfg_path, dis, a.dry_run)
                changes.append(f"disabled_toolsets {cfg_disabled(cfg_path) if a.dry_run else ''} -> {dis}")
            except Exception as ex:
                errors.append(f"toolsets: {ex}")

    restarted = ""
    if changes and a.restart and not a.dry_run:
        r = subprocess.run(a.restart, shell=True, capture_output=True, text=True, timeout=300)
        restarted = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) if r.returncode == 0 else ""
        if r.returncode:
            errors.append(f"restart failed: {(r.stderr or r.stdout).strip()[:200]}")

    env_lines = read_env(env_path)
    applied = {"discord": sorted(x.strip() for x in (env_get(env_lines, "DISCORD_ALLOWED_USERS") or "").split(",") if x.strip()),
               "disabledToolsets": cfg_disabled(cfg_path)}
    sp = os.path.join(repo, status_rel)
    try:
        old = yaml.safe_load(open(sp, encoding="utf-8")) or {}
    except FileNotFoundError:
        old = {}
    st = {"agent": "Hermes", "applied": applied, "appliedAt": old.get("appliedAt") or "", "restartedAt": restarted or old.get("restartedAt") or "",
          "errors": errors, "facts": facts(home, env_lines, agent_dir)}
    if changes or not st["appliedAt"]:
        st["appliedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print(json.dumps({"changes": changes, "errors": errors, "applied": applied, "dryRun": a.dry_run}))
    if a.dry_run or st == old:
        return 0
    os.makedirs(os.path.dirname(sp) or ".", exist_ok=True)
    with open(sp, "w", encoding="utf-8") as f:
        f.write("# Written by hermes_access_sync.py on the agent host: what is applied and what the agent can reach.\n"
                "# Do not edit; change access on the ICC Access page (access.yaml).\n")
        yaml.safe_dump(st, f, sort_keys=False, allow_unicode=True, width=200)
    if a.no_push:
        return 0
    git(repo, "add", "--", status_rel)
    msg = "access-status: " + ("; ".join(changes) if changes else "agent host report updated")
    git(repo, "-c", "user.name=Hermes access sync", "-c", "user.email=hermes-access-sync@localhost", "commit", "-q", "-m", msg[:200])
    if subprocess.run(["git", "-C", repo, "push", "-q", "origin", f"HEAD:{branch}"], capture_output=True).returncode:
        git(repo, "fetch", "-q", "origin")
        git(repo, "rebase", "-q", f"origin/{branch}")
        git(repo, "push", "-q", "origin", f"HEAD:{branch}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
