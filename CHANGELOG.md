# Changelog

All notable changes to ICC. The format follows [Keep a Changelog](https://keepachangelog.com/) and versions follow [SemVer](https://semver.org/) (pre-1.0: minor versions may break).

## [0.8.1-beta] — 2027-01-01

What happens when a Proxmox node goes offline, asked by a reader of the Proxmox forum.

### Added
- **Every Proxmox node is asked for itself.** The new target list `/sd/proxmox.json` has all nodes of the inventory. A node that stops answering is down, and the others keep reporting the cluster. Existing Proxmox scrape jobs need a small change for this: see [monitoring.md](docs/monitoring.md#proxmox).
- The Proxmox exporter can be deployed with ICC (chart: `monitoring.proxmox`, compose: profile `proxmox`).

### Fixed
- **No data is no longer reported as "OK again".** When Proxmox, probe, Kubernetes or Argo CD data stopped, open alarms that depended on it were closed. They now stay open until ICC can see the item again.
- When all Proxmox data stops, a P2 alarm is sent. Before, only the Alarms page had a notice.
- Item charts end at the current time, show gaps, and say "no data for 3h 0m" when the last value is old. Before, an old value was called "now".
- A guest whose Proxmox node is offline shows an unknown state. Before, it could stay "up" with its last values, because Proxmox repeats them for a while.
- A node that lost the cluster quorum can no longer make the others look offline.

## [0.8.0-beta] — 2027-01-01

### Added
- **Design › Blueprints**: the standards and templates that new sites, servers and apps are built from, kept as text files in the configuration repository. YAML shows as readable tables, every file has its history, and administrators can edit YAML and Markdown in the browser. Save checks the syntax and commits to Git. Blueprints never change what already exists; scripts in the folder are shown but not editable.
- `ICC_BLUEPRINTS_DIR` for a blueprints folder outside the configuration path (default `<config path>/blueprints`).
- The example configuration has a small set of blueprints.

## [0.7.2-beta] — 2026-12-23

A second homelab test, this time with real network access: a virtual switch and access point with 802.1X, two RADIUS servers on two nodes, PCs, cameras and a virtual Android phone.

### Added
- **RADIUS Logs show network devices that are refused**: a wrong shared secret, or a switch or access point that is not a NAS client. Before, only the FreeRADIUS container log had them.
- RADIUS Logs group a device that keeps trying into one row with a count.

### Fixed
- A device whose certificate is revoked, expired or missing no longer shows "accepted" on its RADIUS tab. The rule test says it too.
- RADIUS pods stop at once instead of after 30 seconds, so an update leaves each server away only for a moment.
- Networks: a DHCP range without `enabled: true` counts as on, and `end` is accepted for `stop`. Before, the page said "DHCP off".
- RADIUS Logs show names of policy sets, rules and profiles instead of their ids, and dates stay on one line.
- Endpoint pages of MAC-only devices say "MAB", not "waiting".
- Onboarding page: the certificate file can be downloaded again (3 times in 5 minutes) when a phone loses the first download, and the Wi-Fi values name the CA certificate as the phone shows it.
- The numbers on the Policy pages say that they count certificates.
- Docs: K3s with two RADIUS servers needs two node labels, and which node gets which.

## [0.7.1-beta] — 2026-12-23

A full test of 0.7.0 in a homelab (K3s, Active Directory, Keycloak, Gitea, FreeRADIUS, step-ca, Hermes) found 43 problems. They are fixed here.

### Fixed: important
- **RADIUS on Kubernetes loaded changes only after a pod restart.** New network devices, shared secrets and renewed server certificates now reach FreeRADIUS within seconds.
- **A RADIUS condition with nothing chosen was dropped on Save, and the rule then matched everyone.** Save now refuses it and names the rule.
- **LDAPS to Samba and other home-made CAs failed** with "Missing Authority Key Identifier". The certificate chain and the host name are still checked.
- **Docker Compose with the certificate authority did not start**: the CA could not write its volume and ICC could not read the root certificate.
- **A Git server that is gone made Save hang for over a minute.** ICC now says so after about 10 seconds (`ICC_GIT_TIMEOUT`), and `/papi/health` shows it.

### Added
- `ICC_CA_FILE` (chart: `trustedCA`): your own CA for SSO, Hermes, webhook, mail and metrics.
- Hermes answers and planner tasks show tables and line breaks.
- Docs: pages that `nav.yml` does not name are listed under "Other pages".
- Releases are made by the workflow when the version changes on `main`.

### Fixed
- Certificate authority: no more red errors for 30 minutes on a fresh install.
- "Healthy" is no longer shown when there is no data, the metrics backend hangs, or an item's state is unknown.
- Refused requests no longer leave their body in the connection.
- Page titles match the tabs. Endpoint pages belong to Policy. Config lists every file.
- The Save bar no longer covers the last row or breaks into two lines. On phones the open tab stays in sight.
- Hermes: "not set up yet" instead of an error when no agent is configured; no chat hint for people without AI access.
- Access: "Everyone else" is described correctly when both LDAP and SSO are on.
- RADIUS servers no longer show an old error after they recovered. The agent container reports its own health in Compose.
- `radius.nasSecret` is optional in the chart.
- Alarm chats name the site. Onboarding day fields have labels. Networks explains missing controller credentials. Plurals, spacing and empty states.

## [0.7.0-beta] — 2026-12-23

### Added
- **Roles**: viewer, operator and administrator, plus a separate switch for AI access, per person or per LDAP / SSO group. Checked on the server for every request; changes count at once. Until you save rules, everyone who can sign in stays an administrator and the Access page says so ([docs/access.md](docs/access.md)).
- **Access page rebuilt.** Search people and groups in LDAP / Active Directory, give them a role and AI access, block and unblock sign-in, see who has signed in and why they may do what they may do. A Directory tab shows each LDAP server (reachable, TLS, certificate expiry, service account) and the members of the groups in use. One Save, one commit.
- **Alarms without a browser**: ICC checks alarms on the server every minute and reports start and end to a chat webhook (Discord, Slack, Mattermost, Teams), by e-mail, or through the Hermes webhook, with a test button ([docs/monitoring.md](docs/monitoring.md#alarms-without-a-browser)).
- **Encrypted backup and restore** of everything that is not in Git: Design › Config or `icc_api.py backup` / `restore` ([docs/operations.md](docs/operations.md#backup-and-restore)).
- **Keyboard access**: rows, cards and tasks can be reached and opened from the keyboard, and every control has a name for screen readers.

### Changed
- New look: key figures as tiles that are coloured only when something is wrong, clearer cards in both themes, Kubernetes node load on the Overview, the Planner board fits without scrolling.
- Phones: the header is one compact row and the menu; the Access page shows one block per person instead of a wide table.
- **AI chats are private** to the person who started them. Alarm and Planner runs are visible to everyone with AI access.
- Sign-in lockout counts per person and address, so one person's mistakes no longer lock out an office behind one address. `ICC_TRUSTED_PROXIES` / `trustedProxies` tells ICC which proxies to trust for the client address.
- `ICC_NOTIFY_URL`, if set, now also gets P1 and P2 alarms (`ICC_ALERTS=false` switches it off).
- Who may issue and revoke certificates: administrators, limited further by `ICC_PKI_ADMINS`.

### Fixed
- Missing metrics were shown as "All OK". ICC now shows Unknown, Not monitored or No data.
- An alarm without a priority had a green "All OK" label in the alarm list.
- Security headers (CSP, frame and type protection) were missing on most pages.
- A slow or unreachable Git server froze every page while a change was saved. A refused push no longer leaves the change in the local copy.
- `/healthz` stayed green when the API was stuck, so Kubernetes and Docker never restarted it.

### Tests
- `tests/access_test.py` (roles and directory against a real OpenLDAP), `tests/ops_test.py` (alarms, lockout, slow Git, backup) and `tests/ui_test.py` (real browser through the real nginx configuration) run in CI.

## [0.6.1-beta] — 2026-12-14

### Changed
- **Policy › Endpoints** lists the endpoints only, full width, with a search and an identity group filter (or "Without a group"). One **Edit** per row opens name, owner, MAC, group and system, with New link, Cancel link and Remove; **Add endpoint** opens the add form. The onboarding settings stay below the list.
- **Endpoint groups** has its own button on the Endpoints page (`#/endpoints?v=groups`): the group tree on the left, the selected group on the right with its name, parent, subgroups and members (add a member, take one out, delete the group with a confirmation), and an overview of all groups and of the endpoints without a group. New group puts the cursor in the name field. Switching between Endpoints and Endpoint groups keeps unsaved changes; one Save commits both.
- **Policy › Network devices** works the same way: the device list (group, role, address, RADIUS shared secret, one Edit per row for the overrides, the group and the NAS settings) and a **Network device groups** button (`#/netdev?v=groups`) with the same group editor.
- Both pages fit phones: the group editor becomes one column and the lists keep the columns that identify a row.

### Added
- **NAS shared secrets in ICC.** Policy › Network devices › Edit: tick *NAS client*, set the address its requests come from and type the shared secret. It is kept on ICC's data volume (`/data/radius-nas-secrets.json`, 0600), never in Git, and reaches the RADIUS agents only in their token-protected bundle. The Kubernetes Secret / `.env` files keep working for NAS clients without one. `POST /papi/netgroups/secret` shows a stored secret to PKI administrators (logged).
- **Secrets are masked everywhere, with an eye button to show them:** NAS shared secrets (list, edit form, a device's RADIUS tab), identity PSKs on Authorization Profiles, and the `.p12` password when generating a key. A stored secret is fetched from the server only when the eye is pressed.
- **RADIUS servers** (Policy › RADIUS policy) names the NAS devices a server has no shared secret for, on which servers, with a "Set the shared secret" link that opens that device's Edit row, instead of only "N without secret".

### Fixed
- The RADIUS policy pages no longer send the NAS secret key names to the browser (a secret typed into the old key-name field showed in plain text). If you did that, see [upgrading.md](docs/upgrading.md).

## [0.6.0-beta] — 2026-12-14

### Added
- **PKI for RADIUS EAP-TLS (milestone 1):** optional certificate authority ([docs/radius-pki.md](docs/radius-pki.md)).
  - `scripts/icc_pki_init.sh` creates an offline RSA root, an RSA intermediate, a JWK provisioner for ICC and step-ca's `ca.json` (7-day CRL, client-auth-only device certificates with CRL and issuer URLs).
  - Helm: `pki.enabled` deploys step-ca as one pod (`<release>-ca`, Badger database on a PVC) from `pki.existingSecret`; ICC gets the root and the provisioner key from `pki.provisionerSecret`. Compose: profile `pki`.
  - New **Policy** menu: Certificate authority (root, intermediate, CRL) and Certificates (search, filters, revoke with reason and confirmation). New **RADIUS** tab on inventory devices: the device's certificates, sign a CSR, or generate a key + certificate as a password-protected `.p12` download (the key is not kept).
  - Certificate records in the config repository (`pki/certs/<serial>.yaml`, one commit + changelog line per issue or revocation; no private keys). Every certificate carries `urn:icc:device:<id>`.
  - Public, no sign-in: `/pki/root.crt`, `/pki/intermediate.crt`, `/pki/intermediate.crl` (cached on `/data/pki`, refreshed every 30 minutes and after each revocation); internal `/sd/pki/intermediate.crl` for RADIUS.
  - `ICC_PKI_*` settings ([configuration.md](docs/configuration.md)); `ICC_PKI_ADMINS` limits who may issue and revoke. The image now includes the `openssl` CLI.
  - Test: `tests/pki_test.py` (CI) against a fake step-ca.
- **RADIUS for EAP-TLS (milestone 2):** FreeRADIUS servers driven by ICC ([docs/radius-pki.md](docs/radius-pki.md#radius)).
  - Helm: `radius.enabled` deploys `<release>-radius`, two pods (FreeRADIUS 3.2 + the ICC agent sidecar), one UDP Service per pod with a fixed address, a PodDisruptionBudget and a generated agent token. Compose: profile `radius`.
  - The agent (`app/api/icc_radius_agent.py`) pulls a policy bundle from ICC's internal port (`/sd/radius/bundle`, ETag), keeps the last good copy, writes `clients.conf` (NAS secrets from a Secret, never from Git) and the CA chain, gets its own `serverAuth` certificate from ICC, decides every login locally and reports logins and health back. Revocations and rule changes apply without restarting FreeRADIUS.
  - **Policy** menu: RADIUS rules (ordered, conditions on device type, site, NAS, SSID; accept with VLAN, Filter-Id, session timeout, or reject), defaults (no match, expired CRL), "which rule matches?" tester, RADIUS server health, NAS clients and the login log. The device's **RADIUS** tab gets its settings (logins allowed, pinned rule, VLAN override), the rule that applies today and its last logins.
  - Wanted state in the config repository: `radius.yaml`, `radius-devices.yaml` (one commit + changelog line per save). `endpoints.yaml` (endpoints outside the inventory) is read for RADIUS and certificates.
  - The CA template issues `serverAuth` certificates when ICC asks for a RADIUS server certificate (re-run `scripts/icc_pki_init.sh` or update the template in `ca.json`).
  - Test: `tests/radius_test.py` (CI): policy unit tests, the API and bundle, the agent, and real EAP-TLS logins through FreeRADIUS with `eapol_test`.
- **Self-service onboarding of endpoints (milestone 3):** BYOD phones, tablets and laptops without an MDM ([docs/radius-pki.md](docs/radius-pki.md#onboarding-endpoints-byod-no-mdm)).
  - **Inventory › Endpoints**: add an endpoint (name, owner, system) and get a one-time link with a QR code; new link, cancel link, remove (revokes its certificates); onboarding settings (SSID, hidden, wired 802.1X, link and certificate validity, a note for owners). Endpoints open on the item page with their certificates and RADIUS settings.
  - Public page `/onboard/` (no sign-in, the link is the credential): iPhone/iPad/Mac get a configuration profile (CA, SCEP or PKCS#12, Wi-Fi, wired on Mac), Windows a PowerShell script (TPM key, machine certificate, WLAN/LAN profiles for machine authentication), Android and Linux a PKCS#12 with a one-time password and the exact Wi-Fi values.
  - Machine certificates (CN = endpoint id, `urn:icc:device:<id>`); re-enrolling revokes the older certificate (`superseded`). `endpoints.yaml` is now written by ICC; link tokens and SCEP challenges stay hashed on `/data/onboard.json`.
  - SCEP: `scripts/icc_pki_init.sh --webhook-url` (or `--add-scep` for an existing `ca.json`) adds the `icc-scep` provisioner whose webhooks call ICC's internal HTTPS listener (port 8444) to check the challenge and record the certificate; the certificate's name comes from ICC, not the device. Helm `onboarding.scep`, nginx `/scep/icc-scep`.
  - Test: `tests/onboard_test.py` (CI), including a real step-ca + SCEP enrollment with `scepclient`.

- **MAB, iPSK and a RADIUS policy of policy sets, rules and profiles** ([docs/radius-pki.md](docs/radius-pki.md#the-policy-model)).
  - **Policy › RADIUS policy**: Policy Sets (conditions, allowed protocols EAP-TLS / MAB, unknown-MAC handling, hits) with an Authentication and an Authorization Policy each; Authorization Profiles (ACCESS_ACCEPT/REJECT, VLAN, ACL, reauthentication timer, identity PSK, the RADIUS attributes they send); RADIUS servers. Conditions on endpoint identity groups, network device groups (parents included), method, SSID, NAS, site, device type. The tester does EAP-TLS and MAB.
  - **MAB**: FreeRADIUS accepts a MAC as user name and password (PAP or CHAP) and the agent checks it against the `Calling-Station-Id` and the endpoints.
  - **iPSK**: a profile's PSK goes back as `Cisco-AVPair psk-mode=ascii / psk=…`, `Aruba-MPSK-Passphrase` and `Tunnel-Password`. PSKs stay on `/data/radius-psk.json` (0600), never in Git.
  - **Policy › Endpoints**: add an endpoint by MAC address only (no onboarding), edit endpoints (name, owner, MAC, identity group, system), "Identity Groups" tree, MAC column; new system "Printer / camera / IoT".
  - `radius.yaml` with the older flat `policies:` list keeps working (read as a Default policy set, EAP-TLS only); device pins become profile pins.
  - Fixed: Discard on the Endpoints group bar did nothing; the save bar of the group trees appears as soon as something changes; the CRL "Next update" row.
  - Tests: `tests/radius_test.py` covers policy sets, MAB (PAP, CHAP) and iPSK through FreeRADIUS with `radclient`; `tests/policy_groups_test.py` now runs in CI.

### Changed
- **One Save button per page, bottom right.** Every page that edits configuration (Endpoints, Network devices, RADIUS policy, Certificate authority, a device's RADIUS tab, an endpoint's details, the Docs editor, a Hermes folder's instructions) keeps its changes pending and has a single **Save** in a fixed bar in the bottom-right corner, with Discard next to it and Ctrl+S as a shortcut. One Save is one commit: `POST /papi/endpoints/save` (groups, assignments, endpoint edits and onboarding settings together) and `POST /papi/radius/save` with `sections` (policy sets, profiles and defaults together) are new; the per-section calls keep working.
- **Unsaved changes are never lost silently:** leaving a page with pending changes (a menu link, a tab, the browser's back button) asks to save, leave without saving or stay; closing or reloading the browser tab asks too. The sub-views of RADIUS policy (Policy Sets, one set, Authorization Profiles, RADIUS servers) count as one page and keep the changes while you move between them.
- **Small screens:** tab bars scroll instead of overflowing, wide tables scroll inside their card, the Policy group trees and two-column cards stack, forms take the full width on phones, and the sidebar no longer sticks to the top on phones. The Access page's add button says what it does (Add / Remove access) instead of Save.
- Fixed: Network devices crashed when you came back to it from another page.

## [0.5.2-beta] — 2026-12-12

### Changed
- **Beta.** ICC moves from alpha to beta. The code is the same as 0.5.2-alpha; the label says it is ready for wider use. Configuration and APIs can still change before 1.0, with upgrade notes in `docs/upgrading.md`.
- Images from beta tags also get the `beta` channel tag (`alpha` stays on alpha releases).
- Documentation restructured: `docs/index.md` hub, expanded architecture, new operations and upgrading guides. Product website: https://infracc.bokors.net.

## [0.5.2-alpha] — 2026-12-07

### Fixed
- **Hermes approvals:** auto-approval (`ICC_HERMES_AUTO_APPROVE=true`) failed on current Hermes (HTTP 400), so commands that need approval timed out after a minute and the prompt was never shown. ICC now answers with the run's exact identity (`request_id` + `execution_generation` from `pending_controls`), from the live stream and the 3 s status poll, once per prompt.
- If Hermes refuses an auto-approval, the approval card (once / deny / session / always) now appears in the chat instead of nothing. The card also shows the agent's reason next to the command.

## [0.5.1-alpha] — 2026-12-05

### Fixed
- Access page: the ICC sign-in table no longer overflows its card with long group DNs (source shown under the name).

## [0.5.0-alpha] — 2026-12-05

### Added
- **Access page** (menu bottom): who can use the AI agent and what the agent can use, with add/remove. Wanted state in `access.yaml` (Git; every change a commit + changelog line, History card).
  - Discord: allowed Discord user IDs, applied on the agent host (`DISCORD_ALLOWED_USERS`, gateway restart). The last user cannot be removed.
  - ICC sign-in: deployment rules shown read-only; extra directory/SSO groups and users, and "remove a user's access" (sign-in refused, open sessions end at once). Applied by ICC.
  - Agent host report: Kubernetes contexts, SSH keys and hosts, credential variable names (never values), GitHub CLI accounts, toolsets with the channels they are enabled in; toolsets can be switched off/on (`agent.disabled_toolsets`). Documented access (`agent.systems`) for accounts the host cannot discover.
- `scripts/hermes_access_sync.py`: runs on the agent host (systemd timer), applies `access.yaml`, reports to `access-status.yaml`. Docs: `docs/access.md`. Test: `tests/access_sync_test.py` (CI).

## [0.4.13-alpha] — 2026-12-05

### Added
- **Change numbers.** Every changelog entry gets a number (`CHG-0001` = oldest, counted in time order so numbers stay stable as changes are added). Shown on the Changelog, the Overview's recent changes and item pages; click one to open just that change (`#/changelog?n=42`); the filter accepts `CHG-42`, `#42` or `42`.

### Fixed
- Switching the scope (site) on the Hermes page changed the site but the page and the selector only updated after a reload.
- Item pages › Changes found only entries that named the item exactly. Now also: the short host name (`pxmx02`), IP, Kubernetes/Windows node name, Proxmox guest (`VM 131`, `LXC 2002`), host names in a service's description, ranges such as `k3sn01–03`, and cluster-wide K3s changes of the item's site for every K3s node there.

## [0.4.12-alpha] — 2026-12-01

### Fixed
- Kubernetes view: long PVC names are shortened (full name on hover) so the State and Used columns stay visible; an ArgoCD app is listed once even while a sync briefly leaves two status series.

## [0.4.11-alpha] — 2026-12-01

### Fixed
- Kubernetes view: each Longhorn volume was listed four times (one "healthy" and three "unknown"). Longhorn 1.10+ exports `longhorn_volume_robustness` as one series per state; ICC now reads the active state and shows one row per volume (older numeric format still supported). Volume alarms and the "volumes healthy" counter use the same logic.

### Added
- Kubernetes view: each node card shows its Kubernetes (kubelet) version and container runtime (`kube_node_info`); a node on a different version than the rest of the cluster (mid-upgrade) is highlighted. Hover for OS and kernel.

### Docs
- Longhorn: scrape every `longhorn-manager` pod (Kubernetes pod discovery), not the `longhorn-backend` service. Each manager only reports the volumes attached on its node, so the service (one random manager per scrape) misses most volumes.

## [0.4.10-alpha] — 2026-12-01

### Fixed
- Planner: the task **Edit** button closed the drawer instead of opening the edit form. The "click outside closes the drawer" handler saw the button only after the drawer had been re-rendered (button detached), treated it as an outside click and closed the drawer. Detached click targets are now ignored.

## [0.4.9-alpha] — 2026-12-01

### Added
- Docs: completed pages get a green check in the page tree, so finished plans stand out from open ones. A page counts as completed when its front matter has `status: done` (also `completed`, `implemented`, `executed`) or its first `Status:` line starts with one of those words (`Status: **done 2026-12-01**`).

## [0.4.8-alpha] — 2026-12-01

### Changed
- Collapsed menu: the scope (site) selector is hidden; it is only available with the menu expanded. The collapse button is hidden on narrow screens (top-bar layout).

## [0.4.7-alpha] — 2026-12-01

### Added
- The left menu can be collapsed to icons only ("Collapse menu" under the menu items); the choice is remembered per browser. Collapsed, the menu items show their name as a tooltip, the incident badge keeps its priority chip and the Hermes count sits on the icon.

### Changed
- Dark theme: the selected menu item is a subtle blue tint with a blue icon instead of a solid pale-blue block.
- Hermes sidebar: folder, Alarms and Planner-runs icons use the New chat blue.

## [0.4.6-alpha] — 2026-12-01

### Fixed
- Page loads no longer stall for ~1–2 s: the API listened with Python's default backlog of 5 connections, while a page load fires about 40 requests at once (every metrics query goes through an nginx auth subrequest). Overflowing connections waited for a 1 s TCP retry. The backlog is now 128.
- The Planner file is parsed once per version (was ~200 ms on every request).

## [0.4.5-alpha] — 2026-12-01

### Changed
- **Faster pages: the config repository is synced in the background.** Requests read the local clone and never wait for Git; a background thread pulls every `ICC_GIT_SYNC_S` seconds (default 15). Before, the first request after 20 s idle ran `git fetch` while holding the repo lock, so every page request queued behind it (seconds, or until the timeout when GitHub/DNS was unreachable). Writes still pull first and push as before. When the remote is unreachable, pages keep working from the local copy; `/papi/health` shows the sync state (`repo.synced`, `age_s`, `error`).
- Bigger, more visible logo (solid blue tile) and a bolder browser-tab icon (`favicon.svg`, plus PNG and Apple touch icons); larger menu icons and text; sidebar 248 px.

### Added
- `tests/repo_sync_test.py` (in CI): background pull of a remote commit, local-only reads, write + push, remote down and recovery.

## [0.4.4-alpha] — 2026-12-01

### Changed
- UI font is now Lato (the Rancher UI font), wider and easier to read; labels use it too. Text is no longer thinned by forced antialiasing, and menu items are full white in the dark theme. Barlow is no longer bundled.
- Drawers have a labelled **Close** button (top right) instead of a small ×.
- **Stop** is a big red button: in a Hermes run log it sits in its own bar under the header ("Stop the run"), far from Close, and asks for confirmation; the Stop button in the chat composer is red too.

### Fixed
- The run log showed `${icon("stop")}Stop` as text instead of a Stop button.

## [0.4.3-alpha] — 2026-12-01

### Changed
- Dark theme restyled in a Rancher-like graphite palette: one flat neutral ground (#212429) with hairline borders, darker table heads, a pale-blue active menu item with dark text, periwinkle links (#90b7fd), a stronger blue primary button and blue usage bars. The light theme is unchanged.

## [0.4.2-alpha] — 2026-12-01

### Added
- The running version is shown in the sidebar under the signed-in user (links to the release notes).

## [0.4.1-alpha] — 2026-12-01

### Fixed
- **AI runs no longer show as failed after ICC restarts mid-run** (e.g. its pod moved during a node drain). Hermes drops a run's live event buffer when nobody follows it for 5 minutes, while the run itself goes on; ICC used to give up after 30 stream errors and marked the run failed. ICC now keeps following the run's status (`GET /v1/runs/{id}`) until it ends and takes the final answer from there; the step timeline notes that live steps were lost. A run is only given up when the agent no longer knows it (`interrupted`) or stays unreachable for `ICC_HERMES_LOST_S` seconds (default 1800, then `failed`).

### Added
- `tests/run_follow_test.py` (in CI): stream gone while the run continues, unknown run, normal stream, unreachable agent.

## [0.4.0-alpha] — 2026-12-01

### Changed
- Menu: Overview · Design · Inventory · Planner · Changelog · Docs · Hermes. Monitor is merged into Inventory and Overview.
- **Overview** has two tabs: Overview and **Alarms**. The incident badge in the header opens Alarms (no drawer any more).
- **Inventory** shows what exists and how it is doing: Devices · Services · Kubernetes · Topology · Networks · Dashboards. Device rows and service cards show their incident priority.
- **One page per device and service** (`#/item?id=…`, replaces the side drawer): **Details** (inventory data, relations, live CPU/RAM/disk), **Metrics** (CPU, memory, disk, reachability and response time over 1 h / 6 h / 24 h / 7 d, link to Grafana), **Alarms** (open alarms with Check & fix, and the AI's earlier fix runs with their result), **Changes** (changelog entries naming the item) and **Docs** (the linked documentation section, inline).
- Service cards open the service page; the external link icon opens the service itself.
- Old links (`#/assets`, `#/monitor`, `#/inventory`) redirect to the new places.

## [0.3.5-alpha] — 2026-12-01

### Changed
- New **Inventory** menu item with everything inventory related: Devices (hosts, VMs, devices), Services, Topology and Networks (IPAM). Design now holds the site structure and the configuration files (Sites, Config).

## [0.3.4-alpha] — 2026-12-01

### Added
- **Profile pictures.** Click your picture (or "Add a picture") in Settings to upload one. The browser crops the centre square and scales it to 256 px, and ICC stores it in Git next to your settings (`settings/users/<login>.jpg`). "Remove" deletes it. Pictures show in the sidebar, in Settings and next to people in Changelog › Admin activity. API: `GET /papi/avatar/<login>`, `GET /papi/avatars`, `POST /papi/avatar {image: dataURL}` (empty = remove).

### Fixed
- False alarm storm: when the Proxmox metrics were missing for a moment (a failed VictoriaMetrics query or an exporter scrape gap), every Proxmox node became a "not seen in Proxmox" alarm, e.g. 13 incidents instead of 1. Missing Proxmox data is now a single "Proxmox metrics" notice. A failed metrics query keeps its last good result for 5 minutes, so short blips no longer change the alarm count.
- Alarms without a site no longer show an empty site pill.

## [0.3.3-alpha] — 2026-12-01

### Fixed
- An ICC restart (upgrade, pod move) no longer leaves running Hermes chats stuck on "running". ICC keeps following runs the agent is still working on, continuing the event stream where it stopped (the position is saved in the chat), so steps and the final answer still land in the chat. Runs that had not started yet are marked interrupted, and their chat shows it.

## [0.3.2-alpha] — 2026-12-01

### Changed
- Hermes chats are live without reloading. A running answer shows a **run card**: what the agent is doing right now (for example "Running a command" with the command), a live elapsed timer, the step count, the agent's own **plan** as a checklist with progress (when it uses its todo tool), and a step timeline with a status mark, an icon and the duration per step. Failed steps are marked, and every step opens to show its result. Finished answers keep this as a collapsible "Worked for 4 min · 23 steps" summary.
- Sending is instant: your message and the run card appear at once. Sending while the agent is still working shows a note instead of an error dialog.
- The sidebar and the status strip show a spinner, the elapsed time and the current step for every running chat. They refresh every few seconds while something runs.
- A toast appears when a run finishes while you are on another page or chat, with an **Open** button. The browser tab title shows how many AI threads are working.
- "New activity" button when new output arrives while you are scrolled up. Finishing no longer jumps the scroll position.
- Result badges and status dots use the design's shapes and tokens instead of emoji and fixed colours.

### Fixed
- Coming back to a running chat (from another chat or page) did not restart live updates, so the page looked stuck until a reload.
- The API saves progress on every tool start/finish (not only every 2 s), keeps each step's result preview, matches step results by tool-call id, and stores the agent's plan and current reasoning.

## [0.3.1-alpha] — 2026-12-01

### Changed
- Hermes chats show the work as it happens: the tool steps (command and preview) and the answer text update live, and the final answer always lands in the chat. Progress is stored in the chat itself and the page polls it, so a dropped stream, another open drawer or an ICC restart no longer loses the result. Finished answers keep a collapsible step list with the duration.
- **Alarms** folder in Hermes (and **Planner runs** for Planner tasks): every "Check & fix" run is a chat with the alarm card, the live work and the report *What went wrong · Diagnosis · Fix · Result*. The result (✅ Resolved, ⚠️ Partly resolved, 🙋 Needs you, ❌ Not resolved) is shown as a badge, in the folder overview and on the alarm ("Last run"). Follow-up questions in the same chat continue the agent's session. Earlier runs are imported into the folders.
- "Check & fix" and "Execute with Hermes" open the run's chat instead of a log drawer.

### Fixed
- Networks: usage bars and numbers stay on one line.

## [0.3.0-alpha] — 2026-11-28

### Fixed
- A chat finishing in the background no longer marks the chat you opened last as read.

### Added
- **Design › Networks (IPAM)**: VLAN map per site, DHCP scopes with usage bars, lease lists (IP, name, hostname, MAC, uplink device/port, dynamic/reserved/static), conflicts (static addresses inside a DHCP pool, duplicate IPs). The plan is `networks.yaml` in Git; UniFi controllers (UniFi OS with an API key, or the self-hosted Network app with a local user) fill in live usage.
- **Hermes status strip** at the top of the Hermes page: every open AI thread (your chats plus running Planner/alarm runs) with a status dot: red = input required (the agent asks you something, waits for an approval/answer, or the run failed), orange = working, green = ready (answer not read yet). Questions asked through the agent's clarify tool and approval prompts (when auto-approve is off) are answered right in the chat.
- The Hermes menu item shows only the number of active AI threads (red when one waits for input); the Hermes box in the sidebar footer is gone.
- Drift between the Git plan and UniFi, with **Push to UniFi** (Git → controller, opt-in per controller with `write: true`, logged in the changelog, never deletes) and **Adopt** (controller → Git).

## [0.2.1-alpha] — 2026-11-28

### Fixed
- Git sync stopped (empty pages, HTTP 500 on inventory/planner) when a volume remount re-applied group permissions to the SSH key (`bad permissions`). The key is now reset to 0600 before every Git operation.
- All pods (ICC, Grafana, VictoriaMetrics) use `fsGroupChangePolicy: OnRootMismatch`, so Kubernetes no longer walks and chmods every file on each mount. Faster starts, and a single unreadable file can no longer block a mount.

## [0.2.0-alpha] — 2026-11-25

### Changed
- Alarms are classified as incidents with network-operations priorities instead of warning levels 0–3: **P1** critical (outage, act now), **P2** high (act today), **P3** low (plan a fix), or no priority (informational, no badge). Defaults: down = P2, degraded = P3, a whole Proxmox/Kubernetes cluster down = P1, one cluster node down = P2 (redundancy lost), TLS < 7 days = P2. Override per inventory item with `priority: P1 | P2 | P3 | none`. The header shows "All OK" when nothing needs action.
- Branding: the **InfraCommandCenter** wordmark with the company name (`icc.yaml` instance name) under it, in the sidebar, on the sign-in page and in the browser title.
- Scope switcher and overview tiles list buildings only when a site has more than one, and floors only when a building has more than one.

### Added
- Integrated docs: Markdown pages in the config repo (`docs/`), page tree (`nav.yml`), full-text search, Mermaid diagrams, admonitions/tabs/task lists, icon shortcodes, per-instance `docs.css`; edit and create pages in the browser (each save is a commit, stale edits are refused).
- Helm: bundled Grafana (`monitoring.grafana`) under `/grafana` on the ICC host, datasource = metrics backend, dashboards from ConfigMaps and grafana.com, LDAP/AD config; VictoriaMetrics Kubernetes discovery (`kubernetes.enabled`: RBAC + kubelet/cAdvisor jobs), global `relabelConfig`, `externalLabels`, `scrapeInterval`, `extraArgs`.

### Fixed
- Kubernetes service links (`ICC_PORT=tcp://…` from a Service named `icc`) no longer break the nginx render.

## [0.1.0-alpha] — 2026-11-25

First public alpha, extracted from a production home-lab portal.

### Added
- Web UI: Overview with warning levels per site/building, Design (sites, inventory, topology, services, config history), Monitor (dashboards/probes, Kubernetes & GitOps, alarms), Planner (board, list, timeline), Changelog + admin activity, docs search, AI chat workspace.
- API (single Python file, no database): sessions; local users with PBKDF2 hashes; LDAP/AD (nested group check); OIDC (code + PKCE); Git-backed config with commit/push and race retry; inventory and probe targets (`http_sd`) generated from the repository; planner, settings and chat-folder edits as commits; admin activity attribution.
- Hermes Agent integration: chat sessions, Planner task execution, alarm Check & fix, live event streaming, auto-approval (configurable), optional webhook notices.
- Container image `ghcr.io/boka89/infracommandcenter` (amd64 + arm64, non-root).
- Helm chart with bundled VictoriaMetrics + blackbox exporter, optional Hermes Agent (experimental) and Vaultwarden.
- docker-compose stack, example configuration (ACME Ltd, 2 sites), documentation, CI with an API smoke test, a mock OIDC provider and a container run test.
