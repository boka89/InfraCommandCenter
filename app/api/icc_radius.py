# SPDX-License-Identifier: Apache-2.0
"""RADIUS (EAP-TLS) for ICC: configuration model, the bundle for the RADIUS agents, login events and agent health.

Wanted state lives in the config repository:
  radius.yaml          defaults, NAS clients, ordered policies (Policy > RADIUS pages)
  radius-devices.yaml  per inventory id: enabled, policy override, VLAN override (RADIUS tab on the item page)
  endpoints.yaml       endpoints (BYOD) outside inventory.yaml, read here; written by Inventory > Endpoints (icc_onboard.py)
NAS shared secrets are never in Git: radius.yaml names a key of the Kubernetes Secret / .env file the agents mount.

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
HEAD = "# RADIUS policy for EAP-TLS (Policy > RADIUS in Infra Command Center). No secrets here: NAS secrets are keys of the\n" \
       "# icc-radius-nas Secret (Kubernetes) / ICC_RADIUS_NAS_* (.env), read by the RADIUS agents.\n"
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
def normalize(raw):
    raw = raw if isinstance(raw, dict) else {}
    d = raw.get("defaults") if isinstance(raw.get("defaults"), dict) else {}
    return {"defaults": {"unmatched": d.get("unmatched") if d.get("unmatched") in ("accept", "reject") else "reject",
                         "staleCrl": d.get("staleCrl") if d.get("staleCrl") in ("accept", "reject") else "reject"},
            "nasClients": [x for x in (raw.get("nasClients") or []) if isinstance(x, dict)],
            "policies": [x for x in (raw.get("policies") or []) if isinstance(x, dict)]}


def normalize_devices(raw):
    raw = raw if isinstance(raw, dict) else {}
    devs = raw.get("devices") if isinstance(raw.get("devices"), dict) else {}
    return {"devices": {str(k): v for k, v in devs.items() if isinstance(v, dict)}}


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


def validate_policies(items, device_ids):
    if not isinstance(items, list) or len(items) > 200:
        raise ValueError("policies")
    out, seen = [], set()
    for p in items:
        if not isinstance(p, dict):
            raise ValueError("policy")
        pid = str(p.get("id") or "").strip().lower()
        if not ID_RE.fullmatch(pid):
            raise ValueError("Rule id: lowercase letters, digits and hyphens (up to 40).")
        if pid in seen:
            raise ValueError(f"Rule id {pid} is used twice.")
        seen.add(pid)
        name = re.sub(r"[\r\n\t]+", " ", str(p.get("name") or "")).strip()[:80] or pid
        action = str(p.get("action") or "accept")
        if action not in pol.ACTIONS:
            raise ValueError("Action: accept or reject.")
        m = p.get("match") if isinstance(p.get("match"), dict) else {}
        match = {k: _strs(m.get(k)) for k in pol.MATCH_KEYS if _strs(m.get(k))}
        bad = [n for n in match.get("nas", []) if n not in device_ids]
        if bad:
            raise ValueError(f"NAS {bad[0]} is not in the inventory.")
        fid = str(p.get("filterId") or "").strip()
        if fid and not FILTER_RE.fullmatch(fid):
            raise ValueError("Filter-Id: printable ASCII, up to 64 characters.")
        q = {"id": pid, "name": name, "enabled": p.get("enabled") is not False, "match": match, "action": action}
        if action == "accept":
            vlan = _int(p.get("vlan"), 1, 4094, "VLAN")
            st = _int(p.get("sessionTimeout"), 60, 604800, "Session timeout (seconds)")
            q.update({k: v for k, v in (("vlan", vlan), ("filterId", fid), ("sessionTimeout", st)) if v})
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


def validate_device(b, policy_ids):
    enabled_ = b.get("enabled") is not False
    p = str(b.get("policy") or "").strip()
    if p and p not in policy_ids:
        raise ValueError("Pick an existing rule (or none to use the ordered rules).")
    vlan = _int(b.get("vlan"), 1, 4094, "VLAN")
    out = {"enabled": enabled_}
    if p:
        out["policy"] = p
    if vlan:
        out["vlan"] = vlan
    return out


def device_index(inv_nodes, endpoints):
    """every id RADIUS can authenticate: inventory nodes + endpoints (type 'endpoint')"""
    out = {}
    for n in inv_nodes:
        if n.get("id"):
            out[n["id"]] = {"name": n.get("name") or n["id"], "type": n.get("type") or "", "site": n.get("site") or "", "kind": "node"}
    for e in endpoints:
        if isinstance(e, dict) and e.get("id") and e["id"] not in out:
            out[e["id"]] = {"name": e.get("name") or e["id"], "type": "endpoint", "site": e.get("site") or "", "kind": "endpoint",
                            "owner": e.get("owner") or ""}
    return out


# ------------------------------------------------------------------ bundle (what the agents pull)
def build_bundle(cfg, devcfg, devices, records, crl, ca_pems, netmap=None, renew=None):
    """netmap: {id: {group, role, name}} from netgroups.yaml (what RADIUS policies can match on);
    renew: agent names ICC asked to re-key their server certificate"""
    devs = {}
    for did, info in devices.items():
        s = devcfg["devices"].get(did) or {}
        nm = (netmap or {}).get(did) or {}
        devs[did] = {"name": info["name"], "type": info["type"], "site": info["site"], "enabled": s.get("enabled") is not False,
                     **({"policy": s["policy"]} if s.get("policy") else {}), **({"vlan": s["vlan"]} if s.get("vlan") else {}),
                     **({"group": nm["group"]} if nm.get("group") else {}), **({"role": nm["role"]} if nm.get("role") else {}),
                     **({"name": nm["name"]} if nm.get("name") else {})}
    certs = {}
    for r in records:
        certs[pol.norm_serial(r.get("serial"))] = {"device": r.get("device") or "", "status": r.get("status") or "active",
                                                    "notAfter": r.get("notAfter") or "", "kind": r.get("kind") or "client"}
    body = {"version": 1, "serverName": SERVER_NAME, "defaults": cfg["defaults"],
            "serverRenew": sorted(renew or []),
            "nas": [dict(n, name=(devices.get(n["device"]) or {}).get("name") or n["device"]) for n in cfg["nasClients"]],
            "policies": cfg["policies"], "devices": devs, "certs": certs,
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
    keep = ("at", "decision", "reason", "device", "policy", "serial", "nas", "ssid", "mac", "cn", "vlan")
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
