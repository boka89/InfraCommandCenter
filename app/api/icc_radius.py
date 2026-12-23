# SPDX-License-Identifier: Apache-2.0
"""RADIUS (EAP-TLS, MAB, iPSK) for ICC: configuration model, the bundle for the RADIUS agents, login events and agent health.

Wanted state lives in the config repository:
  radius.yaml          defaults, NAS clients, authorization profiles, ordered policy sets with their rules (Policy > RADIUS policy)
  radius-devices.yaml  per inventory id: enabled, pinned profile, VLAN override (RADIUS tab on the item page)
  endpoints.yaml       endpoints (BYOD) outside inventory.yaml, read here; written by Inventory > Endpoints (icc_onboard.py)
NAS shared secrets are never in Git: typed in ICC they are kept in /data/radius-nas-secrets.json (mode 0600) and reach the
agents only inside the token-protected bundle; otherwise radius.yaml names a key of the Kubernetes Secret / .env file the agents mount.
Identity PSKs (iPSK) are never in Git either: radius.yaml marks a profile `psk: true`, the PSK itself is in
/data/radius-psk.json (mode 0600) and travels to the agents only inside the token-protected bundle.

ICC is a single replica, so it is not in the login path: every RADIUS pod runs icc_radius_agent.py, which pulls the
bundle from the internal listener (:8081 /sd/radius/bundle), keeps the last good copy, and answers FreeRADIUS locally.
"""
import calendar
import hashlib
import hmac
import ipaddress
import json
import os
import re
import threading
import time

import icc_radius_policy as pol

E = os.environ.get
DATA = E("ICC_DATA_DIR", "/data")
SERVER_NAME = (E("ICC_RADIUS_SERVER_NAME", "") or "").strip().lower()
SERVER_CERT_DAYS = max(7, min(int(E("ICC_RADIUS_SERVER_CERT_DAYS", "90") or 90), 730))
EVENTS_MAX = 4 * 1024 * 1024
ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
SECRET_KEY_RE = re.compile(r"[A-Za-z0-9._-]{1,63}")
FILTER_RE = re.compile(r"[\x21-\x7e][\x20-\x7e]{0,63}")
HEAD = "# RADIUS policy: policy sets, rules and authorization profiles (Policy > RADIUS policy in Infra Command Center).\n" \
       "# No secrets here: NAS secrets are keys of the icc-radius-nas Secret (Kubernetes) / ICC_RADIUS_NAS_* (.env), read by the\n" \
       "# RADIUS agents; identity PSKs stay on ICC's data volume.\n"
DEV_HEAD = "# Per-device RADIUS settings (the RADIUS tab on each inventory item). Keys are inventory / endpoint ids.\n"
_lock = threading.Lock()
_agents = {}


def token():
    t = (E("ICC_RADIUS_AGENT_TOKEN", "") or "").strip()
    f = E("ICC_RADIUS_AGENT_TOKEN_FILE", "")
    if not t and f:
        try:
            t = open(f).read().strip()
        except OSError:
            t = ""
    return t


def enabled():
    return bool(token())


def check_token(header):
    t = token()
    got = (header or "").removeprefix("Bearer ").strip()
    return bool(t) and hmac.compare_digest(t.encode(), got.encode())


# ------------------------------------------------------------------ configuration (radius.yaml, radius-devices.yaml)
def _legacy(raw, defaults):
    """radius.yaml before policy sets (a flat `policies:` list) -> one Default policy set (EAP-TLS only, as before),
    each old rule becoming a rule plus an authorization profile of the same id"""
    profiles, rules = [], []
    for p in raw.get("policies") or []:
        if not isinstance(p, dict) or not p.get("id"):
            continue
        prof = {"id": str(p["id"]), "name": p.get("name") or p["id"], "action": p.get("action") or "accept"}
        prof.update({k: p[k] for k in ("vlan", "filterId", "sessionTimeout") if p.get(k)})
        profiles.append(prof)
        rules.append({"id": str(p["id"]), "name": p.get("name") or p["id"], "enabled": p.get("enabled") is not False,
                      "match": p.get("match") if isinstance(p.get("match"), dict) else {}, "profile": str(p["id"])})
    # an upgraded policy stays EAP-TLS only; a new one allows MAB too (only MACs listed under Endpoints get in)
    methods = ["eap-tls"] if rules or raw.get("policies") is not None else ["eap-tls", "mab"]
    sets = [{"id": "default", "name": "Default", "enabled": True, "match": {}, "methods": methods, "unknownMac": "reject",
             "rules": rules, "default": pol.PERMIT if defaults["unmatched"] == "accept" else pol.DENY}]
    return profiles, sets


def normalize(raw):
    raw = raw if isinstance(raw, dict) else {}
    d = raw.get("defaults") if isinstance(raw.get("defaults"), dict) else {}
    defaults = {"unmatched": d.get("unmatched") if d.get("unmatched") in ("accept", "reject") else "reject",
                "staleCrl": d.get("staleCrl") if d.get("staleCrl") in ("accept", "reject") else "reject"}
    if isinstance(raw.get("policySets"), list):
        profiles = [x for x in (raw.get("profiles") or []) if isinstance(x, dict) and x.get("id")]
        sets = [x for x in raw["policySets"] if isinstance(x, dict) and x.get("id")]
    else:
        profiles, sets = _legacy(raw, defaults)
    for s in sets:
        s.setdefault("methods", ["eap-tls"])
        s.setdefault("rules", [])
        s.setdefault("default", pol.DENY)
    return {"defaults": defaults, "nasClients": [x for x in (raw.get("nasClients") or []) if isinstance(x, dict)],
            "profiles": profiles, "policySets": sets}


def all_profiles(cfg):
    return {**pol.BUILTIN_PROFILES, **{p["id"]: p for p in cfg["profiles"]}}


def rule_ids(cfg):
    return {r.get("id") for s in cfg["policySets"] for r in s.get("rules") or []}


def normalize_devices(raw):
    raw = raw if isinstance(raw, dict) else {}
    devs = raw.get("devices") if isinstance(raw.get("devices"), dict) else {}
    out = {}
    for k, v in devs.items():
        if isinstance(v, dict):
            v = dict(v)
            if v.get("policy") and not v.get("profile"):  # older files pinned a rule; rules and profiles share ids after migration
                v["profile"] = v.pop("policy")
            v.pop("policy", None)
            out[str(k)] = v
    return {"devices": out}


def _strs(v, n=50, ln=64):
    if v is None or v == "":
        return []
    if not isinstance(v, list):
        raise ValueError("Conditions are lists of values.")
    out = []
    for x in v[:n]:
        s = str(x).strip()
        if s and len(s) <= ln and s not in out:
            out.append(s)
    return out


def _int(v, lo, hi, what):
    if v in (None, "", 0, "0"):
        return 0
    try:
        i = int(v)
    except (TypeError, ValueError):
        raise ValueError(f"{what}: a whole number.")
    if not lo <= i <= hi:
        raise ValueError(f"{what}: {lo} to {hi}.")
    return i


def _id(v, what):
    i = str(v or "").strip().lower()
    if not ID_RE.fullmatch(i):
        raise ValueError(f"{what} id: lowercase letters, digits and hyphens (up to 40).")
    return i


def _name(v, fallback):
    return re.sub(r"[\r\n\t]+", " ", str(v or "")).strip()[:80] or fallback


def _match(m, keys, device_ids):
    m = m if isinstance(m, dict) else {}
    match = {k: _strs(m.get(k)) for k in keys if _strs(m.get(k))}
    hole = next((k for k in keys if k in m and not match.get(k)), None)
    if hole:  # dropping it would silently make the rule match everything
        raise ValueError(f"The condition {hole} has no value. Choose one or remove the condition.")
    bad = [x for x in match.get("methods", []) if x not in pol.METHODS]
    if bad:
        raise ValueError(f"Authentication method {bad[0]}: EAP-TLS or MAB.")
    bad = [n for n in match.get("nas", []) if n not in device_ids]
    if bad:
        raise ValueError(f"NAS {bad[0]} is not in the inventory.")
    return match


PSK_RE = re.compile(r"[\x20-\x7e]{8,63}|[0-9A-Fa-f]{64}")


def validate_profiles(items):
    """authorization profiles; a PSK itself never goes to Git (only psk: true), the API keeps it in the PSK store"""
    if not isinstance(items, list) or len(items) > 200:
        raise ValueError("profiles")
    out, seen = [], set(pol.BUILTIN_PROFILES)
    for p in items:
        if not isinstance(p, dict):
            raise ValueError("profile")
        pid = _id(p.get("id"), "Profile")
        if pid in seen:
            raise ValueError(f"Profile id {pid} is used twice (permit and deny are built in).")
        seen.add(pid)
        action = str(p.get("action") or "accept")
        if action not in pol.ACTIONS:
            raise ValueError("Access type: accept or reject.")
        q = {"id": pid, "name": _name(p.get("name"), pid), "action": action}
        desc = _name(p.get("description"), "")
        if desc:
            q["description"] = desc
        if action == "accept":
            fid = str(p.get("filterId") or "").strip()
            if fid and not FILTER_RE.fullmatch(fid):
                raise ValueError("Filter-Id: printable ASCII, up to 64 characters.")
            vlan = _int(p.get("vlan"), 1, 4094, "VLAN")
            st = _int(p.get("sessionTimeout"), 60, 604800, "Session timeout (seconds)")
            q.update({k: v for k, v in (("vlan", vlan), ("filterId", fid), ("sessionTimeout", st)) if v})
            if p.get("psk"):
                q["psk"] = True
        out.append(q)
    return out


def validate_policy_sets(items, device_ids, profile_ids):
    if not isinstance(items, list) or not 1 <= len(items) <= 50:
        raise ValueError("Keep at least one policy set (the Default one).")
    out, seen, rseen = [], set(), set()
    for s in items:
        if not isinstance(s, dict):
            raise ValueError("policy set")
        sid = _id(s.get("id"), "Policy set")
        if sid in seen:
            raise ValueError(f"Policy set id {sid} is used twice.")
        seen.add(sid)
        methods = [m for m in _strs(s.get("methods")) if m in pol.METHODS]
        if not methods:
            raise ValueError(f"Policy set {sid}: allow EAP-TLS, MAB or both.")
        rules = []
        for r in (s.get("rules") or [])[:200]:
            if not isinstance(r, dict):
                raise ValueError("rule")
            rid = _id(r.get("id"), "Rule")
            if rid in rseen:
                raise ValueError(f"Rule id {rid} is used twice.")
            rseen.add(rid)
            prof = str(r.get("profile") or "")
            if prof not in profile_ids:
                raise ValueError(f"Rule {rid}: pick an authorization profile.")
            rules.append({"id": rid, "name": _name(r.get("name"), rid), "enabled": r.get("enabled") is not False,
                          "match": _match(r.get("match"), pol.MATCH_KEYS, device_ids), "profile": prof})
        default = str(s.get("default") or pol.DENY)
        if default not in profile_ids:
            raise ValueError(f"Policy set {sid}: the default result must be an authorization profile.")
        unknown = "continue" if s.get("unknownMac") == "continue" else "reject"
        q = {"id": sid, "name": _name(s.get("name"), sid), "enabled": s.get("enabled") is not False,
             "match": _match(s.get("match"), pol.SET_MATCH_KEYS, device_ids), "methods": methods, "unknownMac": unknown,
             "rules": rules, "default": default}
        desc = _name(s.get("description"), "")
        if desc:
            q["description"] = desc
        out.append(q)
    return out


def validate_nas(items, nodes):
    if not isinstance(items, list) or len(items) > 500:
        raise ValueError("nasClients")
    byid = {n.get("id"): n for n in nodes}
    out, seen, ips = [], set(), set()
    for x in items:
        if not isinstance(x, dict):
            raise ValueError("NAS")
        dev = str(x.get("device") or "")
        if dev not in byid:
            raise ValueError("A NAS client must be an inventory device (switch, access point, firewall).")
        if dev in seen:
            raise ValueError(f"{dev} is listed twice.")
        seen.add(dev)
        ip = str(x.get("ip") or byid[dev].get("ip") or "").strip()
        try:
            net = ipaddress.ip_network(ip, strict=False)
        except ValueError:
            raise ValueError(f"{dev}: give the IP address (or subnet) the RADIUS requests come from.")
        if str(net) in ips:
            raise ValueError(f"{ip} is used by two NAS clients.")
        ips.add(str(net))
        key = str(x.get("secret") or dev).strip()
        if not SECRET_KEY_RE.fullmatch(key):
            raise ValueError("Secret key name: letters, digits, dots, hyphens and underscores.")
        out.append({"device": dev, "ip": ip, "secret": key})
    return out


def validate_device(b, profile_ids):
    enabled_ = b.get("enabled") is not False
    p = str(b.get("profile") or b.get("policy") or "").strip()
    if p and p not in profile_ids:
        raise ValueError("Pick an existing authorization profile (or none to follow the policy sets).")
    vlan = _int(b.get("vlan"), 1, 4094, "VLAN")
    out = {"enabled": enabled_}
    if p:
        out["profile"] = p
    if vlan:
        out["vlan"] = vlan
    return out


def group_chain(groups, gid):
    """[gid, parent, grandparent, ...] in a flat group tree [{id, parent}]"""
    by, out = {g.get("id"): g for g in groups or []}, []
    while gid and gid in by and gid not in out:
        out.append(gid)
        gid = by[gid].get("parent") or ""
    return out


def device_index(inv_nodes, endpoints):
    """every id RADIUS can authenticate: inventory nodes + endpoints (type 'endpoint', with MAC and identity group)"""
    out = {}
    for n in inv_nodes:
        if n.get("id"):
            out[n["id"]] = {"name": n.get("name") or n["id"], "type": n.get("type") or "", "site": n.get("site") or "", "kind": "node"}
    for e in endpoints:
        if isinstance(e, dict) and e.get("id") and e["id"] not in out:
            out[e["id"]] = {"name": e.get("name") or e["id"], "type": "endpoint", "site": e.get("site") or "", "kind": "endpoint",
                            "owner": e.get("owner") or "", "mac": pol.norm_mac(e.get("mac")), "group": e.get("group") or ""}
    return out


# ------------------------------------------------------------------ identity PSKs (data volume, never Git)
def _psk_file():
    return os.path.join(DATA, "radius-psk.json")


def psk_load():
    try:
        with open(_psk_file(), encoding="utf-8") as f:
            d = json.load(f)
        return {str(k): str(v) for k, v in d.items() if isinstance(v, str)} if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def psk_set(updates, keep):
    """updates: {profile: psk}; keep: profile ids that may keep a PSK (others are dropped)"""
    for k, v in updates.items():
        if not PSK_RE.fullmatch(v):
            raise ValueError(f"Profile {k}: a PSK is 8 to 63 printable characters (or 64 hex digits).")
    with _lock:
        cur = {k: v for k, v in psk_load().items() if k in keep}
        cur.update(updates)
        os.makedirs(DATA, exist_ok=True)
        fd = os.open(_psk_file() + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(cur, fh)
        os.replace(_psk_file() + ".tmp", _psk_file())
    return cur


# ------------------------------------------------------------------ NAS shared secrets (data volume, never Git)
NAS_SECRET_RE = re.compile(r"[\x20-\x7e]{6,128}")


def _nas_file():
    return os.path.join(DATA, "radius-nas-secrets.json")


def nas_secrets_load():
    """{device id: shared secret} typed on Policy > Network devices; the agents get them inside the bundle"""
    try:
        with open(_nas_file(), encoding="utf-8") as f:
            d = json.load(f)
        return {str(k): str(v) for k, v in d.items() if isinstance(v, str)} if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def nas_secret_check(dev, v):
    if not NAS_SECRET_RE.fullmatch(v) or v != v.strip():
        raise ValueError(f"{dev}: a shared secret is 6 to 128 printable characters, no spaces at either end.")


def nas_secrets_set(updates, keep):
    """updates: {device: secret}; keep: devices that may keep a secret (the NAS clients; others are dropped)"""
    for k, v in updates.items():
        nas_secret_check(k, v)
    with _lock:
        cur = {k: v for k, v in nas_secrets_load().items() if k in keep}
        cur.update(updates)
        os.makedirs(DATA, exist_ok=True)
        fd = os.open(_nas_file() + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(cur, fh)
        os.replace(_nas_file() + ".tmp", _nas_file())
    return cur


def nas_secrets_mtime():
    try:
        return os.path.getmtime(_nas_file())
    except OSError:
        return 0


def psk_mtime():
    try:
        return os.path.getmtime(_psk_file())
    except OSError:
        return 0


# ------------------------------------------------------------------ bundle (what the agents pull)
def build_bundle(cfg, devcfg, devices, records, crl, ca_pems, netmap=None, renew=None, egroups=None, ngroups=None, psk=None,
                 nas_secrets=None):
    """netmap: {id: {group, role, name}} from netgroups.yaml; egroups / ngroups: the endpoint identity group tree and
    the network device group tree (flat [{id, parent}]); psk: {profile id: PSK} from the data volume;
    renew: agent names ICC asked to re-key their server certificate"""
    devs, macs = {}, {}
    for did, info in devices.items():
        s = devcfg["devices"].get(did) or {}
        nm = (netmap or {}).get(did) or {}
        row = {"name": nm.get("name") or info["name"], "type": info["type"], "site": info["site"], "enabled": s.get("enabled") is not False}
        if s.get("profile"):
            row["profile"] = s["profile"]
        if s.get("vlan"):
            row["vlan"] = s["vlan"]
        if nm.get("group"):
            row["group"] = nm["group"]
            row["groups"] = group_chain(ngroups, nm["group"])
        if nm.get("role"):
            row["role"] = nm["role"]
        if info.get("kind") == "endpoint":
            row["identityGroups"] = group_chain(egroups, info.get("group"))
            if info.get("mac"):
                row["mac"] = info["mac"]
                macs[info["mac"]] = did
        devs[did] = row
    certs = {}
    for r in records:
        certs[pol.norm_serial(r.get("serial"))] = {"device": r.get("device") or "", "status": r.get("status") or "active",
                                                    "notAfter": r.get("notAfter") or "", "kind": r.get("kind") or "client"}
    nas = []
    for n in cfg["nasClients"]:
        g = ((netmap or {}).get(n["device"]) or {}).get("group") or ""
        row = dict(n, name=(devices.get(n["device"]) or {}).get("name") or n["device"], groups=group_chain(ngroups, g))
        if (nas_secrets or {}).get(n["device"]):
            row["sharedSecret"] = nas_secrets[n["device"]]  # typed in ICC; else the agent reads the key `secret` from its mounted Secret
        nas.append(row)
    pids = {p["id"] for p in cfg["profiles"] if p.get("psk")}
    body = {"version": 1, "schema": 2, "serverName": SERVER_NAME, "defaults": cfg["defaults"],
            "serverRenew": sorted(renew or []), "nas": nas,
            "profiles": cfg["profiles"], "policySets": cfg["policySets"], "devices": devs, "macs": macs, "certs": certs,
            "psk": {k: v for k, v in (psk or {}).items() if k in pids},
            "crl": {"thisUpdate": (crl or {}).get("thisUpdate", ""), "nextUpdate": (crl or {}).get("nextUpdate", ""),
                    "serials": sorted(pol.norm_serial(s) for s in (crl or {}).get("serials") or [])},
            "ca": {"root": ca_pems.get("root", ""), "intermediate": ca_pems.get("intermediate", "")}}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    etag = '"' + hashlib.sha256(raw).hexdigest()[:32] + '"'
    return dict(body, etag=etag, generatedAt=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())), etag


# ------------------------------------------------------------------ login events + agent health (data volume, not Git)
def _events_file():
    return os.path.join(DATA, "radius-events.jsonl")


def _agents_file():
    return os.path.join(DATA, "radius-agents.json")


def add_events(agent, events):
    keep = ("at", "decision", "reason", "device", "policy", "serial", "nas", "ssid", "mac", "cn", "vlan", "method", "policySet",
            "rule", "profile")
    lines = []
    for ev in (events or [])[:2000]:
        if isinstance(ev, dict):
            e = {k: str(ev.get(k))[:200] for k in keep if ev.get(k) not in (None, "")}
            e["agent"] = agent
            lines.append(json.dumps(e, separators=(",", ":")))
    if not lines:
        return 0
    with _lock:
        f = _events_file()
        os.makedirs(os.path.dirname(f), exist_ok=True)
        with open(f, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        if os.path.getsize(f) > EVENTS_MAX:
            with open(f, "rb") as fh:
                fh.seek(-EVENTS_MAX // 2, os.SEEK_END)
                tail = fh.read().split(b"\n", 1)[-1]
            with open(f + ".tmp", "wb") as fh:
                fh.write(tail)
            os.replace(f + ".tmp", f)
    return len(lines)


def read_events(device="", n=200):
    try:
        with open(_events_file(), "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 1024 * 1024))
            data = fh.read().decode(errors="replace").splitlines()
    except FileNotFoundError:
        return []
    out = []
    for line in reversed(data):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if device and e.get("device") != device:
            continue
        out.append(e)
        if len(out) >= n:
            break
    return out


def agent_seen(agent, status):
    agent = re.sub(r"[^A-Za-z0-9._-]", "", str(agent or ""))[:63] or "agent"
    keep = ("bundle", "bundleAt", "bundleError", "crlNextUpdate", "serverCertNotAfter", "nasClients", "missingSecrets",
            "accepts", "rejects", "version", "radiusRunning")
    st = {k: status.get(k) for k in keep if k in status} if isinstance(status, dict) else {}
    st["seenAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with _lock:
        _load_agents()
        _agents[agent] = st
        try:
            with open(_agents_file() + ".tmp", "w") as fh:
                json.dump(_agents, fh)
            os.replace(_agents_file() + ".tmp", _agents_file())
        except OSError:
            pass
    return agent


def _load_agents():
    if _agents:
        return
    try:
        _agents.update(json.load(open(_agents_file())))
    except (OSError, ValueError):
        pass


def agents(current_etag=""):
    with _lock:
        _load_agents()
        now = time.time()
        out = []
        for name, st in sorted(_agents.items()):
            age = now - _epoch(st.get("seenAt", ""))
            out.append(dict(st, name=name, online=age < 120, current=bool(current_etag) and st.get("bundle") == current_etag))
        return out


def _epoch(iso):
    try:
        return calendar.timegm(time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        return 0
