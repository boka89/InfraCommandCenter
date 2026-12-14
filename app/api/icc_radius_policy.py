# SPDX-License-Identifier: Apache-2.0
"""RADIUS decision logic, shared by ICC (the "which rule matches?" tester) and the RADIUS agent (every login).

Pure standard library, no I/O: decide(bundle, request) -> decision. The bundle is what ICC compiles from radius.yaml,
radius-devices.yaml, endpoints.yaml, netgroups.yaml, the inventory and the certificate records (icc_radius.build_bundle).

The model follows Cisco ISE:
  policy sets      ordered; the first whose conditions hold takes the request. Each allows authentication methods
                   (EAP-TLS, MAB) and holds ordered authorization rules plus a default result.
  rules            conditions (all must hold) -> an authorization profile
  profiles         the result: accept or reject, VLAN, Filter-Id (ACL), session timeout, an identity PSK (iPSK)
Authentication:
  eap-tls          the client certificate (serial) must be one ICC issued, unrevoked, unexpired
  mab              MAC Authentication Bypass: User-Name is the client MAC (Calling-Station-Id); the MAC must belong to
                   an endpoint, unless the policy set lets unknown MACs continue (identity group "unknown").
                   iPSK Wi-Fi is MAB on a PSK SSID: the profile's PSK goes back in the Access-Accept.
"""
import re
import time

ACTIONS = ("accept", "reject")
METHODS = ("eap-tls", "mab")
# condition keys: identityGroups (endpoint identity groups, parents included), types / sites (of the device logging in),
# methods, ssids, nas (NAS device id), nasGroups (network device group of the NAS, parents included),
# groups / roles (network device group / role of the device logging in, for switches that log in themselves)
MATCH_KEYS = ("identityGroups", "methods", "types", "sites", "ssids", "nas", "nasGroups", "groups", "roles")
SET_MATCH_KEYS = ("methods", "ssids", "nas", "nasGroups", "sites")
UNKNOWN = "unknown"
PERMIT, DENY = "permit", "deny"
BUILTIN_PROFILES = {PERMIT: {"id": PERMIT, "name": "PermitAccess", "action": "accept", "builtin": True},
                    DENY: {"id": DENY, "name": "DenyAccess", "action": "reject", "builtin": True}}


def norm_serial(s):
    """certificate serial in any common spelling (0x.., aa:bb.., upper case, leading zeros) -> ICC's form (lowercase hex, even length)"""
    s = re.sub(r"[^0-9a-f]", "", str(s or "").lower().removeprefix("0x"))
    s = s.lstrip("0") or "0"
    return s if len(s) % 2 == 0 else "0" + s


def norm_mac(s):
    """MAC in any spelling (AA-BB-CC-DD-EE-FF, aabb.ccdd.eeff, aabbccddeeff, aa:bb:..) -> 'aa:bb:cc:dd:ee:ff', '' if not a MAC"""
    h = re.sub(r"[^0-9a-f]", "", str(s or "").lower())
    if len(h) != 12 or not re.fullmatch(r"[0-9a-fA-F:.\- ]+", str(s or "").strip() or "x"):
        return ""
    return ":".join(h[i:i + 2] for i in range(0, 12, 2))


def ssid_of(called_station_id):
    """Called-Station-Id 'AA-BB-CC-DD-EE-FF:Corp' -> 'Corp' (empty for wired ports)"""
    v = str(called_station_id or "")
    m = re.match(r"^(?:[0-9A-Fa-f]{2}[-:.]?){6}:(.+)$", v)
    return m.group(1) if m else ""


def _holds(m, ctx):
    """every condition with values must hold; list-valued context entries (groups with their parents) match on any"""
    for key, want in (m or {}).items():
        want = [str(x) for x in (want or [])]
        if not want:
            continue
        have = ctx.get(key)
        have = [str(x) for x in have] if isinstance(have, (list, tuple)) else [str(have or "")]
        if not any(h in want for h in have):
            return False
    return True


def reply_of(profile, dev=None, psk=""):
    """profile -> RADIUS reply attributes (a list value means several instances of the attribute)"""
    out = {}
    vlan = (dev or {}).get("vlan") or profile.get("vlan")
    if vlan:
        out.update({"Tunnel-Type": "VLAN", "Tunnel-Medium-Type": "IEEE-802", "Tunnel-Private-Group-Id": str(vlan)})
    if profile.get("filterId"):
        out["Filter-Id"] = str(profile["filterId"])
    if profile.get("sessionTimeout"):
        out["Session-Timeout"] = str(int(profile["sessionTimeout"]))
    if psk:
        # identity PSK: Cisco WLC / Catalyst 9800, Aruba (MPSK), Meraki and others (Tunnel-Password)
        out["Cisco-AVPair"] = ["psk-mode=ascii", "psk=" + psk]
        out["Aruba-MPSK-Passphrase"] = psk
        out["Tunnel-Password"] = psk
    return out


def method_of(req):
    m = str(req.get("method") or "").lower()
    if m in METHODS:
        return m
    return "eap-tls" if req.get("serial") else "mab"


def decide(bundle, req, now=None):
    """req: {method, serial (EAP-TLS), user + mac (MAB: User-Name, Calling-Station-Id), nas (NAS device id), ssid}
    -> {decision: accept|reject, reason, device, method, policySet, rule, profile, policy, reply: {attr: value}}"""
    now = now or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    d = bundle.get("defaults") or {}
    method = method_of(req)
    nas, ssid = str(req.get("nas") or ""), str(req.get("ssid") or "")
    serial = norm_serial(req.get("serial")) if method == "eap-tls" else ""
    out = {"decision": "reject", "reason": "", "device": "", "method": method, "policySet": "", "rule": "", "profile": "",
           "policy": "", "reply": {}, "serial": serial, "mac": ""}

    def no(reason):
        out["reason"] = reason
        return out

    # ---- authentication: who is this?
    known = True
    if method == "eap-tls":
        if not req.get("serial"):
            return no("No client certificate.")
        cert = (bundle.get("certs") or {}).get(serial)
        out["device"] = (cert or {}).get("device") or ""
        crl = bundle.get("crl") or {}
        if serial in set(crl.get("serials") or []):
            return no("Certificate is revoked (CRL).")
        if crl.get("nextUpdate") and crl["nextUpdate"] < now and d.get("staleCrl", "reject") == "reject":
            return no(f"The CRL expired at {crl['nextUpdate']}; refusing logins until the agent gets a fresh one.")
        if not cert:
            return no("Unknown certificate (not issued through Infra Command Center).")
        if cert.get("status") == "revoked":
            return no("Certificate is revoked.")
        if cert.get("kind") == "server":
            return no("A server certificate cannot be used to log in.")
        if str(cert.get("notAfter") or "") and str(cert["notAfter"]) < now:
            return no("Certificate has expired.")
    else:
        mac = norm_mac(req.get("mac")) or norm_mac(req.get("user"))
        out["mac"] = mac
        if not mac:
            return no("MAB: the request carries no client MAC address.")
        if req.get("user") is not None and norm_mac(req.get("user")) != mac:
            return no("Not a MAB request: the user name is not the client's MAC address (only EAP-TLS and MAB are allowed).")
        out["device"] = (bundle.get("macs") or {}).get(mac) or ""
        known = bool(out["device"])
    dev = (bundle.get("devices") or {}).get(out["device"]) if known else {}
    if dev is None:
        return no(f"Device {out['device']} is no longer in the inventory.")
    if dev.get("enabled") is False:
        return no("RADIUS is switched off for this device.")

    nasd = next((n for n in bundle.get("nas") or [] if n.get("device") == nas), {})
    ctx = {"methods": method, "identityGroups": dev.get("identityGroups") or ([] if known else [UNKNOWN]),
           "types": dev.get("type") or "", "sites": dev.get("site") or "", "ssids": ssid, "nas": nas,
           "nasGroups": nasd.get("groups") or [], "groups": dev.get("groups") or dev.get("group") or "", "roles": dev.get("role") or ""}

    # ---- policy set
    sets = [s for s in bundle.get("policySets") or [] if s.get("enabled", True)]
    ps = next((s for s in sets if _holds(s.get("match"), ctx)), None)
    if ps is None:
        return no("No policy set matched.")
    out["policySet"] = ps.get("id") or ""
    if method not in (ps.get("methods") or ["eap-tls"]):
        return no(f"Policy set {ps.get('name') or ps.get('id')} does not allow {method.upper()}.")
    if not known and ps.get("unknownMac", "reject") != "continue":
        return no(f"MAB: unknown MAC address {out['mac']} (add it under Policy › Endpoints).")

    # ---- authorization
    profiles = dict(BUILTIN_PROFILES, **{p["id"]: p for p in bundle.get("profiles") or [] if p.get("id")})
    rule = None
    if dev.get("profile") and dev["profile"] in profiles:
        pid, why = dev["profile"], "device pinned to profile"
    else:
        rule = next((r for r in ps.get("rules") or [] if r.get("enabled", True) and _holds(r.get("match"), ctx)), None)
        pid, why = (rule.get("profile"), "rule " + (rule.get("name") or rule.get("id"))) if rule else (ps.get("default") or DENY, "default rule")
    prof = profiles.get(pid) or BUILTIN_PROFILES[DENY]
    out.update(rule=(rule or {}).get("id", "" if dev.get("profile") else "default"), profile=prof["id"])
    out["policy"] = out["rule"]
    label = f"{ps.get('name') or ps.get('id')} › {why} › {prof.get('name') or prof['id']}"
    if prof.get("action") == "reject":
        return no(label + " (reject).")
    psk = (bundle.get("psk") or {}).get(prof["id"], "") if prof.get("psk") else ""
    if prof.get("psk") and not psk:
        return no(label + ": the profile's PSK is not set.")
    out.update(decision="accept", reason=label + ".", reply=reply_of(prof, dev, psk))
    return out
