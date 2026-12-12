# SPDX-License-Identifier: Apache-2.0
"""RADIUS decision logic, shared by ICC (the "which rule matches?" tester) and the RADIUS agent (every login).

Pure standard library, no I/O: decide(bundle, request) -> decision. The bundle is what ICC compiles from radius.yaml,
radius-devices.yaml, the inventory and the certificate records (see icc_radius.build_bundle).
"""
import re
import time

ACTIONS = ("accept", "reject")
MATCH_KEYS = ("types", "sites", "nas", "ssids", "groups", "roles")


def norm_serial(s):
    """certificate serial in any common spelling (0x.., aa:bb.., upper case, leading zeros) -> ICC's form (lowercase hex, even length)"""
    s = re.sub(r"[^0-9a-f]", "", str(s or "").lower().removeprefix("0x"))
    s = s.lstrip("0") or "0"
    return s if len(s) % 2 == 0 else "0" + s


def ssid_of(called_station_id):
    """Called-Station-Id 'AA-BB-CC-DD-EE-FF:Corp' -> 'Corp' (empty for wired ports)"""
    v = str(called_station_id or "")
    m = re.match(r"^(?:[0-9A-Fa-f]{2}[-:.]?){6}:(.+)$", v)
    return m.group(1) if m else ""


def _matches(m, dev, nas, ssid):
    m = m or {}
    for key, val in (("types", dev.get("type")), ("sites", dev.get("site")), ("nas", nas), ("ssids", ssid),
                         ("groups", dev.get("group")), ("roles", dev.get("role"))):
        want = [str(x) for x in (m.get(key) or [])]
        if want and str(val or "") not in want:
            return False
    return True


def _reply(policy, dev):
    out = {}
    vlan = dev.get("vlan") or policy.get("vlan")
    if vlan:
        out.update({"Tunnel-Type": "VLAN", "Tunnel-Medium-Type": "IEEE-802", "Tunnel-Private-Group-Id": str(vlan)})
    if policy.get("filterId"):
        out["Filter-Id"] = str(policy["filterId"])
    if policy.get("sessionTimeout"):
        out["Session-Timeout"] = str(int(policy["sessionTimeout"]))
    return out


def decide(bundle, req, now=None):
    """req: {serial, nas (NAS device id), ssid} -> {decision: accept|reject, reason, device, policy, reply: {attr: value}}"""
    now = now or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    d = bundle.get("defaults") or {}
    serial = norm_serial(req.get("serial"))
    nas, ssid = str(req.get("nas") or ""), str(req.get("ssid") or "")
    out = {"decision": "reject", "reason": "", "device": "", "policy": "", "reply": {}, "serial": serial}

    def no(reason):
        out["reason"] = reason
        return out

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
    dev = (bundle.get("devices") or {}).get(out["device"])
    if dev is None:
        return no(f"Device {out['device']} is no longer in the inventory.")
    if dev.get("enabled") is False:
        return no("RADIUS is switched off for this device.")
    pols = [p for p in (bundle.get("policies") or []) if p.get("enabled", True)]
    pol = None
    if dev.get("policy"):
        pol = next((p for p in pols if p.get("id") == dev["policy"]), None)
    if pol is None:
        pol = next((p for p in pols if _matches(p.get("match"), dev, nas, ssid)), None)
    if pol is None:
        if d.get("unmatched", "reject") == "accept":
            out.update(decision="accept", reason="No rule matched; the default is accept.", reply=_reply({}, dev))
            return out
        return no("No rule matched; the default is reject.")
    out["policy"] = pol.get("id") or ""
    if pol.get("action") == "reject":
        return no(f"Rule {pol.get('name') or pol.get('id')} rejects.")
    out.update(decision="accept", reason=f"Rule {pol.get('name') or pol.get('id')}.", reply=_reply(pol, dev))
    return out
