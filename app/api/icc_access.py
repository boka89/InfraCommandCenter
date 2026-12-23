# SPDX-License-Identifier: Apache-2.0
"""Who may do what in ICC: roles, AI access, and the people ICC has seen sign in.

access.yaml (Git) holds the rules; membership of directory / SSO groups is learned at sign-in and kept in
/data/people.json (personal data stays on the volume, not in Git).

  people:
    icc:
      default: {role: admin, ai: true}        # everyone who can sign in and matches no rule; role: none = only the rules
      rules:
        - {type: group, name: "CN=IT,OU=Groups,DC=example,DC=com", role: operator, ai: true}
        - {type: user, name: jdoe, role: viewer, ai: false}
      blocked: [old.admin]
"""
import json
import os
import re
import threading
import time

ROLES = ("none", "viewer", "operator", "admin")
USER_RX = re.compile(r"[a-z0-9._@-]{1,64}")
GROUP_RX = re.compile(r"[^\n\r]{2,300}")
DATA = os.environ.get("ICC_DATA_DIR", "/data")
PEOPLE_FILE = os.path.join(DATA, "people.json")
_lock = threading.Lock()
_people = {}


def rank(role):
    return ROLES.index(role) if role in ROLES else 0


def norm(name):
    """group names compare without case and without spaces around the commas of a DN"""
    return re.sub(r"\s*,\s*", ",", str(name or "").strip()).casefold()


def cn(name):
    """CN=IT Team,OU=… -> IT Team"""
    m = re.match(r"(?:cn|ou)=((?:\\.|[^,\\])+)", str(name), re.I)
    return re.sub(r"\\(.)", r"\1", m.group(1)) if m else str(name)


def parse(icc):
    """people.icc of access.yaml -> {default, rules, blocked}. The lists `groups` and `users` of ICC <= 0.6 become
    rules with the default role; a file without a default keeps today's behaviour (everyone is an administrator)."""
    icc = icc if isinstance(icc, dict) else {}
    d = icc.get("default") if isinstance(icc.get("default"), dict) else {}
    role = d.get("role") if d.get("role") in ROLES else "admin"
    default = {"role": role, "ai": bool(d.get("ai", True)) and rank(role) >= 2}
    rules, seen = [], set()

    def add(kind, name, r, ai, extra):
        name = str(name or "").strip()
        name = name.lower() if kind == "user" else name
        key = (kind, norm(name))
        if not name or key in seen or (kind == "user" and not USER_RX.fullmatch(name)):
            return
        seen.add(key)
        rules.append({"type": kind, "name": name, "role": r, "ai": bool(ai) and rank(r) >= 2,
                      **{k: str(extra.get(k) or "") for k in ("added", "by")}})
    for x in icc.get("rules") or []:
        if isinstance(x, dict) and x.get("type") in ("user", "group"):
            # a role that is missing or misspelled gives the least access, never the most
            add(x["type"], x.get("name"), x.get("role") if x.get("role") in ROLES[1:] else "viewer", x.get("ai"), x)
    lrole = role if role != "none" else "viewer"
    for kind, key in (("group", "groups"), ("user", "users")):
        for n in icc.get(key) or []:
            add(kind, n, lrole, default["ai"], {})
    return {"default": default, "rules": rules, "blocked": sorted({str(x).strip().lower() for x in icc.get("blocked") or [] if str(x).strip()})}


def effective(cfg, login, groups, breakglass=False):
    """-> {role, ai, why, by}. A rule for the user wins; otherwise the strongest of the matching group rules; otherwise the default."""
    login = (login or "").lower()
    if breakglass:
        return {"role": "admin", "ai": True, "why": "Break-glass administrator", "by": "deployment"}
    if login in cfg["blocked"]:
        return {"role": "none", "ai": False, "why": "Access removed", "by": "blocked"}
    u = next((r for r in cfg["rules"] if r["type"] == "user" and r["name"] == login), None)
    if u:
        return {"role": u["role"], "ai": u["ai"], "why": "Own rule", "by": "user"}
    mine = {norm(g) for g in groups or []}
    hits = [r for r in cfg["rules"] if r["type"] == "group" and norm(r["name"]) in mine]
    if hits:
        best = max(hits, key=lambda r: rank(r["role"]))
        return {"role": best["role"], "ai": any(r["ai"] for r in hits), "why": "Group " + ", ".join(cn(r["name"]) for r in hits), "by": "group"}
    return {"role": cfg["default"]["role"], "ai": cfg["default"]["ai"], "why": "Everyone else", "by": "default"}


def validate(b, today, by, old):
    """the people.icc part of a save from the Access page -> clean {default, rules, blocked}"""
    d = b.get("default") if isinstance(b.get("default"), dict) else {}
    if d.get("role") not in ROLES:
        raise ValueError("Pick a role for everyone else.")
    known = {(r["type"], norm(r["name"])): r for r in old["rules"]}
    rules, seen = [], set()
    if len(b.get("rules") or []) > 500:
        raise ValueError("Too many rules (500 at most). Use groups.")
    for x in b.get("rules") or []:
        kind, name = x.get("type"), str(x.get("name") or "").strip()
        name = name.lower() if kind == "user" else name
        if kind == "user" and not USER_RX.fullmatch(name):
            raise ValueError(f"\"{name[:60]}\" is not a sign-in name (for example jdoe).")
        if kind == "group" and not GROUP_RX.fullmatch(name):
            raise ValueError("Use the group's distinguished name (CN=…,OU=…,DC=…) or the SSO group name.")
        if kind not in ("user", "group") or x.get("role") not in ROLES[1:]:
            raise ValueError("Every rule needs a user or group and a role.")
        key = (kind, norm(name))
        if key in seen:
            raise ValueError(f"{cn(name)} is in the list twice.")
        seen.add(key)
        o = known.get(key) or {}
        rules.append({"type": kind, "name": name, "role": x["role"], "ai": bool(x.get("ai")) and rank(x["role"]) >= 2,
                      "added": o.get("added") or today, "by": o.get("by") or by})
    blocked = sorted({str(x).strip().lower() for x in b.get("blocked") or []})
    if any(not USER_RX.fullmatch(x) for x in blocked):
        raise ValueError("Blocked users are sign-in names (for example jdoe).")
    return {"default": {"role": d["role"], "ai": bool(d.get("ai")) and rank(d["role"]) >= 2}, "rules": rules, "blocked": blocked}


def describe(old, new):
    """what a save changed, for the changelog"""
    def words(r):
        return r["role"] + (" with AI access" if r["ai"] else "")
    out = []
    a, b = ({(r["type"], norm(r["name"])): r for r in c["rules"]} for c in (old, new))
    if old["default"] != new["default"]:
        out.append("everyone else: " + ("no access" if new["default"]["role"] == "none" else words(new["default"])))
    for k, r in b.items():
        o = a.get(k)
        if not o:
            out.append(f"{r['type']} {cn(r['name'])}: {words(r)}")
        elif (o["role"], o["ai"]) != (r["role"], r["ai"]):
            out.append(f"{r['type']} {cn(r['name'])}: " + ("AI access " + ("granted" if r["ai"] else "revoked") if o["role"] == r["role"] else f"{words(o)} → {words(r)}"))
    out += [f"{r['type']} {cn(r['name'])}: rule removed" for k, r in a.items() if k not in b]
    out += [f"sign-in blocked for {x}" for x in new["blocked"] if x not in old["blocked"]]
    out += [f"sign-in allowed again for {x}" for x in old["blocked"] if x not in new["blocked"]]
    return out


# ------------------------------------------------------------------ people seen at sign-in
def _load():
    if not _people:
        try:
            with open(PEOPLE_FILE, encoding="utf-8") as f:
                _people.update(json.load(f))
        except (FileNotFoundError, ValueError):
            pass
    return _people


def _store():
    tmp = PEOPLE_FILE + ".tmp"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump(_people, f, ensure_ascii=False)
    os.replace(tmp, PEOPLE_FILE)


def remember(login, name, via, groups=(), dn="", mail="", signin=True):
    """keep a user's groups (roles are worked out from them on every request)"""
    with _lock:
        _load()
        k = f"{via}:{login}"
        _people[k] = {"login": login, "name": name, "via": via, "groups": list(groups)[:1000], "dn": dn, "mail": mail,
                      "at": time.time() if signin else (_people.get(k) or {}).get("at", 0)}
        _store()


def person(login, via):
    with _lock:
        return dict(_load().get(f"{via}:{login}") or {})


def people():
    with _lock:
        return [dict(p) for p in _load().values()]
