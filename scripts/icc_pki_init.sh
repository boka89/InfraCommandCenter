#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Create the PKI for ICC's certificate authority (step-ca): an offline root, an RSA intermediate (RSA so SCEP works
# later), the JWK provisioner ICC signs and revokes with, and step-ca's ca.json. Run it on a trusted workstation,
# not in the cluster. Needs: step (Smallstep CLI), openssl, python3.
#
#   scripts/icc_pki_init.sh --name "ACME" --dns icc-ca.icc.svc.cluster.local --public-url https://icc.example.com [--out ./icc-pki]
#
# --dns         DNS names step-ca answers on, comma separated. The first one is what ICC uses (ICC_PKI_URL), so for
#               the Helm chart use <release>-ca.<namespace>.svc.cluster.local (see `helm template` / NOTES.txt).
# --public-url  ICC's public URL; written into every certificate as CRL distribution point
#               (<url>/pki/intermediate.crl) and issuer URL (<url>/pki/intermediate.crt). Fix it before the first
#               certificate is issued: changing it later only affects new certificates.
# --webhook-url ICC's onboarding webhook listener as step-ca reaches it, e.g. https://icc-sd.icc.svc.cluster.local:8444
#               (Compose: https://icc:8444). Adds the SCEP provisioner "icc-scep" for iPhone/iPad/Mac self-service
#               onboarding: ICC checks every SCEP challenge (one-time, tied to an onboarding link) and fixes the
#               certificate's name to the endpoint. Without it, Apple profiles carry a PKCS#12 made by ICC instead.
#
# Existing PKI, add SCEP to its ca.json (writes <ca.json>.new; put it into the icc-pki-ca Secret, restart step-ca):
#   scripts/icc_pki_init.sh --add-scep ./ca.json --ca-dir ./cluster --webhook-url https://icc-sd.icc.svc.cluster.local:8444 --public-url https://icc.example.com
#   --ca-dir: folder with intermediate_ca.crt, intermediate_ca_key and password (the CA Secret's files); signs the RA
#             certificate iPhones and iPads require in the SCEP GetCACert answer.
#
# Output (<out>):
#   offline/   root_ca.crt + root_ca_key (encrypted). Move to offline storage; needed only to re-sign the intermediate.
#   cluster/   files for the Kubernetes Secrets (or the Compose ./pki folder). Contains private keys: keep it safe,
#              delete it after creating the Secrets.
set -euo pipefail

NAME="" DNS="" PUBLIC_URL="" OUT="./icc-pki" PROV="icc" WEBHOOK="" ADD_SCEP="" SCEP_PROV="icc-scep" CA_DIR=""
ROOT_YEARS=20 INT_YEARS=10 MAX_DAYS=730 DEFAULT_DAYS=365
while [ $# -gt 0 ]; do
  case "$1" in
    --name) NAME="$2"; shift 2 ;;
    --dns) DNS="$2"; shift 2 ;;
    --public-url) PUBLIC_URL="${2%/}"; shift 2 ;;
    --out) OUT="$2"; shift 2 ;;
    --provisioner) PROV="$2"; shift 2 ;;
    --webhook-url) WEBHOOK="${2%/}"; shift 2 ;;
    --add-scep) ADD_SCEP="$2"; shift 2 ;;
    --ca-dir) CA_DIR="$2"; shift 2 ;;
    -h|--help) sed -n '2,30p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
# SCEP provisioner (self-service onboarding of Apple devices). The certificate's name comes from ICC's challenge webhook
# (.Webhooks.icc.device), never from the device's request; client auth only; same CRL / issuer URLs as every certificate.
scep_json() {  # $1 public url, $2 webhook url -> provisioner JSON on stdout
  python3 - "$1" "$2" "$SCEP_PROV" "$MAX_DAYS" "$DEFAULT_DAYS" <<'PY'
import json, sys
url, hook, name, max_days, def_days = sys.argv[1:6]
template = """{
  "subject": {"commonName": {{ toJson .Webhooks.icc.device }}},
  "sans": [{"type": "uri", "value": {{ toJson (print "urn:icc:device:" .Webhooks.icc.device) }}}],
{{- if typeIs "*rsa.PublicKey" .Insecure.CR.PublicKey }}
  "keyUsage": ["keyEncipherment", "digitalSignature"],
{{- else }}
  "keyUsage": ["digitalSignature"],
{{- end }}
  "extKeyUsage": ["clientAuth"],
  "crlDistributionPoints": [%s],
  "issuingCertificateURL": [%s]
}""" % (json.dumps(url + "/pki/intermediate.crl"), json.dumps(url + "/pki/intermediate.crt"))
print(json.dumps({"type": "SCEP", "name": name, "includeRoot": True, "minimumPublicKeyLength": 2048, "encryptionAlgorithmIdentifier": 2,
                  "claims": {"maxTLSCertDuration": f"{int(max_days) * 24}h", "defaultTLSCertDuration": f"{int(def_days) * 24}h"},
                  "options": {"x509": {"template": template}, "webhooks": [
                      {"name": "icc", "url": hook + "/scep/challenge", "kind": "SCEPCHALLENGE", "certType": "X509"},
                      {"name": "icc-notify", "url": hook + "/scep/notify", "kind": "NOTIFYING", "certType": "X509"}]}}))
PY
}
# iOS requires the GetCACert response to carry a dedicated RA certificate first (SecSCEPValidateCACertMessage):
# sign an RSA RA key/cert with the intermediate; it becomes the SCEP provisioner's decrypter.
scep_ra() {  # $1 dir with intermediate_ca.crt, intermediate_ca_key, password; $2 name -> $1/.scep-ra-{key,cert}.pem
  openssl req -new -newkey rsa:2048 -nodes -keyout "$1/.scep-ra-key.pem" -subj "/CN=$SCEP_PROV RA ${2:-ICC}" -out "$1/.scep-ra.csr" 2>/dev/null
  openssl x509 -req -in "$1/.scep-ra.csr" -CA "$1/intermediate_ca.crt" -CAkey "$1/intermediate_ca_key" -passin file:"$1/password" \
    -set_serial "0x$(openssl rand -hex 16)" -days $((INT_YEARS * 365)) -out "$1/.scep-ra-cert.pem" \
    -extfile <(printf 'basicConstraints=CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nsubjectKeyIdentifier=hash\n') 2>/dev/null
  rm -f "$1/.scep-ra.csr"
  [ -s "$1/.scep-ra-cert.pem" ] || { echo "could not sign the SCEP RA certificate with $1/intermediate_ca_key" >&2; exit 1; }
}
if [ -n "$ADD_SCEP" ]; then
  [ -f "$ADD_SCEP" ] && [ -n "$WEBHOOK" ] && [ -n "$PUBLIC_URL" ] || { echo "usage: $0 --add-scep CA.JSON --webhook-url URL --public-url URL" >&2; exit 2; }
  case "$WEBHOOK" in https://*) ;; *) echo "--webhook-url must be https:// (step-ca only calls HTTPS webhooks)" >&2; exit 2 ;; esac
  command -v python3 >/dev/null || { echo "missing: python3" >&2; exit 1; }
  umask 077
  scep_json "$PUBLIC_URL" "$WEBHOOK" > "$ADD_SCEP.scep.tmp"
  if [ -n "$CA_DIR" ]; then scep_ra "$CA_DIR" "$NAME"
  else echo "warning: no --ca-dir, so no RA certificate: iPhones and iPads refuse SCEP without one (Macs and other clients work)" >&2; fi
  python3 - "$ADD_SCEP" "$ADD_SCEP.scep.tmp" "$CA_DIR" <<'PY'
import base64, json, os, sys
cfg = json.load(open(sys.argv[1])); prov = json.load(open(sys.argv[2])); d = sys.argv[3]
if d and os.path.exists(f"{d}/.scep-ra-cert.pem"):
    prov["decrypterCertificate"] = base64.b64encode(open(f"{d}/.scep-ra-cert.pem", "rb").read()).decode()
    prov["decrypterKeyPEM"] = base64.b64encode(open(f"{d}/.scep-ra-key.pem", "rb").read()).decode()
ps = [p for p in cfg["authority"]["provisioners"] if not (p.get("type") == "SCEP" and p.get("name") == prov["name"])]
cfg["authority"]["provisioners"] = ps + [prov]
json.dump(cfg, open(sys.argv[1] + ".new", "w"), indent=2)
PY
  rm -f "$ADD_SCEP.scep.tmp" ${CA_DIR:+"$CA_DIR/.scep-ra-key.pem" "$CA_DIR/.scep-ra-cert.pem"}
  echo "Wrote $ADD_SCEP.new with the SCEP provisioner $SCEP_PROV (webhooks at $WEBHOOK). Replace ca.json in the CA Secret and restart step-ca."
  exit 0
fi
[ -n "$NAME" ] && [ -n "$DNS" ] && [ -n "$PUBLIC_URL" ] || { echo "usage: $0 --name ORG --dns NAME[,NAME] --public-url URL [--out DIR]" >&2; exit 2; }
case "$WEBHOOK" in ""|https://*) ;; *) echo "--webhook-url must be https:// (step-ca only calls HTTPS webhooks)" >&2; exit 2 ;; esac
for c in step openssl python3; do command -v "$c" >/dev/null || { echo "missing: $c" >&2; exit 1; }; done
[ -e "$OUT" ] && { echo "$OUT exists; refusing to overwrite an existing PKI" >&2; exit 1; }
umask 077
mkdir -p "$OUT/offline" "$OUT/cluster"
O="$OUT/offline" C="$OUT/cluster"

# Root CA password: from ICC_PKI_ROOT_PASSWORD_FILE, otherwise prompted. The root key never leaves offline/.
if [ -n "${ICC_PKI_ROOT_PASSWORD_FILE:-}" ]; then cp "$ICC_PKI_ROOT_PASSWORD_FILE" "$O/.root-password"
else
  read -r -s -p "Root CA key password (min 12 characters): " p1; echo
  read -r -s -p "Repeat: " p2; echo
  [ "$p1" = "$p2" ] && [ ${#p1} -ge 12 ] || { echo "passwords differ or are too short" >&2; exit 1; }
  printf '%s' "$p1" > "$O/.root-password"; unset p1 p2
fi
# step-ca decrypts the intermediate key with this generated password (stored next to it in the Secret)
openssl rand -base64 32 | tr -d '\n' > "$C/password"

step certificate create "$NAME Root CA" "$O/root_ca.crt" "$O/root_ca_key" --profile root-ca \
  --kty RSA --size 4096 --not-after "$((ROOT_YEARS * 8760))h" --password-file "$O/.root-password"
step certificate create "$NAME Intermediate CA" "$C/intermediate_ca.crt" "$C/intermediate_ca_key" --profile intermediate-ca \
  --kty RSA --size 3072 --not-after "$((INT_YEARS * 8760))h" \
  --ca "$O/root_ca.crt" --ca-key "$O/root_ca_key" --ca-password-file "$O/.root-password" --password-file "$C/password"
rm -f "$O/.root-password"
cp "$O/root_ca.crt" "$C/root_ca.crt"
[ -n "$WEBHOOK" ] && scep_ra "$C" "$NAME"

# JWK provisioner for ICC: ICC signs one-time tokens with this EC key to issue and revoke certificates
openssl ecparam -name prime256v1 -genkey -noout -out "$C/provisioner.key.tmp"
openssl pkcs8 -topk8 -nocrypt -in "$C/provisioner.key.tmp" -out "$C/provisioner.key"
rm -f "$C/provisioner.key.tmp"
step crypto jwk create "$C/.prov.pub.json" "$C/.prov.priv.json" --from-pem "$C/provisioner.key" --use sig --no-password --insecure --force >/dev/null
step crypto jwk thumbprint < "$C/.prov.pub.json" | tr -d '\n' > "$C/provisioner.kid"

[ -n "$WEBHOOK" ] && scep_json "$PUBLIC_URL" "$WEBHOOK" > "$C/.scep.json"
python3 - "$C" "$DNS" "$PUBLIC_URL" "$PROV" "$MAX_DAYS" "$DEFAULT_DAYS" <<'PY'
import base64, json, os, sys
c, dns, url, prov, max_days, def_days = sys.argv[1:7]
pub = json.load(open(f"{c}/.prov.pub.json"))
pub["kid"] = open(f"{c}/provisioner.kid").read().strip()
# Device certificates: client auth only (a device cert must not pass as the RADIUS server), CRL + issuer URL.
# ICC asks for a server certificate (RADIUS servers) with the token claim icc_kind=server; only ICC holds the provisioner key.
template = """{
  "subject": {{ toJson .Subject }},
  "sans": {{ toJson .SANs }},
{{- if typeIs "*rsa.PublicKey" .Insecure.CR.PublicKey }}
  "keyUsage": ["keyEncipherment", "digitalSignature"],
{{- else }}
  "keyUsage": ["digitalSignature"],
{{- end }}
{{- if eq (print .Token.icc_kind) "server" }}
  "extKeyUsage": ["serverAuth"],
{{- else }}
  "extKeyUsage": ["clientAuth"],
{{- end }}
  "crlDistributionPoints": [%s],
  "issuingCertificateURL": [%s]
}""" % (json.dumps(url + "/pki/intermediate.crl"), json.dumps(url + "/pki/intermediate.crt"))
cfg = {
    "root": "/home/step/certs/root_ca.crt",
    "crt": "/home/step/certs/intermediate_ca.crt",
    "key": "/home/step/secrets/intermediate_ca_key",
    "address": ":9000",
    "dnsNames": [d.strip() for d in dns.split(",") if d.strip()],
    "logger": {"format": "text"},
    "db": {"type": "badgerv2", "dataSource": "/home/step/db"},
    # 7-day CRL, renewed daily and on every revocation: RADIUS keeps working ~a week if the CA is down
    "crl": {"enabled": True, "generateOnRevoke": True, "cacheDuration": "168h", "renewPeriod": "24h"},
    "authority": {"provisioners": [{
        "type": "JWK", "name": prov, "key": pub,
        "claims": {"minTLSCertDuration": "5m", "maxTLSCertDuration": f"{int(max_days) * 24}h",
                   "defaultTLSCertDuration": f"{int(def_days) * 24}h", "disableRenewal": False},
        "options": {"x509": {"template": template}},
    }]},
    "tls": {"minVersion": 1.2, "maxVersion": 1.3, "renegotiation": False},
}
if os.path.exists(f"{c}/.scep.json"):
    scep = json.load(open(f"{c}/.scep.json"))
    if os.path.exists(f"{c}/.scep-ra-cert.pem"):
        scep["decrypterCertificate"] = base64.b64encode(open(f"{c}/.scep-ra-cert.pem", "rb").read()).decode()
        scep["decrypterKeyPEM"] = base64.b64encode(open(f"{c}/.scep-ra-key.pem", "rb").read()).decode()
    cfg["authority"]["provisioners"].append(scep)
json.dump(cfg, open(f"{c}/ca.json", "w"), indent=2)
PY
rm -f "$C/.prov.pub.json" "$C/.prov.priv.json" "$C/.scep.json" "$C/.scep-ra-key.pem" "$C/.scep-ra-cert.pem"
chmod 644 "$O/root_ca.crt" "$C/root_ca.crt" "$C/intermediate_ca.crt"   # public certificates: ICC and step-ca run as different users

cat <<EOF

PKI created in $OUT
  Root CA:          $(openssl x509 -in "$O/root_ca.crt" -noout -subject -nameopt RFC2253 | sed 's/^subject=//')
  Root SHA-256:     $(openssl x509 -in "$O/root_ca.crt" -noout -fingerprint -sha256 | sed 's/^.*=//')
  Provisioner:      $PROV (kid $(cat "$C/provisioner.kid"))
  SCEP onboarding:  $([ -n "$WEBHOOK" ] && echo "$SCEP_PROV, webhooks at $WEBHOOK" || echo "off (add later with --add-scep)")

1. Move $O to offline storage (USB key, password manager attachment). It is not needed to run the CA.
2. Kubernetes (Helm values pki.enabled=true, pki.existingSecret=icc-pki-ca, pki.provisionerSecret=icc-pki-provisioner):
     kubectl -n <namespace> create secret generic icc-pki-ca \\
       --from-file=ca.json=$C/ca.json --from-file=root_ca.crt=$C/root_ca.crt \\
       --from-file=intermediate_ca.crt=$C/intermediate_ca.crt --from-file=intermediate_ca_key=$C/intermediate_ca_key \\
       --from-file=password=$C/password
     kubectl -n <namespace> create secret generic icc-pki-provisioner \\
       --from-file=provisioner.key=$C/provisioner.key --from-file=kid=$C/provisioner.kid
   Docker Compose: copy $C to deploy/compose/pki/ and start with --profile pki.
3. Delete $C once the Secrets exist.
EOF
