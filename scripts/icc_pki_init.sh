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
#
# Output (<out>):
#   offline/   root_ca.crt + root_ca_key (encrypted). Move to offline storage; needed only to re-sign the intermediate.
#   cluster/   files for the Kubernetes Secrets (or the Compose ./pki folder). Contains private keys: keep it safe,
#              delete it after creating the Secrets.
set -euo pipefail

NAME="" DNS="" PUBLIC_URL="" OUT="./icc-pki" PROV="icc"
ROOT_YEARS=20 INT_YEARS=10 MAX_DAYS=730 DEFAULT_DAYS=365
while [ $# -gt 0 ]; do
  case "$1" in
    --name) NAME="$2"; shift 2 ;;
    --dns) DNS="$2"; shift 2 ;;
    --public-url) PUBLIC_URL="${2%/}"; shift 2 ;;
    --out) OUT="$2"; shift 2 ;;
    --provisioner) PROV="$2"; shift 2 ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
[ -n "$NAME" ] && [ -n "$DNS" ] && [ -n "$PUBLIC_URL" ] || { echo "usage: $0 --name ORG --dns NAME[,NAME] --public-url URL [--out DIR]" >&2; exit 2; }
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

# JWK provisioner for ICC: ICC signs one-time tokens with this EC key to issue and revoke certificates
openssl ecparam -name prime256v1 -genkey -noout -out "$C/provisioner.key.tmp"
openssl pkcs8 -topk8 -nocrypt -in "$C/provisioner.key.tmp" -out "$C/provisioner.key"
rm -f "$C/provisioner.key.tmp"
step crypto jwk create "$C/.prov.pub.json" "$C/.prov.priv.json" --from-pem "$C/provisioner.key" --use sig --no-password --insecure --force >/dev/null
step crypto jwk thumbprint < "$C/.prov.pub.json" | tr -d '\n' > "$C/provisioner.kid"

python3 - "$C" "$DNS" "$PUBLIC_URL" "$PROV" "$MAX_DAYS" "$DEFAULT_DAYS" <<'PY'
import json, sys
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
json.dump(cfg, open(f"{c}/ca.json", "w"), indent=2)
PY
rm -f "$C/.prov.pub.json" "$C/.prov.priv.json"

cat <<EOF

PKI created in $OUT
  Root CA:          $(openssl x509 -in "$O/root_ca.crt" -noout -subject -nameopt RFC2253 | sed 's/^subject=//')
  Root SHA-256:     $(openssl x509 -in "$O/root_ca.crt" -noout -fingerprint -sha256 | sed 's/^.*=//')
  Provisioner:      $PROV (kid $(cat "$C/provisioner.kid"))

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
