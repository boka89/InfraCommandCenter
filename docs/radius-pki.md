# RADIUS and PKI (EAP-TLS, MAB, iPSK)

> **Status: new in 0.6.0-beta, optional** (off unless `pki.enabled` / `radius.enabled`, or the Compose profiles `pki` / `radius`). Shipped: the certificate authority (device certificates issued and revoked from ICC, public CRL), the RADIUS servers (FreeRADIUS, two pods; EAP-TLS, MAB and iPSK with easy-to-read policy sets, authorization profiles, VLAN assignment and a live log) and self-service onboarding of BYOD endpoints (iPhone, iPad, Mac, Windows, Android, Linux) without an MDM. Next steps (user certificates, auto-renewal, OCSP) are in the [roadmap](../ROADMAP.md).

Devices on the network get a machine certificate from ICC's certificate authority and authenticate with it on switch ports and Wi-Fi (802.1X, EAP-TLS). Devices that cannot do 802.1X (printers, cameras, IoT) log in with their MAC address (MAB), and Wi-Fi with identity PSKs (iPSK) gives each group of devices its own passphrase on one SSID. There is no separate RADIUS inventory: every device in `inventory.yaml` has a **RADIUS** tab, and the **Policy** menu holds the BYOD endpoints, the network devices, the rules, the NAS clients, the login log, the CA and all certificates.

Everything sits under the **Policy** menu in the sidebar, with one tab per area:

![Policy menu, Endpoints tab](img/policy-endpoints.png)

The Policy menu:

| Submenu | File | What it holds |
|---|---|---|
| Endpoints | `endpoints.yaml` | BYOD phones, tablets and laptops (onboarding link, certificate) and devices known only by their MAC address (MAB, iPSK), in nestable **identity groups** (`groups:` in the same file) |
| Network devices | `netgroups.yaml` | The inventory's switches, APs, firewalls and gateways (`type: network`) in **network device groups**; which of them are NAS clients is in `radius.yaml` (no secrets) |
| RADIUS policy / RADIUS Logs | `radius.yaml`, `radius-devices.yaml` | Policy sets, authorization rules and profiles, the RADIUS servers, and the live log |
| Certificate authority | `cert-templates.yaml` | Root and intermediate, the CRL, and the signing templates (three predefined, plus your own) |
| Certificates | `pki/certs/` | Every certificate; issuing from a CSR (with or without a device, with a template) sits on top of the page |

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
  admins: [admin]          # who may issue and revoke; empty = every administrator
```

ICC gets only the root certificate and the provisioner key; the intermediate key is mounted into the step-ca pod alone. To use a step-ca you already run, set `pki.deploy: false` and `pki.url`, and add a JWK provisioner like the one in the generated `ca.json`.

### 2b. Docker Compose

```bash
mkdir -p deploy/compose/pki && cp icc-pki/cluster/* deploy/compose/pki/
sudo chown 1000 deploy/compose/pki/{ca.json,intermediate_ca.crt,intermediate_ca_key,password}   # step-ca runs as uid 1000
sudo chown 10001 deploy/compose/pki/{provisioner.key,provisioner.kid}                           # ICC runs as uid 10001
sudo chmod 644 deploy/compose/pki/root_ca.crt                                                  # public; ICC and step-ca both read it
```

Uncomment the three `./pki/...` mounts of the `icc` service and the `ICC_PKI_*` lines in `.env`, then `docker compose --profile pki up -d`. Generate the PKI with `--dns ca`.

## Use

![Policy menu, Certificates tab](img/policy-certs.png)

- **Policy › Endpoints**: the endpoints, added with an onboarding link (certificate) or with a MAC address only (MAB, iPSK), filtered by identity group; **Edit** (name, owner, MAC, group, system, new link, remove). The **Endpoint groups** button opens the identity groups: a tree on the left, the selected group on the right (name, parent, subgroups, members, add or remove members).
- **Policy › Network devices**: the network devices with their group and RADIUS shared secret (masked; the eye shows it); **Edit** sets name/role/address overrides, the group, whether the device is a NAS client, the address its requests come from and its shared secret. The **Network device groups** button opens the groups, laid out like the endpoint groups.
- **Policy › RADIUS policy**: **Policy Sets** (conditions, allowed protocols, hits; open one for its Authentication and Authorization Policy), **Authorization Profiles** (the results) and **RADIUS servers** (health, server certificate renewal, the expired-CRL setting). A "which rule matches?" tester for EAP-TLS and MAB.
- **Policy › RADIUS Logs**: the last logins with the result, the method, policy set › rule › profile, the reason, NAS, SSID, client MAC, VLAN and the RADIUS server that answered.
- **Policy › Certificate authority**: root and intermediate (subject, validity, fingerprint), the CRL (published, next update, number revoked) and its public URLs.
- **Policy › Certificates**: every certificate with search and filters (active, expiring within 30 days, revoked, expired); **Revoke** with a reason and a confirmation.
- **Inventory › device › RADIUS**: the device's certificates, its RADIUS settings (logins allowed, a pinned authorization profile, a VLAN override), which rule applies today, its last logins (and for a NAS, the last requests through it), and **Issue a machine certificate**:
  - *Sign a CSR*: paste a CSR made on the device. The certificate gets the CSR's names plus the device URN.
  - *Generate key + certificate*: for devices that cannot make a key. ICC creates the key, returns a password-protected `.p12` (key, certificate, chain) as a download and keeps nothing.

Every issue and revocation is a commit (`pki: issued certificate … (by <login> via ICC)`) and a changelog line, so it shows under Changelog and on the device's Changes tab.

## RADIUS

### The policy model

![Policy menu, RADIUS policy tab: policy sets](img/policy-rules.png)

- **Policy sets**, in order: the first enabled set whose conditions hold takes the request. Each set allows **EAP-TLS**, **MAB** or both, says what happens to a MAC that is not under Endpoints (*reject*, or *continue* with the identity group **Unknown**), and holds its **authorization rules** plus a **Default** result. The last set, **Default**, has no conditions.
- **Authorization rules**, in order: the first enabled rule whose conditions all hold gives its **authorization profile**; none matches → the set's Default result.
- **Conditions** (all must hold; several values in one condition = any of them): IdentityGroup (endpoint identity group; a parent group matches its subgroups), authentication method, SSID, Network Device Group of the NAS (parents included), NAS, site, device type, the network device group and role of a device that logs in itself.
- **Authorization profiles**: ACCESS_ACCEPT or ACCESS_REJECT; VLAN (`Tunnel-Type`, `Tunnel-Medium-Type`, `Tunnel-Private-Group-Id`), ACL (`Filter-Id`), reauthentication (`Session-Timeout`), and an **identity PSK**. `PermitAccess` and `DenyAccess` are built in.
- A device's RADIUS tab can **pin a profile** (skips the rules) and override the VLAN.

`radius.yaml` written before policy sets (a flat `policies:` list) still works: it reads as one **Default** policy set that allows EAP-TLS only, each old rule becoming a rule and a profile of the same id; the first save writes the new form.

### How a login is decided

Every decision shows up on **Policy › RADIUS Logs**: result, method, the rule that matched, the reason and the VLAN.

![Policy menu, RADIUS Logs tab](img/policy-log.png)

1. **EAP-TLS**: FreeRADIUS runs the handshake; the client certificate must chain to the ICC root. The agent then rejects it if it is revoked (CRL or ICC), expired, unknown to ICC, a server certificate, or its device is gone.
2. **MAB**: the switch or Wi-Fi controller sends the client MAC as user name and password (PAP or CHAP; `aabbccddeeff`, `aa-bb-…`, `aa:bb:…` or `aabb.ccdd.eeff`). FreeRADIUS checks that the password equals the user name, the agent that both are the `Calling-Station-Id` MAC, and looks the MAC up under Endpoints. Anything else (PEAP, a user name and password) is rejected.
3. RADIUS switched off for the device → reject. Then the policy set, the allowed method, the unknown-MAC choice, the pinned profile or the first matching rule, and the profile decide.
4. *Accept* returns the profile's attributes; a device VLAN override wins over the profile's VLAN.

### iPSK Wi-Fi (identity PSK)

One SSID, a different passphrase per group of devices (staff phones, IoT, guests), without 802.1X on the clients:

1. On the controller, set the SSID to WPA2/WPA3-Personal with **MAC filtering / MAC authentication against RADIUS** (Cisco: "MAC filtering" + AAA override, PSK format ASCII; Aruba: MPSK with RADIUS; Meraki: "Identity PSK with RADIUS").
2. Add the devices under **Policy › Endpoints** with their MAC address, in an identity group.
3. Make an **authorization profile** with **Identity PSK** set (and a VLAN if you like).
4. Add a policy set with the condition *SSID equals <your SSID>*, allowing **MAB**, and a rule *IdentityGroup equals <group>* → that profile.

The Access-Accept carries the PSK for each vendor: `Cisco-AVPair = "psk-mode=ascii"` and `"psk=<PSK>"` (Cisco WLC / Catalyst 9800), `Aruba-MPSK-Passphrase`, and `Tunnel-Password` (Meraki and others). A device whose MAC is unknown, or that matches no rule, is refused, so it cannot join with any passphrase.

**NAS shared secrets** typed on Policy › Network devices are kept the same way: on `/data/radius-nas-secrets.json` (mode 0600), never in Git, sent to the agents in the bundle, masked on every page and shown to PKI administrators only on the eye (logged). A NAS client without one falls back to the key named in `radius.yaml` (`secret:`, default the device id) of the mounted NAS Secret below. **RADIUS servers** (Policy › RADIUS policy) lists by name every NAS device a server has no shared secret for, with a link to set it.

PSKs are secrets: `radius.yaml` only says `psk: true`. The PSK itself is on ICC's data volume (`/data/radius-psk.json`, mode 0600) and reaches the RADIUS agents only in their token-protected policy bundle (which they cache with mode 0600). PKI administrators can show it on the profile. Back it up with the data volume.

Policy, endpoint, device and revocation changes reach both RADIUS servers within one poll (15 s) without restarting them. NAS client and CA chain changes restart FreeRADIUS in that pod (about a second; the other pod keeps answering).

If ICC is down, the agents keep using their last bundle. If ICC **and** the CA stay down longer than the CRL's 7 days, the default "CRL expired: reject" stops all logins; set it to "accept" only if availability matters more than revocations.

### Kubernetes

```bash
# optional since 0.6.1 (type the shared secret on Policy > Network devices instead): one key per NAS device id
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

**One node only (K3s with its built-in ServiceLB):** both RADIUS Services want port 1812 on the same node, so the second one stays `pending`. Set `radius.replicas: 1`, or use MetalLB with two addresses, or give each server its own node. For that, label the nodes **before** the install (each RADIUS pod answers only on its own node, so pool `<release>-radius-0` belongs on the node that runs pod `<release>-radius-0`):

```bash
kubectl label node node-a svccontroller.k3s.cattle.io/enablelb=true svccontroller.k3s.cattle.io/lbpool=icc-radius-0
kubectl label node node-b svccontroller.k3s.cattle.io/enablelb=true svccontroller.k3s.cattle.io/lbpool=icc-radius-1
kubectl -n icc get pods -o wide -l app.kubernetes.io/component=radius   # does each pod run on the node of its pool?
```

Both labels are needed: `lbpool` alone does nothing. Once one node has `enablelb`, ServiceLB uses only labelled nodes, so give the node of your ingress (Traefik) the label too.

The chart adds a `<release>-radius` StatefulSet (2 pods, spread over nodes, PodDisruptionBudget 1), one UDP Service per pod (1812/1813, `externalTrafficPolicy: Local` so FreeRADIUS sees the NAS's real address, which the shared secret is matched on), a ConfigMap with the FreeRADIUS configuration and a generated token Secret for ICC and the agents. The agents' metrics (`icc_radius_logins_total`, `icc_radius_bundle_age_seconds`, `icc_radius_crl_seconds_to_next_update`, `icc_radius_server_cert_seconds_left`) are on port 9812 of the headless `<release>-radius` Service. Image: `freeradius/freeradius-server:3.2.11` (`radius.image`); the agent runs from the ICC image.

**Upgrading from the first PKI release:** the CA template now also issues `serverAuth` certificates for the RADIUS servers (token claim `icc_kind=server`). Re-run `scripts/icc_pki_init.sh` (new PKI) or replace the `x509.template` in your `ca.json` with the one the script writes now, update the `icc-pki-ca` Secret and restart the CA pod.

### Docker Compose

```bash
mkdir -p deploy/compose/radius-nas
printf '%s' '<long random secret>' > deploy/compose/radius-nas/sw01-hq    # optional: one file per NAS device id (or type it in ICC)
# .env: ICC_RADIUS_AGENT_TOKEN=<openssl rand -hex 24>, ICC_RADIUS_SERVER_NAME=radius.example.com
docker compose --profile pki --profile radius up -d
```

This runs one RADIUS server on the ICC host (UDP 1812/1813). For the second one, run the `radius-agent` and `radius` services on another host with `ICC_RADIUS_ICC_URL=http://<icc host>:8081/sd/radius` (keep port 8081 on a private network).

### Switches, access points and clients

- **NAS**: add both RADIUS servers (their two addresses, port 1812, the shared secret) to the switch, AP controller or firewall, and on **Policy › Network devices** › Edit tick *NAS client* and type the same shared secret (the address its requests come from defaults to the device's IP). For dynamic VLANs, the switch port or SSID must allow the VLANs your profiles return. For MAB, enable MAC authentication on the port or SSID (Cisco: `mab`, `authentication order dot1x mab`); the NAS must send `Calling-Station-Id`.
- **Clients**: trust the ICC root (`/pki/root.crt`) for the Wi-Fi / 802.1X profile and pin the server name (`radius.serverName`). Without the pin, a rogue access point with any certificate from a public CA could pose as your RADIUS server.
- **Identity**: any outer identity works for EAP-TLS; the certificate identifies the device. For MAB, the MAC address is the identity.

## Onboarding endpoints (BYOD, no MDM)

Phones, tablets and laptops that are not in `inventory.yaml` are **endpoints** (Policy › Endpoints). Small businesses rarely have an MDM, so the owner enrolls the device: an administrator adds the endpoint (name, owner, system) and gets a **one-time link** with a QR code. The owner opens it on the device, at `<public url>/onboard/`, without signing in, and gets what that system installs on its own:

| System | What the page hands out | Key made on |
|---|---|---|
| iPhone, iPad | Configuration profile (`.mobileconfig`): root and intermediate CA, a **SCEP** payload, the Wi-Fi network (EAP-TLS, server name pinned). Install in Safari, then Settings › Profile Downloaded | the device (SCEP) |
| Mac | The same profile, system scope, plus wired 802.1X when switched on | the device (SCEP) |
| Windows | A PowerShell script: trusts the CA, makes the key in the TPM (software key store if there is none), posts the request with the link's token, installs the machine certificate and adds the Wi-Fi (and wired) profile for machine authentication. Run with right-click › Run with PowerShell | the device |
| Android, Linux, other | A PKCS#12 file (key, certificate, CA chain; 3DES so older phones import it) with a one-time password shown on the page, plus the exact Wi-Fi values (EAP-TLS, CA, domain, identity) | ICC (not kept) |

Without SCEP set up, the Apple profile carries a PKCS#12 made by ICC instead (works the same; the key is not created on the device).

Every endpoint gets a **machine certificate**: CN = the endpoint id, `urn:icc:device:<id>`, client auth only. RADIUS sees it as a device of type `endpoint`, so rules can match `types: [endpoint]` (for example a BYOD VLAN). The endpoint's page (Policy › Endpoints › name) has its certificates and RADIUS settings like any device.

**Links.** A link works once and expires after `linkDays` (default 7). ICC stores only a hash of it (on `/data/onboard.json`, never in Git) and shows it once: if it gets lost, make a new one. *New link* on an enrolled endpoint re-enrolls it (new phone, expiring certificate); once the new certificate is issued, the older one is revoked as `superseded`. *Remove* revokes the endpoint's certificates (`cessationOfOperation`) and deletes it. Downloads are single-use tickets valid 5 minutes, so the link's token never appears in a URL that nginx logs.

**Settings** (Endpoints page, saved in `radius.yaml` under `onboarding:`): SSID, hidden network, wired 802.1X (Mac, Windows), link validity, certificate validity, a note shown on the page (who to call).

**Records.** `endpoints.yaml` in the config repository holds `{id, name, owner, platform, site, status, createdAt, createdBy, enrolledAt, enrolledVia}`; enrollments are committed by "Onboarding via ICC" together with the certificate record.

### SCEP for Apple devices

step-ca serves SCEP on the provisioner `icc-scep`; nginx publishes it at `<public url>/scep/icc-scep`. step-ca asks ICC about every enrollment through two webhooks on ICC's internal HTTPS listener (port 8444; its certificate comes from the CA, renewed automatically):

- **challenge**: is the SCEP challenge one ICC handed out in a profile, for a link that is still open? ICC answers with the endpoint id, and the CA template takes the certificate's name from that answer, never from the device's request.
- **notify**: the issued certificate. ICC records it and closes the link, but only if it chains to the CA, names an endpoint whose enrollment is under way and is not on record yet (step-ca cannot sign webhook calls in a plain `ca.json`, so ICC checks content, not the caller). Keep port 8444 cluster-internal.

New PKI: add `--webhook-url` when you create it:

```sh
scripts/icc_pki_init.sh --name "ACME" --dns icc-ca.icc.svc.cluster.local --public-url https://icc.example.com \
  --webhook-url https://icc-sd.icc.svc.cluster.local:8444
```

Existing PKI: `scripts/icc_pki_init.sh --add-scep ./ca.json --ca-dir ./cluster --webhook-url https://icc-sd.icc.svc.cluster.local:8444 --public-url https://icc.example.com` writes `ca.json.new` with the provisioner. `--ca-dir` is a folder with the CA Secret's `intermediate_ca.crt`, `intermediate_ca_key` and `password`: the script signs the SCEP RA (decrypter) certificate with it, which iPhones and iPads require in the GetCACert answer; put it into the CA Secret as `ca.json` and restart step-ca. Then:

```yaml
# values.yaml
onboarding:
  scep: true          # ICC_PKI_SCEP_PROVISIONER=icc-scep, webhook listener on <release>-sd:8444
```

Compose: `--webhook-url https://icc:8444`, and in `.env` `ICC_PKI_SCEP_PROVISIONER=icc-scep` and `ICC_ONBOARD_WEBHOOK_HOST=icc`.

### Notes per system

- **iOS / iPadOS**: Safari only (other browsers cannot install profiles). The profile is not signed, so iOS shows "Unverified"; the root SHA-256 on the page lets the owner compare.
- **Windows**: needs administrator rights (machine certificate). If execution policy blocks the script, the page shows the `powershell -ExecutionPolicy Bypass -File …` line. Windows tells the RADIUS server name and the root by thumbprint in the profile, so it does not prompt.
- **Android**: Settings › Security › Encryption & credentials › Install a certificate › Wi-Fi certificate, then the Wi-Fi values from the page (Android 11+ requires the domain field: it is the RADIUS server name).

## Public endpoints

Served by nginx without a session (they are written into the certificates):

| Path | Content |
|---|---|
| `/pki/root.crt` | Root CA (PEM) |
| `/pki/intermediate.crt` | Intermediate CA (PEM) |
| `/pki/intermediate.crl` | Current CRL (DER), refreshed every 30 minutes and after each revocation; the last good copy is kept on `/data/pki` when the CA is down |
| `/onboard/` | The onboarding page; it works only with a valid link token |
| `/papi/onboard/info\|apple\|windows\|csr\|p12`, `/papi/onboard/dl/<ticket>` | The page's API (`POST {token, ...}`); 20 wrong tokens per 10 minutes block the address for a while |
| `/scep/icc-scep` | step-ca's SCEP endpoint (only with `onboarding.scep`) |

The internal port (8081, cluster-only) also serves `/sd/pki/intermediate.crl` and, for the RADIUS agents with their bearer token, `/sd/radius/bundle`, `/sd/radius/events` and `/sd/radius/server-cert`.

## API

| Method and path | Does |
|---|---|
| `GET /papi/pki[?device=<id>]` | CA certificates, CRL state, certificate records (without PEM), whether you may issue/revoke |
| `GET /papi/pki/cert?serial=<hex>` | One record with its PEM and parsed details |
| `POST /papi/pki/issue` | `{device, mode: "csr", csr}` or `{device, mode: "keygen", password, dns: [...]}`, optional `days` → record + PEM (+ base64 `p12`) |
| `POST /papi/pki/revoke` | `{serial, reason, confirm: true}`; reasons: `unspecified`, `keyCompromise`, `affiliationChanged`, `superseded`, `cessationOfOperation` |

| `GET /papi/radius[?device=<id>]` | Policy sets, profiles (PSKs only as `pskSet`), NAS clients (only `secretSet`), defaults, identity and network device groups, RADIUS servers (with `missingNas`: the NAS devices a server has no shared secret for), hits, the last logins; with `device`: that device's settings, the profiles to pin, its NAS entry and last logins |
| `POST /papi/radius/save` | `{section: "policySets" \| "profiles" \| "nasClients" \| "defaults", value}` (whole section, validated; a profile used by a rule or pinned on a device cannot be deleted; a profile's new PSK goes in `pskValue`) |
| `POST /papi/radius/psk` | `{profile}` → its PSK (PKI administrators, logged) |
| `GET /papi/netgroups` | Network devices, groups, overrides, NAS clients (`secretSet`, never the secret) |
| `POST /papi/netgroups` | `{groups, assign, overrides, nas: [{device, ip, secret?, sharedSecret?}]}`: one commit; `sharedSecret` (6–128 printable characters) goes to the data volume |
| `POST /papi/netgroups/secret` | `{device}` → its stored shared secret (PKI administrators, logged) |
| `POST /papi/radius/device` | `{device, enabled, profile, vlan}` |
| `POST /papi/radius/test` | `{method: "eap-tls", device, nas, ssid}` or `{method: "mab", mac, nas, ssid}` → the decision (PSKs masked) |
| `GET /papi/endpoints` | Endpoints with link state and certificate summary, onboarding settings, whether SCEP is on |
| `POST /papi/endpoints/create` | `{name, owner, platform: ios\|macos\|windows\|android\|other\|iot, site, group, id?}` → endpoint + link (shown once); `{mode: "mab", mac, name?, owner, platform, group}` → endpoint without a link |
| `POST /papi/endpoints/update` | `{id, name?, owner?, mac?, group?, platform?}` |
| `POST /papi/endpoints/groups` | `{groups: [{id, name, parent}], assign: {endpoint: group}}`: the identity group tree |
| `POST /papi/endpoints/link` | `{id}` → a new link (the old one stops working); `{id, revoke: true}` cancels the link |
| `POST /papi/endpoints/delete` | `{id, confirm: true}`: revokes its certificates, removes it and its RADIUS settings |
| `POST /papi/endpoints/settings` | `{value: {ssid, hidden, wired, linkDays, certDays, help}}` |

Writes need the `X-ICC: 1` header like every other write. Issuing, revoking and changing RADIUS settings are limited to `pki.admins` when that list is set.
