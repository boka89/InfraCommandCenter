# RADIUS and PKI (EAP-TLS)

> **Status: in development.** Ready: the certificate authority (device certificates issued and revoked from ICC, public CRL) and the RADIUS servers (FreeRADIUS, two pods, EAP-TLS with rules, VLAN assignment and a login log). Next: a self-service onboarding page for endpoints (Windows, macOS, iOS/iPadOS, Android) without MDM. The plan is in the [roadmap](../ROADMAP.md).

Devices on the network get a machine certificate from ICC's certificate authority and authenticate with it on switch ports and Wi-Fi (802.1X, EAP-TLS). There is no separate RADIUS inventory: every device in `inventory.yaml` has a **RADIUS** tab, and the **Policy** menu holds the rules, the NAS clients, the login log, the CA and all certificates.

## How it fits together

| Part | Where | Role |
|---|---|---|
| Root CA | Offline (created by `scripts/icc_pki_init.sh`, kept on a USB key or in a vault) | Signs the intermediate, about once every 10 years. Never in the cluster |
| step-ca | `<release>-ca` StatefulSet, **one pod**, Badger database on a 1 GiB PVC; or the `ca` Compose service | Holds the RSA intermediate key, signs and revokes, generates the CRL (7 days valid, renewed daily and on every revocation) |
| ICC | existing pod | Policy pages and the RADIUS tab; talks to step-ca with 5-minute one-time tokens from a JWK provisioner; keeps one record per certificate in Git; serves the CA certificates and the CRL publicly |
| Config repository | `pki/certs/<serial>.yaml`, `radius.yaml`, `radius-devices.yaml` | Public certificate data (subject, SANs, validity, status, PEM; no private keys), RADIUS rules, NAS clients and per-device settings |
| FreeRADIUS + ICC agent | `<release>-radius` StatefulSet, **two pods**, each with its own address; or the `radius` Compose profile | EAP-TLS. The agent sidecar pulls a policy bundle from ICC every 15 s, keeps the last good copy, decides every login locally (certificate, revocation, rules, VLAN) and reports logins back |

One CA pod is enough: RADIUS logins only need the CA chain and the CRL, which RADIUS caches. While the CA restarts, issuing and revoking wait; logins continue. If the CA is down for more than the CRL's 7 days, RADIUS will start refusing logins, so treat a CA that stays down as an incident. Back up the CA's PVC (`db-<release>-ca-0`) like ICC's `/data`.

Every certificate carries:

- `urn:icc:device:<inventory id>` as a URI SAN, which ties it to the inventory device (RADIUS will use it to find the device and its policy);
- `clientAuth` as its only extended key usage, so a device certificate cannot pass as the RADIUS server (the RADIUS servers' own certificates get `serverAuth`);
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

- **Policy › RADIUS rules**: the RADIUS servers and their health, the ordered rules (first match wins), the defaults and a "which rule matches?" tester.
- **Policy › NAS clients**: switches, access points and firewalls allowed to send RADIUS requests (inventory devices, source IP, secret name).
- **Policy › Logins**: the last logins with the result, the reason, the rule, NAS, SSID, client MAC, VLAN and the RADIUS server that answered.
- **Policy › Certificate authority**: root and intermediate (subject, validity, fingerprint), the CRL (published, next update, number revoked) and its public URLs.
- **Policy › Certificates**: every certificate with search and filters (active, expiring within 30 days, revoked, expired); **Revoke** with a reason and a confirmation.
- **Inventory › device › RADIUS**: the device's certificates, its RADIUS settings (logins allowed, a pinned rule, a VLAN override), which rule applies today, its last logins (and for a NAS, the last requests through it), and **Issue a machine certificate**:
  - *Sign a CSR*: paste a CSR made on the device. The certificate gets the CSR's names plus the device URN.
  - *Generate key + certificate*: for devices that cannot make a key. ICC creates the key, returns a password-protected `.p12` (key, certificate, chain) as a download and keeps nothing.

Every issue and revocation is a commit (`pki: issued certificate … (by <login> via ICC)`) and a changelog line, so it shows under Changelog and on the device's Changes tab.

## RADIUS

### How a login is decided

1. FreeRADIUS runs the EAP-TLS handshake: the client certificate must chain to the ICC root. Anything else (another CA, no certificate, PEAP or PAP) is rejected right there.
2. FreeRADIUS asks the agent in the same pod (localhost, no network hop). The agent rejects the login if the certificate is revoked (in the CRL or marked revoked in ICC), expired, unknown to ICC, a server certificate, or its device is no longer in the inventory, or if RADIUS is switched off for that device.
3. The device's pinned rule applies if it has one, otherwise the first enabled rule whose conditions all match: device type, site, NAS, SSID (empty condition = any).
4. *Accept* returns the VLAN (`Tunnel-Type`, `Tunnel-Medium-Type`, `Tunnel-Private-Group-Id`), `Filter-Id` and `Session-Timeout` when set; a device VLAN override wins over the rule's VLAN. *Reject*, or no rule matched with the default "reject", refuses the login.

Rule, device and revocation changes reach both RADIUS servers within one poll (15 s) without restarting them. NAS client and CA chain changes restart FreeRADIUS in that pod (about a second; the other pod keeps answering).

If ICC is down, the agents keep using their last bundle. If ICC **and** the CA stay down longer than the CRL's 7 days, the default "CRL expired: reject" stops all logins; set it to "accept" only if availability matters more than revocations.

### Kubernetes

```bash
# one key per NAS secret name you will use on Policy > NAS clients
kubectl -n icc create secret generic icc-radius-nas --from-literal=sw01-hq='<long random secret>' --from-literal=ap01-hq='<…>'
```

```yaml
# values.yaml (on top of the pki block)
radius:
  enabled: true
  serverName: radius.example.com     # in the RADIUS server certificate; clients pin it. Default radius.<publicUrl host>
  nasSecret: icc-radius-nas
  service:
    loadBalancerIPs: [10.10.0.61, 10.10.0.62]   # one fixed address per RADIUS server (MetalLB, k3s ServiceLB)
```

The chart adds a `<release>-radius` StatefulSet (2 pods, spread over nodes, PodDisruptionBudget 1), one UDP Service per pod (1812/1813, `externalTrafficPolicy: Local` so FreeRADIUS sees the NAS's real address, which the shared secret is matched on), a ConfigMap with the FreeRADIUS configuration and a generated token Secret for ICC and the agents. The agents' metrics (`icc_radius_logins_total`, `icc_radius_bundle_age_seconds`, `icc_radius_crl_seconds_to_next_update`, `icc_radius_server_cert_seconds_left`) are on port 9812 of the headless `<release>-radius` Service. Image: `freeradius/freeradius-server:3.2.11` (`radius.image`); the agent runs from the ICC image.

**Upgrading from the first PKI release:** the CA template now also issues `serverAuth` certificates for the RADIUS servers (token claim `icc_kind=server`). Re-run `scripts/icc_pki_init.sh` (new PKI) or replace the `x509.template` in your `ca.json` with the one the script writes now, update the `icc-pki-ca` Secret and restart the CA pod.

### Docker Compose

```bash
mkdir -p deploy/compose/radius-nas
printf '%s' '<long random secret>' > deploy/compose/radius-nas/sw01-hq    # one file per NAS secret name
# .env: ICC_RADIUS_AGENT_TOKEN=<openssl rand -hex 24>, ICC_RADIUS_SERVER_NAME=radius.example.com
docker compose --profile pki --profile radius up -d
```

This runs one RADIUS server on the ICC host (UDP 1812/1813). For the second one, run the `radius-agent` and `radius` services on another host with `ICC_RADIUS_ICC_URL=http://<icc host>:8081/sd/radius` (keep port 8081 on a private network).

### Switches, access points and clients

- **NAS**: add both RADIUS servers (their two addresses, port 1812, the shared secret) to the switch, AP controller or firewall, and the device to **Policy › NAS clients** with the address its requests come from. For dynamic VLANs, the switch port or SSID must allow the VLANs your rules return.
- **Clients**: trust the ICC root (`/pki/root.crt`) for the Wi-Fi / 802.1X profile and pin the server name (`radius.serverName`). Without the pin, a rogue access point with any certificate from a public CA could pose as your RADIUS server.
- **Identity**: any outer identity works; the certificate identifies the device.

## Public endpoints

Served by nginx without a session (they are written into the certificates):

| Path | Content |
|---|---|
| `/pki/root.crt` | Root CA (PEM) |
| `/pki/intermediate.crt` | Intermediate CA (PEM) |
| `/pki/intermediate.crl` | Current CRL (DER), refreshed every 30 minutes and after each revocation; the last good copy is kept on `/data/pki` when the CA is down |

The internal port (8081, cluster-only) also serves `/sd/pki/intermediate.crl` and, for the RADIUS agents with their bearer token, `/sd/radius/bundle`, `/sd/radius/events` and `/sd/radius/server-cert`.

## API

| Method and path | Does |
|---|---|
| `GET /papi/pki[?device=<id>]` | CA certificates, CRL state, certificate records (without PEM), whether you may issue/revoke |
| `GET /papi/pki/cert?serial=<hex>` | One record with its PEM and parsed details |
| `POST /papi/pki/issue` | `{device, mode: "csr", csr}` or `{device, mode: "keygen", password, dns: [...]}`, optional `days` → record + PEM (+ base64 `p12`) |
| `POST /papi/pki/revoke` | `{serial, reason, confirm: true}`; reasons: `unspecified`, `keyCompromise`, `affiliationChanged`, `superseded`, `cessationOfOperation` |

| `GET /papi/radius[?device=<id>]` | Rules, NAS clients, defaults, RADIUS servers, the last logins; with `device`: that device's settings, the rules to pin, its NAS entry and last logins |
| `POST /papi/radius/save` | `{section: "policies" \| "nasClients" \| "defaults", value}` (whole section, validated; a rule pinned on a device cannot be deleted) |
| `POST /papi/radius/device` | `{device, enabled, policy, vlan}` |
| `POST /papi/radius/test` | `{device, nas, ssid}` → the decision for a valid certificate of that device |

Writes need the `X-ICC: 1` header like every other write. Issuing, revoking and changing RADIUS settings are limited to `pki.admins` when that list is set.
