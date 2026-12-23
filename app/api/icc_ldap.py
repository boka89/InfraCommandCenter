# SPDX-License-Identifier: Apache-2.0
"""LDAP / Active Directory for ICC: sign-in, plus the read-only directory view of the Access page.

Two modes (ICC_LDAP_MODE): `ad` binds as the user (user@domain) and follows nested groups; `search` binds with a
service account, finds the user and then binds as the user. The service account (ICC_LDAP_BIND_DN) is optional in
`ad` mode: with it the Access page can also search users and groups and list group members.
"""
import os
import re
import ssl
import threading
import time

import icc_tls

E = os.environ.get
URLS = E("ICC_LDAP_URLS", "").split()
MODE = E("ICC_LDAP_MODE", "ad")                  # ad (bind as user@domain) | search (service bind + search)
DOMAIN = E("ICC_LDAP_DOMAIN", "")
BASE = E("ICC_LDAP_BASE_DN", "")
GROUP = E("ICC_LDAP_GROUP_DN", "")
BIND_DN = E("ICC_LDAP_BIND_DN", "")
BIND_PW = E("ICC_LDAP_BIND_PASSWORD", "")
FILTER = E("ICC_LDAP_USER_FILTER", "(uid={user})")
NAME_ATTR = E("ICC_LDAP_NAME_ATTR", "displayName")
CA = E("ICC_LDAP_CA_FILE", "")
TLS_NAMES = E("ICC_LDAP_TLS_NAMES", "").split()
STARTTLS = (E("ICC_LDAP_STARTTLS") or "").strip().lower() in ("1", "true", "yes", "on")
LABEL = E("ICC_LDAP_LABEL", "Directory account")

IN_CHAIN = "1.2.840.113556.1.4.1941"             # AD matching rule: nested group membership
NOT_DISABLED = "(!(userAccountControl:1.2.840.113556.1.4.803:=2))"
GROUP_CLASSES = "(|(objectClass=groupOfNames)(objectClass=groupOfUniqueNames)(objectClass=posixGroup)(objectClass=group))"
log = print


class DirectoryError(Exception):
    """the directory could not be asked (unreachable, or no service account)"""


def login_attr():
    if MODE == "ad":
        return "sAMAccountName"
    m = re.search(r"\(([A-Za-z][A-Za-z0-9-]*)=\{user\}\)", FILTER)
    return m.group(1) if m else "uid"


def _esc(v):
    from ldap3.utils.conv import escape_filter_chars
    return escape_filter_chars(v)


def _server(url):
    from ldap3 import Server, Tls
    from ldap3.core import tls as ldap3_tls
    ldap3_tls.create_default_context = icc_tls.context
    tls = Tls(validate=ssl.CERT_REQUIRED, ca_certs_file=CA or None, valid_names=TLS_NAMES or None)
    return Server(url, use_ssl=url.startswith("ldaps://"), tls=tls, connect_timeout=5)


def _conn(srv, who, pw):
    from ldap3 import Connection
    # check_names off: optional attributes (mail, memberOf) may be missing from the server's schema
    c = Connection(srv, user=who, password=pw, receive_timeout=10, check_names=False)
    if STARTTLS:
        c.open()
        c.start_tls()
    return c


def _search(c, base, flt, attrs, limit=0, scope="SUBTREE"):
    """-> [(dn, {lowercase attribute: [str, ...]})]"""
    c.search(base, flt, search_scope=scope, attributes=attrs, size_limit=limit)
    out = []
    for r in c.response or []:
        if r.get("type") != "searchResEntry":
            continue
        a = {}
        for k, v in (r.get("attributes") or {}).items():
            a[k.lower()] = [str(x) for x in (v if isinstance(v, (list, tuple)) else [v]) if x not in (None, "", b"")]
        out.append((r["dn"], a))
    return out


def _first(a, *names):
    return next((a[n.lower()][0] for n in names if a.get(n.lower())), "")


def _groups(c, dn, login, attrs):
    """every group of a user (AD: nested groups too)"""
    got = set(attrs.get("memberof") or [])
    d = _esc(dn)
    if MODE == "ad":
        flt = f"(&(objectCategory=group)(member:{IN_CHAIN}:={d}))"
    else:
        flt = f"(|(member={d})(uniqueMember={d})(&(objectClass=posixGroup)(memberUid={_esc(login)})))"
    try:
        got |= {g for g, _ in _search(c, BASE, flt, ["cn"], 1000)}
    except Exception as ex:  # noqa: BLE001 - direct membership (memberOf) is still there
        log("ldap groups", type(ex).__name__, ex)
    return sorted(got, key=str.lower)


def _user_filter(login):
    if MODE == "ad":
        return f"(&(objectCategory=person)(objectClass=user)(sAMAccountName={_esc(login)}){NOT_DISABLED})"
    return FILTER.replace("{user}", _esc(login))


def login(user, password, groups=(), users=()):
    """-> ({name, dn, mail, groups}, None) on success, (None, reason) otherwise.
    `groups` / `users`: also allowed to sign in when sign-in is limited to ICC_LDAP_GROUP_DN (Access page)."""
    if not password or not URLS:
        return None, "invalid"
    last = "unreachable"
    for url in URLS:
        try:
            srv = _server(url)
            if MODE == "ad":
                c = _conn(srv, f"{user}@{DOMAIN}" if DOMAIN else user, password)
            else:
                c = _conn(srv, BIND_DN or None, BIND_PW or None)
            if not c.bind():
                if c.result.get("description") == "invalidCredentials" and MODE == "ad":
                    return None, "invalid"   # don't retry on another server (lockout counter)
                last = c.result.get("description") or "bind failed"
                continue
            flt = _user_filter(user)
            allowed = [GROUP, *groups] if GROUP else []
            if allowed and user.lower() not in users:
                rule = f"memberOf:{IN_CHAIN}:" if MODE == "ad" else "memberOf"
                flt = "(&%s(|%s))" % (flt, "".join(f"({rule}={_esc(g)})" for g in allowed if "=" in g))
            found = _search(c, BASE, flt, [NAME_ATTR, "cn", "mail", "memberOf"])
            if not found:
                c.unbind()
                return None, "not in group" if GROUP else "unknown"
            dn, a = found[0]
            rec = {"name": _first(a, NAME_ATTR, "cn") or user, "dn": dn, "mail": _first(a, "mail"), "groups": _groups(c, dn, user, a)}
            c.unbind()
            if MODE != "ad":  # verify the password by binding as the user
                uc = _conn(srv, dn, password)
                if not uc.bind():
                    return None, "invalid"
                uc.unbind()
            return rec, None
        except Exception as ex:  # noqa: BLE001 - network/TLS: try the next server
            last = f"{type(ex).__name__}: {ex}"
            log("ldap", url, last)
    return None, last


# ------------------------------------------------------------------ directory view (Access page, read-only)
def can_browse():
    """searching needs a service account (search mode may also allow anonymous reads)"""
    return bool(URLS) and (bool(BIND_DN) or MODE != "ad")


def _service():
    if not can_browse():
        raise DirectoryError("Set a service account (ICC_LDAP_BIND_DN) to search the directory.")
    last = "unreachable"
    for url in URLS:
        try:
            c = _conn(_server(url), BIND_DN or None, BIND_PW or None)
            if c.bind():
                return c
            last = c.result.get("description") or "bind failed"
        except Exception as ex:  # noqa: BLE001
            last = _short(ex)
    raise DirectoryError(f"The directory did not answer: {last}")


def _short(ex):
    t = str(ex)
    if "CERTIFICATE_VERIFY_FAILED" in t:
        return "certificate not trusted: " + (re.search(r"CERTIFICATE_VERIFY_FAILED\] certificate verify failed: ([^(\]]+)", t) or [0, "check ICC_LDAP_CA_FILE"])[1].strip()
    return re.sub(r"\s+", " ", t)[:200] or type(ex).__name__


def _check(url, out):
    t0 = time.time()
    r = {"url": url, "ok": False, "ms": None, "error": "", "tls": "LDAPS" if url.startswith("ldaps://") else "StartTLS" if STARTTLS else "", "bind": "", "certNotAfter": ""}
    out.append(r)
    try:
        c = _conn(_server(url), BIND_DN or None, BIND_PW or None)
        if BIND_DN or MODE != "ad":
            r["bind"] = "service account" if BIND_DN else "anonymous"
            r["ok"] = bool(c.bind())
            if not r["ok"]:
                r["error"] = f"{r['bind']}: {c.result.get('description') or 'bind failed'}"
        else:  # ad without a service account: users bind themselves, so only the connection can be checked
            if c.closed:
                c.open()
            r["ok"] = not c.closed
        r["ms"] = round((time.time() - t0) * 1000)
        if r["tls"] and hasattr(c.socket, "getpeercert"):
            r["certNotAfter"] = (c.socket.getpeercert() or {}).get("notAfter", "")
        c.unbind()
    except Exception as ex:  # noqa: BLE001
        r["error"] = _short(ex)


_status = {"at": 0.0, "servers": []}
_status_lock = threading.Lock()


def status(fresh=False):
    """connection settings (never the password) and the state of every server; cached for a minute"""
    with _status_lock:
        if fresh or time.time() - _status["at"] > 60:
            out = []
            ts = [threading.Thread(target=_check, args=(u, out), daemon=True) for u in URLS]
            for t in ts:
                t.start()
            for t in ts:
                t.join(20)
            _status.update(at=time.time(), servers=sorted(out, key=lambda r: URLS.index(r["url"])))
        return {"checkedAt": _status["at"], "servers": _status["servers"], "mode": MODE, "domain": DOMAIN, "baseDN": BASE, "groupDN": GROUP,
                "bindDN": BIND_DN, "userFilter": FILTER if MODE != "ad" else "", "loginAttr": login_attr(), "nameAttr": NAME_ATTR,
                "privateCA": bool(CA), "startTLS": STARTTLS, "canBrowse": can_browse(), "label": LABEL}


def _user(dn, a):
    return {"type": "user", "login": _first(a, login_attr()).lower(), "name": _first(a, NAME_ATTR, "displayName", "cn"), "mail": _first(a, "mail"), "dn": dn}


def search(q, limit=12):
    """users and groups whose name, login or mail contains q; users come with their groups"""
    c = _service()
    s, la = _esc(q), login_attr()
    attrs = [la, NAME_ATTR, "displayName", "cn", "mail", "memberOf"]
    if MODE == "ad":
        uf = f"(&(objectCategory=person)(objectClass=user)(|({la}=*{s}*)(displayName=*{s}*)(cn=*{s}*)(mail=*{s}*)){NOT_DISABLED})"
        gf = f"(&(objectCategory=group)(|(cn=*{s}*)(sAMAccountName=*{s}*)))"
    else:
        uf = f"(&(|(objectClass=person)(objectClass=posixAccount))(|({la}=*{s}*)(displayName=*{s}*)(cn=*{s}*)(mail=*{s}*)))"
        gf = f"(&{GROUP_CLASSES}(cn=*{s}*))"
    try:
        out = [{"type": "group", "dn": dn, "name": _first(a, "cn") or dn, "desc": _first(a, "description")} for dn, a in _search(c, BASE, gf, ["cn", "description"], limit)]
        for dn, a in _search(c, BASE, uf, attrs, limit):
            u = _user(dn, a)
            if u["login"]:
                out.append(dict(u, groups=_groups(c, dn, u["login"], a)))
        return out
    finally:
        c.unbind()


def lookup(login_):
    """one user with their current groups, or None"""
    c = _service()
    try:
        got = _search(c, BASE, _user_filter(login_), [login_attr(), NAME_ATTR, "displayName", "cn", "mail", "memberOf"], 2)
        if not got:
            return None
        dn, a = got[0]
        return dict(_user(dn, a), groups=_groups(c, dn, login_, a))
    finally:
        c.unbind()


def members(dn, limit=200):
    """-> ([users], truncated) of a group (AD: nested members too)"""
    c = _service()
    attrs = [login_attr(), NAME_ATTR, "displayName", "cn", "mail"]
    try:
        if MODE == "ad":
            got = _search(c, BASE, f"(&(objectCategory=person)(objectClass=user)(memberOf:{IN_CHAIN}:={_esc(dn)}){NOT_DISABLED})", attrs, limit + 1)
        else:
            got = _search(c, BASE, f"(&(memberOf={_esc(dn)})({login_attr()}=*))", attrs, limit + 1)
            if not got:  # no memberOf overlay: read the member list of the group itself
                g = _search(c, dn, "(objectClass=*)", ["member", "uniqueMember", "memberUid"], scope="BASE")
                a = g[0][1] if g else {}
                for m in [*a.get("member", []), *a.get("uniquemember", [])][:limit + 1]:
                    got += _search(c, m, f"({login_attr()}=*)", attrs, scope="BASE")
                for uid in a.get("memberuid", [])[:limit + 1]:
                    got += _search(c, BASE, _user_filter(uid), attrs, 1)
        us = sorted((_user(d, a) for d, a in got), key=lambda u: (u["name"] or u["login"]).lower())
        return us[:limit], len(us) > limit
    finally:
        c.unbind()
