# RADIUS and PKI (EAP-TLS)

> **Status: in development.** This release ships the certificate authority: device certificates issued and revoked from ICC, with a public CRL. The RADIUS servers (FreeRADIUS, two pods), RADIUS policies and SCEP/ACME enrollment follow in later releases. The plan is in the [roadmap](../ROADMAP.md).

Devices on the network get a machine certificate from ICC's certificate authority and later authenticate with it on switch ports and Wi-Fi (802.1X, EAP-TLS). There is no separate RADIUS inventory: every device in `inventory.yaml` has a **RADIUS** tab, and the **Policy** menu shows the CA and all certificates.

## How it fits together

| Part | Where | Role |
|---|---|---|
| Root CA | Offline (created by `scripts/icc_pki_init.sh`, kept on a USB key or in a vault) | Signs the intermediate, about once every 10 years. Never in the cluster |
| step-ca | `<release>-ca` StatefulSet, **one pod**, Badger database on a 1 GiB PVC; or the `ca` Compose service | Holds the RSA intermediate key, signs and revokes, generates the CRL (7 days valid, renewed daily and on every revocation) |
| ICC | existing pod | Policy pages and the RADIUS tab; talks to step-ca with 5-minute one-time tokens from a JWK provisioner; keeps one record per certificate in Git; serves the CA certificates and the CRL publicly |
| Config repository | `pki/certs/<serial>.yaml` | Public certificate data (subject, SANs, validity, status, PEM). No private keys |

One CA pod is enough: RADIUS logins only need the CA chain and the CRL, which RADIUS caches. While the CA restarts, issuing and revoking wait; logins continue. If the CA is down for more than the CRL's 7 days, RADIUS will start refusing logins, so treat a CA that stays down as an incident. Back up the CA's PVC (`db-<release>-ca-0`) like ICC's `/data`.

Every certificate carries:

- `urn:icc:device:<inventory id>` as a URI SAN, which ties it to the inventory device (RADIUS will use it to find the device and its policy);
- `clientAuth` as its only extended key usage, so a device certificate cannot pass as the RADIUS server;
- the CRL distribution point `<public url>/pki/intermediate.crl` and the issuer URL `<public url>/pki/intermediate.crt`.

## Set up

### 1. Create the PKI (once, on a trusted workstation)

Needs the [step CLI](https://smallstep.com/docs/step-cli/installation/), `openssl` and `python3`.

```bash
scripts/icc_pki_init.sh --name "ACME" \
  --dns icc-ca.icc.svc.cluster.local \
  --public-url https://icc.example.com \
  --out ./icc-pki
```

- `--dns`: the names step-ca answers on. The first one must be what ICC uses: `<release>-ca.<namespace>.svc.cluster.local` on Kubernetes (`icc-ca.icc.svc.cluster.local` for `helm install icc -n icc`), `ca` with Docker Compose.
- `--public-url`: ICC's public URL. It is written into every certificate (CRL and issuer URLs), so choose it before the first certificate.
- You are asked for a root key password (12+ characters). The intermediate is RSA so SCEP enrollment works later.

The script writes `offline/` (root certificate and encrypted root key: move it off the machine) and `cluster/` (the files for the CA and ICC: delete them after the next step).

### 2a. Kubernetes

```bash
kubectl -n icc create secret generic icc-pki-ca \
  --from-file=ca.json=icc-pki/cluster/ca.json --from-file=root_ca.crt=icc-pki/cluster/root_ca.crt \
  --from-file=intermediate_ca.crt=icc-pki/cluster/intermediate_ca.crt \
  --from-file=intermediate_ca_key=icc-pki/cluster/intermediate_ca_key --from-file=password=icc-pki/cluster/password
kubectl -n icc create secret generic icc-pki-provisioner \
  --from-file=provisioner.key=icc-pki/cluster/provisioner.key --from-file=kid=icc-pki/cluster/provisioner.kid
```

```yaml
# values.yaml
publicUrl: https://icc.example.com
pki:
  enabled: true
  existingSecret: icc-pki-ca
  provisionerSecret: icc-pki-provisioner
  admins: [admin]          # who may issue and revoke; empty = everyone who can sign in
```

ICC gets only the root certificate and the provisioner key; the intermediate key is mounted into the step-ca pod alone. To use a step-ca you already run, set `pki.deploy: false` and `pki.url`, and add a JWK provisioner like the one in the generated `ca.json`.

### 2b. Docker Compose

```bash
mkdir -p deploy/compose/pki && cp icc-pki/cluster/* deploy/compose/pki/
sudo chown 1000 deploy/compose/pki/{ca.json,intermediate_ca.crt,intermediate_ca_key,password}   # step-ca runs as uid 1000
sudo chown 10001 deploy/compose/pki/{provisioner.key,provisioner.kid}                           # ICC runs as uid 10001
```

Uncomment the three `./pki/...` mounts of the `icc` service and the `ICC_PKI_*` lines in `.env`, then `docker compose --profile pki up -d`. Generate the PKI with `--dns ca`.

## Use

- **Policy › Certificate authority**: root and intermediate (subject, validity, fingerprint), the CRL (published, next update, number revoked) and its public URLs.
- **Policy › Certificates**: every certificate with search and filters (active, expiring within 30 days, revoked, expired); **Revoke** with a reason and a confirmation.
- **Inventory › device › RADIUS**: the device's certificates, and **Issue a machine certificate**:
  - *Sign a CSR*: paste a CSR made on the device. The certificate gets the CSR's names plus the device URN.
  - *Generate key + certificate*: for devices that cannot make a key. ICC creates the key, returns a password-protected `.p12` (key, certificate, chain) as a download and keeps nothing.

Every issue and revocation is a commit (`pki: issued certificate … (by <login> via ICC)`) and a changelog line, so it shows under Changelog and on the device's Changes tab.

## Public endpoints

Served by nginx without a session (they are written into the certificates):

| Path | Content |
|---|---|
| `/pki/root.crt` | Root CA (PEM) |
| `/pki/intermediate.crt` | Intermediate CA (PEM) |
| `/pki/intermediate.crl` | Current CRL (DER), refreshed every 30 minutes and after each revocation; the last good copy is kept on `/data/pki` when the CA is down |

The internal port also serves `/sd/pki/intermediate.crl` for the RADIUS pods.

## API

| Method and path | Does |
|---|---|
| `GET /papi/pki[?device=<id>]` | CA certificates, CRL state, certificate records (without PEM), whether you may issue/revoke |
| `GET /papi/pki/cert?serial=<hex>` | One record with its PEM and parsed details |
| `POST /papi/pki/issue` | `{device, mode: "csr", csr}` or `{device, mode: "keygen", password, dns: [...]}`, optional `days` → record + PEM (+ base64 `p12`) |
| `POST /papi/pki/revoke` | `{serial, reason, confirm: true}`; reasons: `unspecified`, `keyCompromise`, `affiliationChanged`, `superseded`, `cessationOfOperation` |

Writes need the `X-ICC: 1` header like every other write.
