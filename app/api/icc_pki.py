# SPDX-License-Identifier: Apache-2.0
"""PKI for RADIUS (EAP-TLS): ICC issues and revokes device certificates through step-ca.

step-ca holds the intermediate key and signs; ICC talks to it with one-time tokens (JWT, ES256) from a JWK provisioner
(scripts/icc_pki_init.sh creates it). Certificate records live in the config repository (pki/certs/<serial>.yaml, one file
per certificate, no private keys); CA certificates and the CRL are cached on the data volume and served publicly by nginx
at /pki/root.crt, /pki/intermediate.crt and /pki/intermediate.crl. Standard library + the openssl CLI, no new Python
dependencies.
"""
import base64
import datetime
import json
import os
import re
import secrets
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request

import icc_tls

E = os.environ.get
URL = E("ICC_PKI_URL", "").rstrip("/")                       # step-ca, e.g. https://icc-ca.icc.svc.cluster.local:9000
ROOT_FILE = E("ICC_PKI_ROOT_FILE", "")                        # root CA (trust for step-ca's TLS)
PROVISIONER = E("ICC_PKI_PROVISIONER", "icc")
KID = (E("ICC_PKI_PROVISIONER_KID", "") or "").strip()
KID_FILE = E("ICC_PKI_PROVISIONER_KID_FILE", "")
KEY_FILE = E("ICC_PKI_PROVISIONER_KEY_FILE", "")              # EC P-256 private key (PEM) of the JWK provisioner
CERT_DAYS = int(E("ICC_PKI_CERT_DAYS", "365") or 365)
ADMINS = [a.strip().lower() for a in E("ICC_PKI_ADMINS", "").split(",") if a.strip()]
CRL_REFRESH_S = int(E("ICC_PKI_CRL_REFRESH_S", "1800") or 1800)

SERIAL_RE = re.compile(r"^[0-9a-f]{2,64}$")
REASONS = {"unspecified": 0, "keyCompromise": 1, "affiliationChanged": 3, "superseded": 4, "cessationOfOperation": 5}
_state = {"next": 0.0, "crl_at": 0.0, "crl_error": "", "ca_error": ""}
_lock = threading.Lock()
DATA = E("ICC_DATA_DIR", "/data")


def enabled():
    return bool(URL)


def kid():
    if KID:
        return KID
    try:
        return open(KID_FILE).read().strip() if KID_FILE else ""
    except OSError:
        return ""


def configured():
    return enabled() and bool(kid()) and bool(KEY_FILE) and os.path.exists(KEY_FILE)


def can_manage(login):
    return not ADMINS or (login or "").lower() in ADMINS


def cache_dir():
    d = os.path.join(DATA, "pki")
    os.makedirs(d, exist_ok=True)
    return d


# ------------------------------------------------------------------ openssl helpers
def openssl(*args, data=None, timeout=30):
    r = subprocess.run(["openssl", *args], input=data, capture_output=True, timeout=timeout)
    if r.returncode != 0:
        err = (r.stderr or b"").decode(errors="replace").strip().splitlines()
        raise ValueError(err[-1] if err else "openssl failed")
    return r.stdout


def _when(s):
    """'Dec 12 17:13:12 2026 GMT' -> ISO 8601 UTC"""
    s = re.sub(r"\s+", " ", s.strip())
    return datetime.datetime.strptime(s, "%b %d %H:%M:%S %Y GMT").replace(tzinfo=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sans(text):
    m = re.search(r"X509v3 Subject Alternative Name:[^\n]*\n\s*([^\n]+)", text)
    if not m:
        return []
    out = []
    for part in m.group(1).split(", "):
        k, _, v = part.partition(":")
        k = {"DNS": "dns", "IP Address": "ip", "email": "email", "URI": "uri"}.get(k.strip())
        if k and v:
            out.append(f"{k}:{v.strip()}")
    return out


def cert_info(pem):
    """parse a PEM certificate -> dict (serial hex lowercase, subject, issuer, dates, SANs, EKU, SHA-256 fingerprint)"""
    data = pem.encode() if isinstance(pem, str) else pem
    head = openssl("x509", "-noout", "-serial", "-subject", "-issuer", "-startdate", "-enddate", "-fingerprint", "-sha256",
                   "-nameopt", "RFC2253", data=data).decode()
    text = openssl("x509", "-noout", "-text", data=data).decode()
    f = dict(line.split("=", 1) for line in head.splitlines() if "=" in line)
    eku = re.search(r"X509v3 Extended Key Usage:[^\n]*\n\s*([^\n]+)", text)
    serial = f.get("serial", "").strip().lower().lstrip("0") or "0"
    serial = serial if len(serial) % 2 == 0 else "0" + serial
    return {"serial": serial, "serialDecimal": str(int(serial, 16)), "subject": f.get("subject", "").strip(), "issuer": f.get("issuer", "").strip(),
            "notBefore": _when(f.get("notBefore", "")), "notAfter": _when(f.get("notAfter", "")),
            "fingerprint": f.get("sha256 Fingerprint", f.get("SHA256 Fingerprint", "")).strip().replace(":", "").lower(),
            "sans": _sans(text), "eku": [x.strip() for x in eku.group(1).split(",")] if eku else [],
            "keyType": "RSA" if "rsaEncryption" in text else "EC" if "id-ecPublicKey" in text else "other"}


def csr_info(pem):
    """parse + verify the self-signature of a PEM CSR -> {cn, subject, sans}"""
    data = pem.encode() if isinstance(pem, str) else pem
    if b"-----BEGIN CERTIFICATE REQUEST-----" not in data and b"-----BEGIN NEW CERTIFICATE REQUEST-----" not in data:
        raise ValueError("Paste a PEM certificate signing request (-----BEGIN CERTIFICATE REQUEST-----).")
    try:
        openssl("req", "-noout", "-verify", data=data)
        subj = openssl("req", "-noout", "-subject", "-nameopt", "RFC2253", data=data).decode().split("=", 1)[-1].strip()
        text = openssl("req", "-noout", "-text", data=data).decode()
    except ValueError:
        raise ValueError("The CSR is not valid (signature or format).")
    cn = next((p[3:] for p in re.split(r"(?<!\\),", subj) if p.startswith("CN=")), "")
    return {"cn": cn.replace("\\,", ","), "subject": subj, "sans": _sans(text)}


def crl_info(der):
    text = openssl("crl", "-inform", "DER", "-noout", "-text", data=der).decode()
    lu = re.search(r"Last Update: ([^\n]+)", text)
    nu = re.search(r"Next Update: ([^\n]+)", text)
    serials = [s.lower() for s in re.findall(r"Serial Number: ([0-9A-Fa-f]+)", text)]
    return {"thisUpdate": _when(lu.group(1)) if lu else "", "nextUpdate": _when(nu.group(1)) if nu else "", "revoked": len(serials), "serials": serials}


# ------------------------------------------------------------------ step-ca client
def _b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _der_to_raw(sig):
    """ECDSA DER signature -> r||s (32 bytes each), as JWS ES256 wants"""
    def rd(i):
        assert sig[i] == 0x02
        n = sig[i + 1]
        return int.from_bytes(sig[i + 2:i + 2 + n], "big"), i + 2 + n
    i = 2 if sig[1] < 0x80 else 2 + (sig[1] & 0x7F)
    r, i = rd(i)
    s, _ = rd(i)
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def token(audience_path, sub, sans=None, extra=None):
    """one-time JWK provisioner token, valid 5 minutes. extra: custom claims (the x509 template reads .Token.icc_kind)"""
    now = int(time.time())
    hdr = {"alg": "ES256", "kid": kid(), "typ": "JWT"}
    claims = {"iss": PROVISIONER, "aud": URL + audience_path, "sub": sub, "iat": now, "nbf": now - 30, "exp": now + 300, "jti": secrets.token_hex(16)}
    if sans is not None:
        claims["sans"] = sans
    claims.update(extra or {})
    signing_input = (_b64(json.dumps(hdr, separators=(",", ":")).encode()) + "." + _b64(json.dumps(claims, separators=(",", ":")).encode())).encode()
    sig = openssl("dgst", "-sha256", "-sign", KEY_FILE, data=signing_input)
    return signing_input.decode() + "." + _b64(_der_to_raw(sig))


def _ctx():
    return icc_tls.context(cafile=ROOT_FILE) if ROOT_FILE and os.path.exists(ROOT_FILE) else icc_tls.context()


def ca(method, path, body=None, raw=False, timeout=20):
    req = urllib.request.Request(URL + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, context=_ctx(), timeout=timeout) as r:
            b = r.read()
            return b if raw else json.loads(b or b"{}")
    except urllib.error.HTTPError as ex:
        try:
            msg = json.loads(ex.read()).get("message") or ""
        except Exception:
            msg = ""
        raise RuntimeError(f"CA refused the request ({ex.code}{': ' + msg if msg else ''})")
    except (urllib.error.URLError, OSError) as ex:
        raise RuntimeError(f"CA not reachable: {getattr(ex, 'reason', ex)}")


def sign(csr_pem, cn, sans, days, kind="client"):
    """kind: client (devices, EKU clientAuth) | server (the RADIUS servers, EKU serverAuth)"""
    r = ca("POST", "/1.0/sign", {"csr": csr_pem, "ott": token("/1.0/sign", cn, sans, {"icc_kind": kind}), "notAfter": f"{int(days) * 24}h"})
    return r.get("crt") or (r.get("certChain") or [""])[0]


def revoke(serial_hex, reason):
    dec = str(int(serial_hex, 16))
    ca("POST", "/1.0/revoke", {"serial": dec, "ott": token("/1.0/revoke", dec), "reasonCode": REASONS.get(reason, 0), "reason": reason, "passive": True})


# ------------------------------------------------------------------ CA certificates + CRL (cached on the data volume)
def _write(name, data):
    p = os.path.join(cache_dir(), name)
    with open(p + ".tmp", "wb") as f:
        f.write(data)
    os.replace(p + ".tmp", p)


def cached(name):
    try:
        with open(os.path.join(cache_dir(), name), "rb") as f:
            return f.read()
    except OSError:
        return b""


def refresh(force=False):
    """fetch roots, intermediates and the CRL from step-ca; keeps the last good copy when the CA is down"""
    if not enabled():
        return
    with _lock:
        if not force and time.time() < _state["next"]:
            return
        try:
            roots = ca("GET", "/1.0/roots").get("crts") or []
            ints = ca("GET", "/1.0/intermediates").get("crts") or []
            if roots:
                _write("root.crt", roots[0].encode())
            if ints:
                _write("intermediate.crt", ints[0].encode())
            _state["ca_error"] = ""
        except Exception as ex:
            _state["ca_error"] = str(ex)[:300]
        try:
            der = ca("GET", "/1.0/crl", raw=True)
            crl_info(der)  # must parse before it replaces the last good copy
            _write("intermediate.crl", der)
            _state["crl_error"] = ""
        except Exception as ex:
            _state["crl_error"] = str(ex)[:300]
        _state["crl_at"] = time.time()
        # after a failure the next round (60 s) tries again: on a fresh install ICC is up before its CA
        _state["next"] = 0.0 if _state["ca_error"] or _state["crl_error"] else _state["crl_at"] + CRL_REFRESH_S


def watcher():
    while True:
        try:
            refresh()
        except Exception:
            pass
        time.sleep(60)


def public_file(name):
    """-> (bytes, content type) for /pki/<name>; served without a session"""
    if name == "root.crt":
        b = cached("root.crt") or (open(ROOT_FILE, "rb").read() if ROOT_FILE and os.path.exists(ROOT_FILE) else b"")
        return b, "application/x-pem-file"
    if name == "intermediate.crt":
        return cached("intermediate.crt"), "application/x-pem-file"
    if name == "intermediate.crl":
        return cached("intermediate.crl"), "application/pkix-crl"
    return b"", ""


def ca_view():
    out = {}
    for name in ("root", "intermediate"):
        b = public_file(name + ".crt")[0]
        try:
            out[name] = dict(cert_info(b), pem=b.decode()) if b else None
        except Exception:
            out[name] = None
    der = cached("intermediate.crl")
    try:
        crl = crl_info(der) if der else None
    except Exception:
        crl = None
    if crl:
        crl.pop("serials", None)
        crl["stale"] = bool(crl["nextUpdate"]) and crl["nextUpdate"] < time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return {"root": out["root"], "intermediate": out["intermediate"], "crl": crl,
            "errors": {k: v for k, v in (("ca", _state["ca_error"]), ("crl", _state["crl_error"])) if v},
            "checkedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(_state["crl_at"])) if _state["crl_at"] else ""}


# ------------------------------------------------------------------ certificate records (config repository)
def record(info, pem, device, via, by):
    return {"serial": info["serial"], "serialDecimal": info["serialDecimal"], "device": device, "subject": info["subject"],
            "sans": info["sans"], "eku": info["eku"], "keyType": info["keyType"], "notBefore": info["notBefore"], "notAfter": info["notAfter"],
            "fingerprint": info["fingerprint"], "issuedVia": via, "issuedBy": by,
            "issuedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "status": "active", "pem": pem.strip() + "\n"}


def status_of(r, now=None):
    now = now or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if r.get("status") == "revoked":
        return "revoked"
    return "expired" if str(r.get("notAfter") or "") < now else "active"


def device_sans(device, csr_sans):
    """the certificate's SANs: what the CSR asks for plus the binding to the inventory item (urn:icc:device:<id>)"""
    out = [s for s in csr_sans if s.split(":", 1)[0] in ("dns", "ip", "email", "uri")]
    urn = f"uri:urn:icc:device:{device}"
    if urn not in out:
        out.append(urn)
    return out


def step_sans(sans):
    """'dns:x' / 'uri:y' -> what step-ca expects in the token (plain values; URIs, IPs and e-mails are recognised by form)"""
    return [s.split(":", 1)[1] for s in sans]


def keygen(cn, sans, password, days, legacy=False):
    """new RSA-2048 key + CSR, signed by the CA -> (certificate PEM, PKCS#12 bytes). The key never touches the config repo.
    legacy: 3DES/SHA-1 PKCS#12 encryption, which every phone and OS imports (Android before 12 and older Apple systems
    reject the AES/PBKDF2 default of OpenSSL 3)."""
    with tempfile.TemporaryDirectory() as d:
        key, csr, crt, p12, pw = (os.path.join(d, n) for n in ("k.pem", "r.csr", "c.pem", "o.p12", "pw"))
        ext = ",".join({"dns": "DNS", "ip": "IP", "email": "email", "uri": "URI"}[s.split(":", 1)[0]] + ":" + s.split(":", 1)[1] for s in sans)
        openssl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", csr, "-subj", "/CN=" + cn.replace("/", "\\/"),
                *(["-addext", "subjectAltName=" + ext] if ext else []))
        pem = sign(open(csr).read(), cn, step_sans(sans), days)
        with open(crt, "w") as f:
            f.write(pem)
        with open(pw, "w") as f:
            f.write(password)
        chain = cached("intermediate.crt").strip() + b"\n" + (public_file("root.crt")[0].strip() + b"\n" if legacy else b"")  # phones install the root from the file
        args = ["pkcs12", "-export", "-inkey", key, "-in", crt, "-out", p12, "-name", cn, "-passout", "file:" + pw]
        if legacy:
            args += ["-certpbe", "PBE-SHA1-3DES", "-keypbe", "PBE-SHA1-3DES", "-macalg", "sha1"]
        if chain.strip():
            cf = os.path.join(d, "chain.pem")
            open(cf, "wb").write(chain)
            args += ["-certfile", cf]
        openssl(*args)
        return pem, open(p12, "rb").read()
