# SPDX-License-Identifier: Apache-2.0
"""Self-service onboarding of BYOD endpoints (phones, tablets, laptops) for EAP-TLS, without an MDM.

An administrator adds an endpoint (Inventory > Endpoints) and gets a one-time link. The owner opens it on the device;
the public page (/onboard/) detects the system and hands out what that system installs natively:

  iPhone, iPad, Mac  a configuration profile (.mobileconfig): root CA, a SCEP payload (the device makes its own key and
                     enrolls with step-ca; the SCEP challenge is checked by ICC through a step-ca webhook) and the Wi-Fi
                     (and on a Mac, wired 802.1X) settings. Without SCEP the profile carries a PKCS#12 instead.
  Windows            a PowerShell script: key in the TPM (or the software key store), CSR posted to ICC with the link's
                     token, certificate into the machine store, Wi-Fi (and wired) profile for machine authentication.
  Android, other     a PKCS#12 file (key, certificate, CA chain) with a one-time password, plus the exact Wi-Fi values.

Every endpoint gets a machine certificate (CN = endpoint id, SAN urn:icc:device:<id>), so the RADIUS rules see it as
any other device. Secrets stay off Git: link tokens and SCEP challenges are kept hashed on the data volume
(/data/onboard.json); endpoints.yaml in the config repository holds only the endpoint's public description.
"""
import base64
import hashlib
import json
import os
import plistlib
import re
import secrets
import ssl
import subprocess
import tempfile
import threading
import time
import uuid
from xml.sax.saxutils import escape as xesc

import icc_pki
import icc_radius_policy

E = os.environ.get
DATA = E("ICC_DATA_DIR", "/data")
STORE = os.path.join(DATA, "onboard.json")
SCEP_PROVISIONER = (E("ICC_PKI_SCEP_PROVISIONER", "") or "").strip()     # e.g. icc-scep (scripts/icc_pki_init.sh --webhook-url)
WEBHOOK_HOST = (E("ICC_ONBOARD_WEBHOOK_HOST", "") or "").strip().lower()  # name step-ca reaches ICC's webhook listener on
WEBHOOK_PORT = int(E("ICC_ONBOARD_WEBHOOK_PORT", "8444") or 8444)
WEBHOOK_BIND = E("ICC_ONBOARD_WEBHOOK_BIND", "0.0.0.0")
CHALLENGE_GRACE_S = 15 * 60       # a SCEP challenge may be retried this long after its first use (devices retry)
TICKET_S = 300                    # download tickets: 5 minutes; one use, a .p12 three
ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
PLATFORMS = {"ios": "iPhone / iPad", "macos": "Mac", "windows": "Windows", "android": "Android", "other": "Other (Linux, ...)",
             "iot": "Printer / camera / IoT"}
ONBOARD_PLATFORMS = ("ios", "macos", "windows", "android", "other")  # what the onboarding page offers (iot: MAB only)
STATUS = ("pending", "enrolled")
HEAD = "# Endpoints (BYOD phones, tablets, laptops) onboarded with Inventory > Endpoints. Public data only: onboarding links\n" \
       "# and SCEP challenges are kept hashed on ICC's data volume, private keys never leave the device.\n"
_lock = threading.Lock()
_tickets = {}
_fails = {}


def scep_enabled():
    return bool(SCEP_PROVISIONER) and bool(WEBHOOK_HOST) and icc_pki.configured()


def _h(s):
    return hashlib.sha256(str(s).encode()).hexdigest()


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ------------------------------------------------------------------ settings (radius.yaml `onboarding:`)
def settings(raw):
    o = raw.get("onboarding") if isinstance(raw, dict) and isinstance(raw.get("onboarding"), dict) else {}
    def num(k, d, lo, hi):
        try:
            return max(lo, min(int(o.get(k) or d), hi))
        except (TypeError, ValueError):
            return d
    return {"ssid": str(o.get("ssid") or "")[:32], "hidden": o.get("hidden") is True, "wired": o.get("wired") is True,
            "linkDays": num("linkDays", 7, 1, 30), "certDays": num("certDays", 365, 1, 730),
            "help": str(o.get("help") or "")[:400]}


def validate_settings(v):
    v = v if isinstance(v, dict) else {}
    ssid = str(v.get("ssid") or "").strip()
    if len(ssid.encode()) > 32:
        raise ValueError("The SSID is at most 32 bytes.")
    if any(c in ssid for c in "<>&\"'\\") or any(ord(c) < 32 for c in ssid):
        raise ValueError("The SSID has a character the profiles cannot carry (< > & \" ' \\).")
    out = settings({"onboarding": {**v, "ssid": ssid}})
    out["help"] = re.sub(r"[\x00-\x1f]", " ", out["help"]).strip()
    return out


# ------------------------------------------------------------------ endpoints (endpoints.yaml)
def slug(name):
    s = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")[:40].strip("-")
    return s or "endpoint"


def validate_endpoint(b, taken):
    name = re.sub(r"[\x00-\x1f]", "", str(b.get("name") or "")).strip()[:80]
    if not name:
        raise ValueError("Give the endpoint a name, e.g. Anna's iPhone.")
    owner = re.sub(r"[\x00-\x1f]", "", str(b.get("owner") or "")).strip()[:80]
    platform = str(b.get("platform") or "other")
    if platform not in PLATFORMS:
        raise ValueError("platform")
    eid = str(b.get("id") or "").strip().lower() or slug(name)
    if not ID_RE.fullmatch(eid):
        raise ValueError("Id: lowercase letters, digits and hyphens, up to 40 characters.")
    if eid in taken:
        if b.get("id"):
            raise ValueError(f"The id {eid} is already used by a device or endpoint.")
        base, n = eid[:36].rstrip("-"), 2
        while f"{base}-{n}" in taken:
            n += 1
        eid = f"{base}-{n}"
    site = str(b.get("site") or "").strip()[:40]
    return {"id": eid, "name": name, "owner": owner, "platform": platform, **({"site": site} if site else {})}


def validate_mac(v, macs_taken, own=""):
    """'' (no MAC) or the normalized MAC; unique among endpoints (macs_taken: {mac: endpoint id})"""
    if v in (None, ""):
        return ""
    mac = icc_radius_policy.norm_mac(v)
    if not mac:
        raise ValueError(f"“{str(v)[:40]}” is not a MAC address (e.g. 3c:22:fb:12:34:56).")
    if int(mac[:2], 16) & 1:
        raise ValueError("That is a multicast MAC address, not a device's.")
    if macs_taken.get(mac) and macs_taken[mac] != own:
        raise ValueError(f"The MAC address {mac} already belongs to {macs_taken[mac]}.")
    return mac


# ------------------------------------------------------------------ links and SCEP challenges (data volume)
def _load():
    try:
        with open(STORE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) and isinstance(d.get("links"), dict) else {"links": {}}
    except (OSError, ValueError):
        return {"links": {}}


def _save(d):
    os.makedirs(DATA, exist_ok=True)
    with open(STORE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(d, f)
    os.chmod(STORE + ".tmp", 0o600)
    os.replace(STORE + ".tmp", STORE)


def new_link(eid, days, by):
    """-> the token (shown once, as part of the link); replaces an older link of the endpoint"""
    tok = secrets.token_urlsafe(32)
    with _lock:
        d = _load()
        d["links"][eid] = {"hash": _h(tok), "created": _now(), "by": by, "expires": int(time.time()) + int(days) * 86400,
                           "usedAt": "", "challenges": [], "challengeAt": 0}
        _save(d)
    return tok


def drop_link(eid):
    with _lock:
        d = _load()
        if d["links"].pop(eid, None) is not None:
            _save(d)


def link_state(eid):
    r = _load()["links"].get(eid)
    if not r:
        return {"state": "none"}
    st = "used" if r.get("usedAt") else "expired" if r.get("expires", 0) < time.time() else "active"
    return {"state": st, "created": r.get("created", ""), "by": r.get("by", ""), "usedAt": r.get("usedAt", ""),
            "expires": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r.get("expires", 0))), "scepStarted": bool(r.get("challengeAt"))}


def lookup(token):
    """token -> endpoint id of an active link, else None"""
    if not token or len(str(token)) > 100:
        return None
    h = _h(token)
    for eid, r in _load()["links"].items():
        if secrets.compare_digest(r.get("hash", ""), h) and not r.get("usedAt") and r.get("expires", 0) >= time.time():
            return eid
    return None


def throttled(ip):
    now = time.time()
    _fails[ip] = [t for t in _fails.get(ip, []) if t > now - 600]
    return len(_fails[ip]) >= 20


def failed(ip):
    _fails.setdefault(ip, []).append(time.time())


def consume(eid):
    with _lock:
        d = _load()
        r = d["links"].get(eid)
        if r and not r.get("usedAt"):
            r["usedAt"] = _now()
            r["challenges"] = []
            _save(d)


def add_challenge(eid):
    ch = secrets.token_urlsafe(24)
    with _lock:
        d = _load()
        r = d["links"].get(eid)
        if not r:
            raise LookupError("link")
        r["challenges"] = (r.get("challenges") or [])[-4:] + [_h(ch)]
        _save(d)
    return ch


def check_challenge(ch):
    """step-ca SCEPCHALLENGE webhook: -> endpoint id if the challenge belongs to an active link. The first use starts a
    grace period (devices retry); after it the challenge is refused, and the link is closed once the certificate is issued."""
    if not ch or len(ch) > 100:
        return None
    h = _h(ch)
    with _lock:
        d = _load()
        for eid, r in d["links"].items():
            if h in (r.get("challenges") or []) and not r.get("usedAt") and r.get("expires", 0) >= time.time():
                if r.get("challengeAt") and time.time() - r["challengeAt"] > CHALLENGE_GRACE_S:
                    return None
                if not r.get("challengeAt"):
                    r["challengeAt"] = int(time.time())
                    _save(d)
                return eid
    return None


def scep_pending(eid):
    r = _load()["links"].get(eid) or {}
    return bool(r.get("challengeAt")) and not r.get("usedAt")


# ------------------------------------------------------------------ download tickets (single use, in memory)
def ticket(name, ctype, data, uses=1):
    """uses: how often it can be downloaded before TICKET_S runs out (a password-protected .p12: a few times)"""
    t = secrets.token_urlsafe(24)
    now = time.time()
    with _lock:
        for k in [k for k, v in _tickets.items() if v[0] < now]:
            _tickets.pop(k, None)
        _tickets[t] = (now + TICKET_S, name, ctype, data, uses)
    return t


def redeem(t):
    with _lock:
        v = _tickets.pop(t or "", None)
        if v and v[4] > 1:
            _tickets[t] = (*v[:4], v[4] - 1)
    return v[1:4] if v and v[0] >= time.time() else None


# ------------------------------------------------------------------ helpers
def pem_der(pem):
    b = re.sub(r"-----[^-]+-----|\s", "", pem if isinstance(pem, str) else pem.decode())
    return base64.b64decode(b)


def root_name(pem):
    """the root certificate's CN: the name the device shows for it"""
    m = re.search(r"CN\s*=\s*([^,/]+)", icc_pki.cert_info(pem)["subject"])
    return m.group(1).strip() if m else ""


def thumb(pem, algo="sha1"):
    return hashlib.new(algo, pem_der(pem)).hexdigest()


def password():
    """PKCS#12 password that is easy to type on a phone: 4 groups of 4 lowercase letters/digits"""
    a = "abcdefghjkmnpqrstuvwxyz23456789"
    return "-".join("".join(secrets.choice(a) for _ in range(4)) for _ in range(4))


def endpoint_sans(eid):
    return [f"uri:urn:icc:device:{eid}"]


def csr_for_endpoint(eid, csr_pem):
    """a CSR from the Windows script: canonical PEM; CN must be the endpoint id (or empty), no other names"""
    info = icc_pki.csr_info(csr_pem)
    if info["cn"] and info["cn"] != eid:
        raise ValueError("The request's name does not match this endpoint.")
    if any(s != f"uri:urn:icc:device:{eid}" for s in info["sans"]):
        raise ValueError("The request asks for names this endpoint cannot have.")
    return icc_pki.openssl("req", "-outform", "PEM", data=csr_pem.encode()).decode()


# ------------------------------------------------------------------ Apple configuration profile
def _uuid():
    return str(uuid.uuid4()).upper()


def eap_apple(server_name, anchors, cert_uuid, eid):
    return {"AcceptEAPTypes": [13], "TLSTrustedServerNames": [server_name], "UserName": eid,
            "TLSAllowTrustExceptions": False, "TLSCertificateIsRequired": True}, {"PayloadCertificateAnchorUUID": anchors, "PayloadCertificateUUID": cert_uuid}


def apple_profile(ep, cfg, server_name, root_pem, int_pem, org, public_url, scep_url="", challenge="", p12=b"", p12_password=""):
    """-> .mobileconfig bytes (unsigned XML plist). SCEP when scep_url + challenge, else the PKCS#12."""
    eid = ep["id"]
    ident = "net.infracc.onboard." + eid
    root_u, int_u, cert_u = _uuid(), _uuid(), _uuid()
    payloads = [
        {"PayloadType": "com.apple.security.root", "PayloadVersion": 1, "PayloadIdentifier": ident + ".root", "PayloadUUID": root_u,
         "PayloadDisplayName": f"{org} Root CA", "PayloadContent": pem_der(root_pem)},
        {"PayloadType": "com.apple.security.pkcs1", "PayloadVersion": 1, "PayloadIdentifier": ident + ".intermediate", "PayloadUUID": int_u,
         "PayloadDisplayName": f"{org} Intermediate CA", "PayloadContent": pem_der(int_pem)},
    ]
    if scep_url and challenge:
        payloads.append({"PayloadType": "com.apple.security.scep", "PayloadVersion": 1, "PayloadIdentifier": ident + ".scep", "PayloadUUID": cert_u,
                         "PayloadDisplayName": f"Device certificate ({eid})",
                         "PayloadContent": {"URL": scep_url, "Name": SCEP_PROVISIONER or "icc", "Subject": [[["CN", eid]]], "Challenge": challenge,
                                            "Keysize": 2048, "Key Type": "RSA", "Key Usage": 5, "Retries": 3, "RetryDelay": 10,
                                            "SubjectAltName": {"uniformResourceIdentifier": [f"urn:icc:device:{eid}"]},
                                            "KeyIsExtractable": False, "AllowAllAppsAccess": False}})
    else:
        payloads.append({"PayloadType": "com.apple.security.pkcs12", "PayloadVersion": 1, "PayloadIdentifier": ident + ".cert", "PayloadUUID": cert_u,
                         "PayloadDisplayName": f"Device certificate ({eid})", "PayloadContent": p12, "Password": p12_password,
                         "PayloadCertificateFileName": f"{eid}.p12"})
    eap, refs = eap_apple(server_name, [root_u, int_u], cert_u, eid)
    if cfg.get("ssid"):
        payloads.append({"PayloadType": "com.apple.wifi.managed", "PayloadVersion": 1, "PayloadIdentifier": ident + ".wifi", "PayloadUUID": _uuid(),
                         "PayloadDisplayName": f"Wi-Fi {cfg['ssid']}", "SSID_STR": cfg["ssid"], "HIDDEN_NETWORK": bool(cfg.get("hidden")),
                         "AutoJoin": True, "EncryptionType": "WPA2", "IsHotspot": False, "ProxyType": "None",
                         "EAPClientConfiguration": eap, **refs})
    if cfg.get("wired") and ep.get("platform") == "macos":
        payloads.append({"PayloadType": "com.apple.firstactiveethernet.managed", "PayloadVersion": 1, "PayloadIdentifier": ident + ".ethernet",
                         "PayloadUUID": _uuid(), "PayloadDisplayName": "Wired network (802.1X)", "EAPClientConfiguration": dict(eap), **refs})
    prof = {"PayloadType": "Configuration", "PayloadVersion": 1, "PayloadIdentifier": ident, "PayloadUUID": _uuid(),
            "PayloadDisplayName": f"{org} network access", "PayloadOrganization": org,
            "PayloadDescription": f"Network access for {ep.get('name') or eid}: trusts the {org} certificate authority, gets a device certificate "
                                  f"and connects to {cfg.get('ssid') or 'the network'} with it. Created by Infra Command Center ({public_url}).",
            "PayloadRemovalDisallowed": False, "PayloadContent": payloads}
    if ep.get("platform") == "macos":
        prof["PayloadScope"] = "System"
    return plistlib.dumps(prof, fmt=plistlib.FMT_XML)


# ------------------------------------------------------------------ Windows (PowerShell script + WLAN/LAN profile XML)
def _eap_windows(server_name, root_sha1):
    tp = " ".join(root_sha1[i:i + 2] for i in range(0, len(root_sha1), 2))
    return f"""<EAPConfig><EapHostConfig xmlns="http://www.microsoft.com/provisioning/EapHostConfig">
  <EapMethod><Type xmlns="http://www.microsoft.com/provisioning/EapCommon">13</Type><VendorId xmlns="http://www.microsoft.com/provisioning/EapCommon">0</VendorId><VendorType xmlns="http://www.microsoft.com/provisioning/EapCommon">0</VendorType><AuthorId xmlns="http://www.microsoft.com/provisioning/EapCommon">0</AuthorId></EapMethod>
  <Config xmlns="http://www.microsoft.com/provisioning/EapHostConfig"><Eap xmlns="http://www.microsoft.com/provisioning/BaseEapConnectionPropertiesV1"><Type>13</Type>
    <EapType xmlns="http://www.microsoft.com/provisioning/EapTlsConnectionPropertiesV1">
      <CredentialsSource><CertificateStore><SimpleCertSelection>true</SimpleCertSelection></CertificateStore></CredentialsSource>
      <ServerValidation><DisableUserPromptForServerValidation>true</DisableUserPromptForServerValidation><ServerNames>{xesc(server_name)}</ServerNames><TrustedRootCA>{tp}</TrustedRootCA></ServerValidation>
      <DifferentUsername>false</DifferentUsername>
      <PerformServerValidation xmlns="http://www.microsoft.com/provisioning/EapTlsConnectionPropertiesV2">true</PerformServerValidation>
      <AcceptServerName xmlns="http://www.microsoft.com/provisioning/EapTlsConnectionPropertiesV2">true</AcceptServerName>
    </EapType></Eap></Config></EapHostConfig></EAPConfig>"""


def wlan_xml(ssid, hidden, server_name, root_sha1):
    return f"""<?xml version="1.0"?>
<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
  <name>{xesc(ssid)}</name>
  <SSIDConfig><SSID><name>{xesc(ssid)}</name></SSID><nonBroadcast>{"true" if hidden else "false"}</nonBroadcast></SSIDConfig>
  <connectionType>ESS</connectionType><connectionMode>auto</connectionMode>
  <MSM><security>
    <authEncryption><authentication>WPA2</authentication><encryption>AES</encryption><useOneX>true</useOneX></authEncryption>
    <OneX xmlns="http://www.microsoft.com/networking/OneX/v1"><authMode>machine</authMode>
{_eap_windows(server_name, root_sha1)}
    </OneX>
  </security></MSM>
</WLANProfile>
"""


def lan_xml(server_name, root_sha1):
    return f"""<?xml version="1.0"?>
<LANProfile xmlns="http://www.microsoft.com/networking/LAN/profile/v1">
  <MSM><security><OneXEnforced>false</OneXEnforced><OneXEnabled>true</OneXEnabled>
    <OneX xmlns="http://www.microsoft.com/networking/OneX/v1"><authMode>machine</authMode>
{_eap_windows(server_name, root_sha1)}
    </OneX>
  </security></MSM>
</LANProfile>
"""


def _ps(s):
    """PowerShell single-quoted string"""
    return "'" + str(s).replace("'", "''") + "'"


def windows_script(ep, cfg, server_name, root_pem, int_pem, org, public_url, token, expires):
    eid = ep["id"]
    root_sha1 = thumb(root_pem)
    wlan = wlan_xml(cfg["ssid"], cfg.get("hidden"), server_name, root_sha1) if cfg.get("ssid") else ""
    lan = lan_xml(server_name, root_sha1) if cfg.get("wired") else ""
    return f"""# Infra Command Center: network access for {ep.get('name') or eid} ({org}).
# Creates a device key (in the TPM when there is one), gets a machine certificate for it from {public_url},
# trusts the {org} root CA and adds the {'Wi-Fi network ' + cfg['ssid'] if cfg.get('ssid') else 'network'} with certificate (EAP-TLS) sign-in.
# Run it once: right-click > Run with PowerShell, and allow it to make changes. The link inside works once,
# until {expires}. SPDX-License-Identifier: Apache-2.0
#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
$Icc = {_ps(public_url)}
$Token = {_ps(token)}
$Device = {_ps(eid)}
$Ssid = {_ps(cfg.get('ssid') or '')}
$Wired = ${'true' if cfg.get('wired') else 'false'}
$RootPem = @'
{root_pem.strip()}
'@
$IntPem = @'
{int_pem.strip()}
'@
$WlanXml = @'
{wlan.strip()}
'@
$LanXml = @'
{lan.strip()}
'@

$me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {{
  Write-Host 'Asking for administrator rights (the certificate goes into the machine store)...'
  Start-Process powershell.exe -Verb RunAs -ArgumentList ('-NoProfile -ExecutionPolicy Bypass -File "' + $PSCommandPath + '"')
  exit
}}
function Step($t) {{ Write-Host ''; Write-Host ('== ' + $t) -ForegroundColor Cyan }}
try {{
  [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
  $dir = Join-Path $env:TEMP ('icc-onboard-' + [guid]::NewGuid().ToString('N'))
  New-Item -ItemType Directory -Path $dir | Out-Null

  Step 'Trusting the {org} certificate authority'
  Set-Content -Path "$dir\\root.crt" -Value $RootPem -Encoding Ascii
  Set-Content -Path "$dir\\intermediate.crt" -Value $IntPem -Encoding Ascii
  Import-Certificate -FilePath "$dir\\root.crt" -CertStoreLocation Cert:\\LocalMachine\\Root | Out-Null
  Import-Certificate -FilePath "$dir\\intermediate.crt" -CertStoreLocation Cert:\\LocalMachine\\CA | Out-Null

  Step 'Creating the device key and certificate request'
  $made = $false
  foreach ($prov in @('Microsoft Platform Crypto Provider', 'Microsoft Software Key Storage Provider')) {{
    $inf = @"
[NewRequest]
Subject = "CN=$Device"
KeyAlgorithm = RSA
KeyLength = 2048
Exportable = FALSE
MachineKeySet = TRUE
ProviderName = "$prov"
RequestType = PKCS10
HashAlgorithm = sha256
KeyUsage = 0xa0
[EnhancedKeyUsageExtension]
OID = 1.3.6.1.5.5.7.3.2
"@
    Set-Content -Path "$dir\\req.inf" -Value $inf -Encoding Ascii
    Remove-Item "$dir\\req.csr" -ErrorAction SilentlyContinue
    & certreq.exe -new -q -machine "$dir\\req.inf" "$dir\\req.csr" | Out-Null
    if ($LASTEXITCODE -eq 0 -and (Test-Path "$dir\\req.csr")) {{ Write-Host ('Key stored with ' + $prov); $made = $true; break }}
  }}
  if (-not $made) {{ throw 'Windows could not create a key (certreq failed).' }}

  Step 'Getting the certificate'
  $body = @{{ token = $Token; csr = (Get-Content "$dir\\req.csr" -Raw) }} | ConvertTo-Json
  $r = Invoke-RestMethod -Method Post -Uri "$Icc/papi/onboard/csr" -ContentType 'application/json' -Body $body
  Set-Content -Path "$dir\\device.crt" -Value $r.pem -Encoding Ascii
  & certreq.exe -accept -q -machine "$dir\\device.crt" | Out-Null
  if ($LASTEXITCODE -ne 0) {{ throw 'Installing the certificate failed (certreq -accept).' }}
  $new = New-Object Security.Cryptography.X509Certificates.X509Certificate2 "$dir\\device.crt"
  $int = New-Object Security.Cryptography.X509Certificates.X509Certificate2 "$dir\\intermediate.crt"
  Get-ChildItem Cert:\\LocalMachine\\My | Where-Object {{ $_.Subject -eq "CN=$Device" -and $_.Issuer -eq $int.Subject -and $_.Thumbprint -ne $new.Thumbprint }} |
    ForEach-Object {{ Write-Host ('Removing the older certificate ' + $_.Thumbprint); Remove-Item $_.PSPath }}
  Write-Host ('Certificate ' + $new.Subject + ', valid until ' + $new.NotAfter.ToString('yyyy-MM-dd'))

  if ($Ssid) {{
    Step "Adding the Wi-Fi network $Ssid"
    Set-Content -Path "$dir\\wlan.xml" -Value $WlanXml -Encoding UTF8
    & netsh.exe wlan add profile filename="$dir\\wlan.xml" user=all
  }}
  if ($Wired) {{
    Step 'Turning on 802.1X for wired adapters'
    Set-Service -Name dot3svc -StartupType Automatic
    Start-Service -Name dot3svc
    Set-Content -Path "$dir\\lan.xml" -Value $LanXml -Encoding UTF8
    Get-NetAdapter -Physical | Where-Object {{ $_.MediaType -eq '802.3' }} | ForEach-Object {{
      & netsh.exe lan add profile filename="$dir\\lan.xml" interface="$($_.Name)"
    }}
  }}
  Remove-Item -Recurse -Force $dir
  Write-Host ''
  Write-Host 'Done. This computer can now connect with its certificate.' -ForegroundColor Green
}} catch {{
  Write-Host ''
  Write-Host ('Onboarding failed: ' + $_.Exception.Message) -ForegroundColor Red
  Write-Host 'Ask your administrator for a new link if this one was used or has expired.'
}}
Read-Host 'Press Enter to close'
"""


# ------------------------------------------------------------------ step-ca webhook listener (HTTPS, cluster-internal)
class Webhook:
    """step-ca calls this for every SCEP enrollment (SCEPCHALLENGE: may this challenge enroll, and as which endpoint?)
    and after issuing (NOTIFYING: here is the certificate). step-ca cannot sign these calls in a standalone ca.json, so ICC
    trusts content, not the caller: challenges are one-time secrets, and a notified certificate counts only if it chains
    to ICC's CA, names an endpoint whose SCEP enrollment is in progress and is not on record yet."""

    def __init__(self, on_cert, log):
        self.on_cert, self.log = on_cert, log
        self.ctx = None
        self.cert_until = 0

    def _ensure_cert(self):
        d = os.path.join(DATA, "onboard")
        os.makedirs(d, exist_ok=True)
        key, crt = os.path.join(d, "webhook.key"), os.path.join(d, "webhook.crt")
        if os.path.exists(crt) and os.path.exists(key) and time.time() < self.cert_until:
            return False
        if os.path.exists(crt) and os.path.exists(key) and not self.cert_until:
            try:
                info = icc_pki.cert_info(open(crt).read().split("-----END CERTIFICATE-----")[0] + "-----END CERTIFICATE-----\n")
                nb = time.mktime(time.strptime(info["notBefore"], "%Y-%m-%dT%H:%M:%SZ"))
                na = time.mktime(time.strptime(info["notAfter"], "%Y-%m-%dT%H:%M:%SZ"))
                chain = icc_pki.cached("root.crt") or b""
                imd = icc_pki.cached("intermediate.crt") or b""
                if chain and imd:  # step-ca verifies the webhook TLS against the current CA: a cert from a previous CA fails it
                    with tempfile.TemporaryDirectory() as v:
                        open(os.path.join(v, "c"), "wb").write(open(crt, "rb").read())
                        open(os.path.join(v, "i"), "wb").write(imd)
                        open(os.path.join(v, "r"), "wb").write(chain)
                        ok = subprocess.run(["openssl", "verify", "-CAfile", os.path.join(v, "i"), "-untrusted", os.path.join(v, "r"),
                                             os.path.join(v, "c")], capture_output=True).returncode == 0
                else:
                    ok = True
                if WEBHOOK_HOST in [s.split(":", 1)[1] for s in info["sans"]] and ok and time.time() < nb + (na - nb) * 2 / 3:
                    self.cert_until = nb + (na - nb) * 2 / 3
                    return True
            except Exception:  # noqa: BLE001
                pass
        with tempfile.TemporaryDirectory() as t:
            k, c = os.path.join(t, "k"), os.path.join(t, "c")
            icc_pki.openssl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", k, "-out", c, "-subj", "/CN=" + WEBHOOK_HOST)
            pem = icc_pki.sign(open(c).read(), WEBHOOK_HOST, [WEBHOOK_HOST], 90, kind="server")
            chain = icc_pki.cached("intermediate.crt").decode()
            with open(key + ".tmp", "w") as f:
                f.write(open(k).read())
            os.chmod(key + ".tmp", 0o600)
            os.replace(key + ".tmp", key)
            with open(crt + ".tmp", "w") as f:
                f.write(pem.strip() + "\n" + chain)
            os.replace(crt + ".tmp", crt)
        self.cert_until = time.time() + 60 * 86400
        self.log("onboarding webhook: new server certificate for", WEBHOOK_HOST)
        return True

    def _context(self):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        d = os.path.join(DATA, "onboard")
        ctx.load_cert_chain(os.path.join(d, "webhook.crt"), os.path.join(d, "webhook.key"))
        return ctx

    def handle(self, path, body):
        """-> response dict"""
        if path == "/scep/challenge":
            eid = check_challenge(str(body.get("scepChallenge") or ""))
            self.log("onboarding webhook: challenge", "accepted for " + eid if eid else "refused")
            return {"allow": True, "data": {"device": eid}} if eid else {"allow": False}
        if path == "/scep/notify":
            raw = (body.get("x509Certificate") or {}).get("raw") if isinstance(body.get("x509Certificate"), dict) else None
            if raw:
                try:
                    der = base64.b64decode(raw)
                    pem = icc_pki.openssl("x509", "-inform", "DER", "-outform", "PEM", data=der).decode()
                    self.on_cert(pem)
                except Exception as ex:  # noqa: BLE001
                    self.log("onboarding webhook: notify failed:", ex)
            return {}
        return None

    def serve(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        hook = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self.rfile.read(n) or b"{}") if 0 < n <= 262144 else {}
                    out = hook.handle(self.path.split("?")[0], body if isinstance(body, dict) else {})
                except Exception as ex:  # noqa: BLE001
                    hook.log("onboarding webhook error:", ex)
                    out = {"allow": False}
                b = json.dumps(out if out is not None else {"error": "not found"}).encode()
                self.send_response(200 if out is not None else 404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

        while True:  # the CA may not be up yet
            try:
                self._ensure_cert()
                self.ctx = self._context()
                break
            except Exception as ex:  # noqa: BLE001
                self.log("onboarding webhook: no server certificate yet:", ex)
                time.sleep(30)
        srv = ThreadingHTTPServer((WEBHOOK_BIND, WEBHOOK_PORT), H)
        srv.daemon_threads = True
        ctx = self.ctx

        def renew():
            while True:
                time.sleep(3600)
                try:
                    if self._ensure_cert():
                        ctx.load_cert_chain(os.path.join(DATA, "onboard", "webhook.crt"), os.path.join(DATA, "onboard", "webhook.key"))
                except Exception as ex:  # noqa: BLE001
                    self.log("onboarding webhook: renewal failed:", ex)
        threading.Thread(target=renew, daemon=True).start()
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        self.log("onboarding webhook listening on", WEBHOOK_PORT, "as", WEBHOOK_HOST)
        srv.serve_forever()


def verify_chain(pem):
    """does the certificate chain to ICC's root through the current intermediate?"""
    root = icc_pki.public_file("root.crt")[0]
    inter = icc_pki.cached("intermediate.crt")
    if not root or not inter:
        return False
    with tempfile.TemporaryDirectory() as d:
        r, i, c = (os.path.join(d, n) for n in ("r", "i", "c"))
        open(r, "wb").write(root)
        open(i, "wb").write(inter)
        open(c, "w").write(pem)
        p = subprocess.run(["openssl", "verify", "-CAfile", r, "-untrusted", i, "-purpose", "sslclient", c], capture_output=True, timeout=20)
        return p.returncode == 0
