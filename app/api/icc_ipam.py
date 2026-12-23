"""ICC IPAM: VLANs, subnets, DHCP scopes and reservations.

The plan lives in Git (networks.yaml). UniFi controllers fill in the live state (networks, clients, fixed IPs);
differences are reported as drift. Drift can be pushed to UniFi (Git -> controller) or adopted into Git
(controller -> Git). Nothing is ever deleted on a controller.

networks.yaml:
  controllers:
    - id: hq                    # referenced by networks[].controller
      site: hq                  # structure.yaml site id
      type: unifi-os            # unifi-os (UDM/UCG/Cloud Key, API key) | unifi-network (self-hosted Network app, :8443)
      url: https://10.10.0.1
      unifiSite: default
      apiKeyEnv: ICC_UNIFI_HQ_API_KEY        # or userEnv/passEnv (names must start with ICC_UNIFI_)
      write: true               # allow "Push to UniFi"
  networks:
    - id: vl20-servers
      controller: hq
      name: VL20-Servers        # UniFi network name
      vlan: 20                  # omit / 0 for the untagged default network
      subnet: 10.10.20.0/24
      gateway: 10.10.20.1
      purpose: corporate        # corporate | guest
      desc: Servers
      dhcp: {enabled: true, start: 10.10.20.100, stop: 10.10.20.250, domain: example.com}
      reservations:
        - {ip: 10.10.20.10, mac: "aa:bb:cc:dd:ee:ff", name: NAS01}
"""
import hashlib
import http.cookiejar
import ipaddress
import json
import os
import ssl
import threading
import time
import urllib.request

import icc_tls

CACHE_TTL = 30
_cache = {}
_lock = threading.Lock()


def _ip(s):
    try:
        return ipaddress.ip_address(str(s).strip())
    except ValueError:
        return None


def _net(s):
    try:
        return ipaddress.ip_network(str(s).strip(), strict=False)
    except ValueError:
        return None


def _between(ip, a, b):
    return bool(ip and a and b and ip.version == a.version == b.version and a <= ip <= b)


def _mac(s):
    return str(s or "").strip().lower().replace("-", ":")


class Unifi:
    def __init__(self, c):
        self.c = c
        self.type = c.get("type") or "unifi-os"
        self.url = str(c.get("url") or "").rstrip("/")
        self.site = c.get("unifiSite") or "default"
        env = lambda k: os.environ.get(c[k], "") if str(c.get(k) or "").startswith("ICC_UNIFI_") else ""
        self.key, self.user, self.pw = env("apiKeyEnv"), env("userEnv"), env("passEnv")
        self.ctx = icc_tls.context()
        if not c.get("verifyTls"):  # controllers usually run a self-signed certificate
            self.ctx.check_hostname = False
            self.ctx.verify_mode = ssl.CERT_NONE
        self.jar = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(urllib.request.HTTPSHandler(context=self.ctx), urllib.request.HTTPCookieProcessor(self.jar))
        self.csrf = None
        self.logged_in = False

    def _base(self):
        return self.url + ("/proxy/network" if self.type == "unifi-os" else "")

    def _req(self, method, url, body=None):
        h = {"Accept": "application/json", "Content-Type": "application/json"}
        if self.key:
            h["X-API-KEY"] = self.key
        if self.csrf:
            h["X-CSRF-Token"] = self.csrf
        r = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), headers=h, method=method)
        with self.op.open(r, timeout=float(os.environ.get("ICC_UNIFI_TIMEOUT", "10"))) as resp:
            if resp.headers.get("X-CSRF-Token"):
                self.csrf = resp.headers["X-CSRF-Token"]
            return json.loads(resp.read() or b"{}")

    def login(self):
        if self.key or self.logged_in:
            return
        if not (self.user and self.pw):
            raise RuntimeError("no sign-in set. Give its apiKeyEnv, or userEnv and passEnv, in networks.yaml and set those variables")
        path = "/api/auth/login" if self.type == "unifi-os" else "/api/login"
        self._req("POST", self.url + path, {"username": self.user, "password": self.pw, "remember": False})
        self.logged_in = True

    def call(self, method, path, body=None):
        self.login()
        d = self._req(method, f"{self._base()}/api/s/{self.site}/{path}", body)
        if isinstance(d, dict) and (d.get("meta") or {}).get("rc") not in (None, "ok"):
            raise RuntimeError(f"UniFi {path}: {(d.get('meta') or {}).get('msg')}")
        return d.get("data", []) if isinstance(d, dict) else d


def load_live(ctrl):
    """networks, online clients and known clients (fixed IPs) of one controller, cached for CACHE_TTL s"""
    cid = ctrl.get("id")
    with _lock:
        hit = _cache.get(cid)
        if hit and time.time() - hit["t"] < CACHE_TTL:
            return hit
    out = {"t": time.time(), "error": None, "networks": [], "clients": [], "users": []}
    try:
        u = Unifi(ctrl)
        out["networks"] = u.call("GET", "rest/networkconf")
        out["clients"] = u.call("GET", "stat/sta")
        out["users"] = u.call("GET", "rest/user")
    except Exception as ex:  # noqa: BLE001 — the page still shows the Git plan
        out["error"] = (str(ex) if type(ex) is RuntimeError else f"{type(ex).__name__}: {ex}")[:300]
    with _lock:
        _cache[cid] = out
    return out


def invalidate(cid=None):
    with _lock:
        if cid:
            _cache.pop(cid, None)
        else:
            _cache.clear()


def _live_net(live, n):
    """the UniFi network a planned network maps to: by VLAN (0 = untagged), then by name"""
    lans = [x for x in live["networks"] if x.get("purpose") in ("corporate", "guest")]
    v = int(n.get("vlan") or 0)
    for x in lans:
        if (int(x.get("vlan") or 0) if x.get("vlan_enabled") else 0) == v:
            return x
    return next((x for x in lans if x.get("name") == n.get("name")), None)


def _dhcp(n):
    """the DHCP range of a planned network. A range alone means DHCP is on; "end" is accepted for "stop"."""
    d = n.get("dhcp")
    d = dict(d) if isinstance(d, dict) else {}
    if d.get("end") and not d.get("stop"):
        d["stop"] = d.pop("end")
    if "enabled" not in d and d.get("start") and d.get("stop"):
        d["enabled"] = True
    return d


def _want(n):
    """the UniFi fields the plan prescribes"""
    net, gw, d = _net(n.get("subnet")), n.get("gateway"), _dhcp(n)
    w = {"name": n.get("name"), "vlan": int(n.get("vlan") or 0)}
    if net:
        w["ip_subnet"] = f"{gw or next(net.hosts())}/{net.prefixlen}"
    if "enabled" in d:
        w["dhcpd_enabled"] = bool(d["enabled"])
    for k, uk in (("start", "dhcpd_start"), ("stop", "dhcpd_stop"), ("domain", "domain_name")):
        if k in d:
            w[uk] = str(d[k] or "")
    return w


def _have(x):
    return {"name": x.get("name"), "vlan": int(x.get("vlan") or 0) if x.get("vlan_enabled") else 0, "ip_subnet": x.get("ip_subnet"),
            "dhcpd_enabled": bool(x.get("dhcpd_enabled")), "dhcpd_start": x.get("dhcpd_start") or "", "dhcpd_stop": x.get("dhcpd_stop") or "",
            "domain_name": x.get("domain_name") or ""}


LABEL = {"name": "Name", "vlan": "VLAN", "ip_subnet": "Gateway/subnet", "dhcpd_enabled": "DHCP", "dhcpd_start": "DHCP start",
         "dhcpd_stop": "DHCP stop", "domain_name": "Domain"}


def _fmt(v):
    return "(empty)" if v in (None, "") else ("on" if v is True else "off" if v is False else str(v))


def _cid(*parts):
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:12]


def build(plan, inventory_nodes):
    """-> {controllers, networks, unplanned, changes} for the UI"""
    ctrls = {c["id"]: c for c in plan.get("controllers") or [] if c.get("id")}
    lives = {cid: load_live(c) for cid, c in ctrls.items()}
    inv = [(n, _ip(n.get("ip"))) for n in inventory_nodes if n.get("ip")]
    nets, changes, used_live = [], [], set()
    for n in plan.get("networks") or []:
        c = ctrls.get(n.get("controller")) or {}
        live = lives.get(c.get("id")) or {"networks": [], "clients": [], "users": [], "error": "no controller"}
        net = _net(n.get("subnet"))
        x = _live_net(live, n) if not live["error"] else None
        if x:
            used_live.add((c.get("id"), x.get("_id")))
        d = _dhcp(n)
        ds, de = (_ip(d.get("start")), _ip(d.get("stop"))) if d.get("enabled") else (None, None)  # no pool when DHCP is off
        drift = []
        if x:
            want, have = _want(n), _have(x)
            for k, v in want.items():
                if have.get(k) != v:
                    drift.append({"field": LABEL[k], "key": k, "git": v, "live": have.get(k)})
        elif not live["error"]:
            drift.append({"field": "Network", "key": "_missing", "git": n.get("name"), "live": None})
        # leases: online clients in this network, known clients with a fixed IP, planned reservations
        res = {_mac(r.get("mac")): r for r in n.get("reservations") or [] if r.get("mac")}
        rows, seen = {}, set()
        nid = x.get("_id") if x else None
        for cl in live["clients"]:
            ip = _ip(cl.get("ip"))
            if not ip or not net or ip not in net:
                continue
            m = _mac(cl.get("mac"))
            seen.add(m)
            fixed = bool(cl.get("use_fixedip"))
            rows[m] = {"ip": str(ip), "name": cl.get("name") or cl.get("hostname") or "", "hostname": cl.get("hostname") or "", "mac": m,
                       "device": " · ".join(p for p in [cl.get("last_uplink_name") or "", f"port {cl['sw_port']}" if cl.get("sw_port") else "",
                                                        "wired" if cl.get("is_wired") else "Wi-Fi"] if p),
                       "online": True, "type": "reserved" if fixed or m in res else ("dynamic" if _between(ip, ds, de) else "static")}
        for us in live["users"]:
            if not us.get("use_fixedip") or (nid and us.get("network_id") != nid):
                continue
            ip, m = _ip(us.get("fixed_ip")), _mac(us.get("mac"))
            if not ip or not net or ip not in net or m in rows:
                continue
            rows[m] = {"ip": str(ip), "name": us.get("name") or us.get("hostname") or "", "hostname": us.get("hostname") or "", "mac": m,
                       "device": "", "online": False, "type": "reserved"}
        live_fixed = {_mac(us.get("mac")): us for us in live["users"] if us.get("use_fixedip")}
        for m, r in res.items():
            lu = live_fixed.get(m)
            if not live["error"] and (not lu or str(lu.get("fixed_ip")) != str(r.get("ip")) or (nid and lu.get("network_id") != nid)):
                drift.append({"field": f"Reservation {r.get('name') or m}", "key": "_res", "mac": m, "git": r.get("ip"),
                              "live": (lu or {}).get("fixed_ip")})
            if m not in rows:
                rows[m] = {"ip": str(r.get("ip")), "name": r.get("name") or "", "hostname": "", "mac": m, "device": "", "online": False, "type": "reserved"}
        for m, lu in live_fixed.items():
            if m not in res and (not nid or lu.get("network_id") == nid) and net and _ip(lu.get("fixed_ip")) in net:
                drift.append({"field": f"Reservation {lu.get('name') or lu.get('hostname') or m}", "key": "_res_unplanned", "mac": m,
                              "git": None, "live": lu.get("fixed_ip"), "name": lu.get("name") or lu.get("hostname") or ""})
        # inventory addresses (static assignments documented in Git)
        conflicts = []
        by_ip = {}
        for r in rows.values():
            by_ip.setdefault(r["ip"], []).append(r)
        for node, ip in inv:
            if not ip or not net or ip not in net:
                continue
            hits = by_ip.get(str(ip)) or []
            if hits:
                for h in hits:  # the inventory name wins; the controller's name stays visible as hostname
                    h["node"] = node.get("id")
                    if node.get("name") and h["name"] != node["name"]:
                        h["hostname"] = h["hostname"] or h["name"]
                        h["name"] = node["name"]
            else:
                rows["inv:" + node["id"]] = {"ip": str(ip), "name": node.get("name") or node["id"], "hostname": "", "mac": "", "device": "",
                                             "online": None, "type": "static", "node": node.get("id")}
            if _between(ip, ds, de) and not any(h["type"] == "reserved" for h in hits):
                conflicts.append(f"{node.get('name') or node['id']} ({ip}) is documented as static but sits inside the DHCP pool")
        for ip, hs in by_ip.items():
            if len({h["mac"] for h in hs if h["mac"]}) > 1:
                conflicts.append(f"{ip} is used by {len(hs)} devices: " + ", ".join(h["name"] or h["mac"] for h in hs))
        lst = sorted(rows.values(), key=lambda r: (_ip(r["ip"]) or ipaddress.ip_address("0.0.0.0")))
        pool = int(de) - int(ds) + 1 if ds and de and ds.version == de.version and int(de) >= int(ds) else 0
        pool_used = sum(1 for r in lst if r["type"] == "dynamic" and r["online"])
        hosts = max(0, net.num_addresses - 2) if net and net.version == 4 else 0
        addrs = {r["ip"] for r in lst} | ({str(n.get("gateway"))} if n.get("gateway") else set())
        writable = bool(c.get("write")) and not live["error"]
        for dr in drift:
            if dr["key"] in ("_res_unplanned",):
                continue
            dr["id"] = _cid(n.get("id"), dr["key"], dr.get("mac", ""), dr["git"])
            guard = None
            if dr["key"] in ("ip_subnet", "vlan") and _reaches_controller(c, x):
                guard = "This network carries the controller connection; change it in UniFi, not from ICC."
            changes.append({"id": dr["id"], "network": n.get("id"), "networkName": n.get("name"), "controller": c.get("id"),
                            "what": dr["field"], "from": dr["live"], "to": dr["git"], "writable": writable and not guard, "blocked": guard})
        nets.append({"id": n.get("id"), "name": n.get("name"), "site": n.get("site") or c.get("site"), "controller": c.get("id"),
                     "vlan": int(n.get("vlan") or 0), "subnet": str(net) if net else n.get("subnet"), "gateway": n.get("gateway"),
                     "purpose": n.get("purpose") or "corporate", "desc": n.get("desc") or "",
                     "dhcp": {"enabled": bool(d.get("enabled")), "start": d.get("start"), "stop": d.get("stop"), "domain": d.get("domain") or "",
                              "size": pool, "used": pool_used},
                     "hosts": hosts, "addrUsed": len(addrs), "leases": lst, "drift": drift, "conflicts": conflicts,
                     "live": bool(x), "liveError": live["error"]})
    unplanned = []
    for cid, live in lives.items():
        for x in live["networks"]:
            if x.get("purpose") in ("corporate", "guest") and (cid, x.get("_id")) not in used_live:
                unplanned.append({"controller": cid, "site": ctrls[cid].get("site"), "name": x.get("name"),
                                  "vlan": int(x.get("vlan") or 0) if x.get("vlan_enabled") else 0, "subnet": x.get("ip_subnet"),
                                  "dhcp": bool(x.get("dhcpd_enabled")), "id": x.get("_id")})
    return {"controllers": [{"id": cid, "site": c.get("site"), "type": c.get("type") or "unifi-os", "url": c.get("url"), "write": bool(c.get("write")),
                             "error": lives[cid]["error"], "fetched": lives[cid]["t"]} for cid, c in ctrls.items()],
            "networks": nets, "unplanned": unplanned, "changes": changes}


def _reaches_controller(c, x):
    """True when the controller's own address is inside this live network (changing its subnet/VLAN would cut ICC off)"""
    if not x:
        return False
    host = str(c.get("url") or "").split("//")[-1].split("/")[0].split(":")[0]
    ip, net = _ip(host), _net(x.get("ip_subnet"))
    return bool(ip and net and ip in net)


def apply(plan, ids):
    """push the selected changes (ids from build()) to the controllers -> list of results"""
    view = build(plan, [])
    pick = [ch for ch in view["changes"] if ch["id"] in set(ids)]
    if not pick:
        raise ValueError("Nothing to apply: the selected changes are no longer pending (reload).")
    ctrls = {c["id"]: c for c in plan.get("controllers") or []}
    nets = {n["id"]: n for n in plan.get("networks") or []}
    results = []
    by_net = {}
    for ch in pick:
        if not ch["writable"]:
            results.append({"id": ch["id"], "ok": False, "msg": ch["blocked"] or f"controller {ch['controller']} is read-only (write: false)"})
            continue
        by_net.setdefault(ch["network"], []).append(ch)
    for nid, chs in by_net.items():
        n, c = nets[nid], ctrls[nets[nid]["controller"]]
        u = Unifi(c)
        live = load_live(c)
        x = _live_net(live, n)
        want = _want(n)
        try:
            field_chs = [ch for ch in chs if not ch["what"].startswith("Reservation")]
            if field_chs:
                if x is None:
                    body = {"name": n.get("name"), "purpose": n.get("purpose") or "corporate", "networkgroup": "LAN", "enabled": True,
                            "vlan_enabled": bool(want["vlan"]), "ip_subnet": want.get("ip_subnet"),
                            "dhcpd_enabled": want.get("dhcpd_enabled", False)}
                    if want["vlan"]:
                        body["vlan"] = want["vlan"]
                    for k in ("dhcpd_start", "dhcpd_stop", "domain_name"):
                        if k in want:
                            body[k] = want[k]
                    x = (u.call("POST", "rest/networkconf", body) or [{}])[0]
                else:
                    body = dict(x)
                    for k, v in want.items():
                        if k == "vlan":
                            body["vlan_enabled"] = bool(v)
                            if v:
                                body["vlan"] = v
                        else:
                            body[k] = v
                    u.call("PUT", f"rest/networkconf/{x['_id']}", body)
                for ch in field_chs:
                    results.append({"id": ch["id"], "ok": True, "msg": f"{n.get('name')}: {ch['what']} {_fmt(ch['from'])} → {_fmt(ch['to'])}"})
            for ch in chs:
                if not ch["what"].startswith("Reservation"):
                    continue
                r = next((r for r in n.get("reservations") or [] if str(r.get("ip")) == str(ch["to"])), None)
                if not r or not x:
                    results.append({"id": ch["id"], "ok": False, "msg": "reservation or network not found"})
                    continue
                m = _mac(r.get("mac"))
                body = {"use_fixedip": True, "network_id": x["_id"], "fixed_ip": str(r["ip"])}
                if r.get("name"):
                    body["name"] = r["name"]
                lu = next((us for us in live["users"] if _mac(us.get("mac")) == m), None)
                if lu:
                    u.call("PUT", f"rest/user/{lu['_id']}", body)
                else:
                    u.call("POST", "rest/user", {"mac": m, **body})
                results.append({"id": ch["id"], "ok": True, "msg": f"{n.get('name')}: reservation {r.get('name') or m} → {r['ip']}"})
        except Exception as ex:  # noqa: BLE001
            for ch in chs:
                if not any(rr["id"] == ch["id"] for rr in results):
                    results.append({"id": ch["id"], "ok": False, "msg": f"{type(ex).__name__}: {ex}"[:300]})
        invalidate(c["id"])
    return results


def adopt(plan, network_ids=None, include_unplanned=False):
    """controller -> Git: copy the live values into the plan (selected networks, optionally unplanned ones). Returns the new plan."""
    plan = json.loads(json.dumps(plan))  # deep copy
    ctrls = {c["id"]: c for c in plan.get("controllers") or []}
    plan.setdefault("networks", [])
    for n in plan["networks"]:
        if network_ids is not None and n.get("id") not in network_ids:
            continue
        c = ctrls.get(n.get("controller"))
        live = load_live(c) if c else None
        x = _live_net(live, n) if live and not live["error"] else None
        if not x:
            continue
        _fill(n, x, live)
    if include_unplanned:
        known = {(n.get("controller"), n.get("vlan") or 0) for n in plan["networks"]}
        for cid, c in ctrls.items():
            live = load_live(c)
            for x in live["networks"]:
                v = int(x.get("vlan") or 0) if x.get("vlan_enabled") else 0
                if x.get("purpose") in ("corporate", "guest") and (cid, v) not in known:
                    n = {"id": f"{cid}-{(x.get('name') or 'net').lower().replace(' ', '-')}", "controller": cid}
                    _fill(n, x, live)
                    plan["networks"].append(n)
    return plan


def _fill(n, x, live):
    gw_net = str(x.get("ip_subnet") or "")
    net = _net(gw_net)
    n["name"] = x.get("name")
    n["vlan"] = int(x.get("vlan") or 0) if x.get("vlan_enabled") else 0
    if net:
        n["subnet"] = str(net)
        n["gateway"] = gw_net.split("/")[0]
    n["purpose"] = x.get("purpose") or "corporate"
    n["dhcp"] = {"enabled": bool(x.get("dhcpd_enabled")), "start": x.get("dhcpd_start") or "", "stop": x.get("dhcpd_stop") or ""}
    if x.get("domain_name"):
        n["dhcp"]["domain"] = x["domain_name"]
    n["reservations"] = [{"ip": us.get("fixed_ip"), "mac": _mac(us.get("mac")), "name": us.get("name") or us.get("hostname") or ""}
                         for us in live["users"] if us.get("use_fixedip") and us.get("network_id") == x.get("_id")]
