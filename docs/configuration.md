# Configuration

ICC has two kinds of configuration:

1. **Environment variables (`ICC_*`)** set how this instance runs: where the config repository is, sign-in, the AI agent and metrics. In Kubernetes these come from Helm values and Secrets; with Docker, from `.env`.
2. **The configuration repository** holds what ICC shows: the inventory, sites, networks, planner, changelog, docs, access and instance settings.

Helm values map to these variables in `charts/infra-command-center/templates/deployment.yaml`; anything without a dedicated value can be set with `extraEnv`. For the Compose stack, `.env` also takes `ICC_TAG` (image tag) and `ICC_HTTP_PORT` (published web port, default 8080).

## Environment variables

### Core

| Variable | Default | Meaning |
|---|---|---|
| `ICC_PUBLIC_URL` | – | External URL, e.g. `https://icc.example.com` (OIDC redirect, links in notifications) |
| `ICC_DATA_DIR` | `/data` | Data volume: repository clone, chat transcripts, job history, audit log ([what lives there](architecture.md#where-state-lives)) |
| `ICC_SESSION_SECRET` | generated, stored in `/data` | HMAC key for session cookies |
| `ICC_SESSION_TTL` | `43200` | Session lifetime in seconds |
| `ICC_CA_FILE` (chart: `trustedCA`) | – | PEM file with your private CA, trusted on top of the public CAs for every TLS connection ICC makes: SSO, directory, AI agent, chat webhook, mail |
| `ICC_TRUSTED_PROXIES` | – (chart with ingress: private networks) | Addresses or networks of the reverse proxies in front of ICC. Only they may set the client address (`X-Forwarded-For`) used by the sign-in lockout and log |
| `ICC_COOKIE_SECURE` | `true` | Set `false` only for plain-HTTP testing |
| `ICC_PORT` / `ICC_SD_PORT` / `ICC_API_PORT` | `8080` / `8081` / `8090` | Web, internal probe-target and API ports. Non-numeric values (Kubernetes service links such as `tcp://...`) are ignored |
| `ICC_API_BIND` | `127.0.0.1` | Address the API listens on. Only nginx in the same container needs to reach it |
| `ICC_RESOLVER` | first `nameserver` of `/etc/resolv.conf` | DNS server nginx uses for upstreams (metrics, legacy docs). Search domains are not applied: use FQDNs |
| `ICC_FRAME_SRC` | – | Extra origins (space-separated) allowed in the CSP `frame-src`, in addition to `'self'` and the `ICC_GRAFANA_URL` origin |
| `ICC_SEED_DIR` | `/app/example/config` | Directory copied into a new local repository when `ICC_CONFIG_REPO` is empty |
| `ICC_VERSION` | set by the image | Version string shown in the UI and `/papi/health` |

### Configuration repository

| Variable | Default | Meaning |
|---|---|---|
| `ICC_CONFIG_REPO` | – (local repo) | `git@host:org/repo.git` or `https://host/org/repo.git`. Empty: a local repository seeded from `example/config` |
| `ICC_CONFIG_BRANCH` | `main` | Branch to read from and push to |
| `ICC_GIT_TIMEOUT` | `10` | Seconds the Git server has to answer before a sync or a save reports that it is not reachable. |
| `ICC_GIT_SYNC_S` | `15` | How often (seconds) ICC pulls the config repository in the background. Pages always read the local copy. |
| `ICC_CONFIG_PATH` | – | Sub-directory holding the ICC files, for when they live inside a bigger GitOps repository |
| `ICC_GIT_SSH_KEY` | – | Private deploy key (write access). `\n` sequences are accepted |
| `ICC_GIT_KNOWN_HOSTS` | – | known_hosts lines. Without them the host key is trusted on first use |
| `ICC_GIT_TOKEN` / `ICC_GIT_USER` | – / `x-access-token` | HTTPS token instead of SSH |
| `ICC_GIT_WEB` | derived | Web URL for commit/file links (derived automatically for GitHub, GitLab and Gitea URLs) |
| `ICC_GIT_EMAIL` | `icc@localhost` | Author e-mail of UI commits (`<Name> via ICC`) |
| `ICC_AGENT_GIT_EMAIL` | – | E-mail the AI commits with, used to attribute its own commits |
| `ICC_INVENTORY_FILE`, `ICC_STRUCTURE_FILE`, `ICC_PLANNER_FILE`, `ICC_CHANGELOG_FILE`, `ICC_INSTANCE_FILE`, `ICC_NETWORKS_FILE`, `ICC_ACCESS_FILE`, `ICC_ACCESS_STATUS_FILE` | – | Repo-relative path of one file, when your repository keeps it somewhere else (e.g. an existing `docs/operations/todo.md`) |
| `ICC_SETTINGS_DIR`, `ICC_ICONS_DIR` | `<path>/settings`, `<path>/icons` | Repo-relative directories for per-user settings and extra icons |

### Sign-in

See [auth.md](auth.md): `ICC_AUTH_PROVIDERS` (default `local`), `ICC_ADMIN_USER`, `ICC_ADMIN_NAME`, `ICC_ADMIN_PASSWORD`, `ICC_ADMIN_PASSWORD_HASH`, `ICC_USERS_FILE`, `ICC_LDAP_*`, `ICC_OIDC_*`.

### AI, metrics, docs

| Variable | Meaning |
|---|---|
| `ICC_HERMES_URL`, `ICC_HERMES_API_KEY` | Hermes Agent API server and its `API_SERVER_KEY` |
| `ICC_HERMES_AUTO_APPROVE` | `true` (default): approval prompts of ICC-started runs are answered automatically |
| `ICC_HERMES_LOST_S` | `1800` (default): how long the agent may be unreachable before ICC gives a running run up as failed |
| `ICC_NOTIFY_URL`, `ICC_NOTIFY_SECRET` | Optional Hermes webhook route (HMAC) for "task started / finished" notices and alarms to chat platforms |
| `ICC_METRICS_URL` | Prometheus-compatible query API (VictoriaMetrics, Prometheus, Mimir, Thanos) |
| `ICC_METRICS_AUTH_HEADER` | Optional `Authorization` header value for the metrics backend |
| `ICC_GRAFANA_URL` | Grafana URL (bundled: `<public url>/grafana`); its origin is allowed in the CSP `frame-src`, so public dashboards can be embedded |
| `ICC_DOCS_DIR` | Repo-relative folder of the integrated docs (default `<config path>/docs`) |
| `ICC_BLUEPRINTS_DIR` | Repo-relative folder of the blueprints (default `<config path>/blueprints`; chart: `blueprints.dir`) |
| `ICC_DOCS_URL` | Legacy: external MkDocs site whose `search/search_index.json` is searched when the repo has no docs folder |

### Alarms and backup

See [monitoring.md](monitoring.md#alarms-without-a-browser) and [operations.md](operations.md#backup-and-restore).

| Variable | Default | Meaning |
|---|---|---|
| `ICC_ALERTS` | `true` | Check the alarms on the server and report them |
| `ICC_ALERT_MIN_PRIORITY` | `P2` | Report this priority and above (`P1`, `P2`, `P3`) |
| `ICC_ALERT_INTERVAL_S` | `60` | Seconds between checks |
| `ICC_ALERT_WEBHOOK_URL` | – | Incoming webhook of Discord, Slack, Mattermost or Teams (a secret) |
| `ICC_ALERT_EMAIL_TO` | – | Comma-separated recipients |
| `ICC_SMTP_HOST`, `ICC_SMTP_PORT`, `ICC_SMTP_TLS` | –, `587`, `starttls` | Mail server; TLS `starttls`, `ssl` or `none` |
| `ICC_SMTP_FROM`, `ICC_SMTP_USER`, `ICC_SMTP_PASSWORD` | – | Sender and sign-in |
| `ICC_BACKUP_PASSPHRASE` | – | For `icc_api.py backup` / `restore` without a prompt |

### PKI (certificate authority for RADIUS EAP-TLS)

See [radius-pki.md](radius-pki.md). Without `ICC_PKI_URL` the Policy menu and the RADIUS tab are hidden.

| Variable | Meaning |
|---|---|
| `ICC_PKI_URL` | step-ca URL, e.g. `https://icc-ca.icc.svc.cluster.local:9000`. Must use one of the CA's `dnsNames` |
| `ICC_PKI_ROOT_FILE` | Root CA certificate (PEM): trust for step-ca's TLS, and served at `/pki/root.crt` |
| `ICC_PKI_PROVISIONER` | JWK provisioner name in `ca.json` (default `icc`) |
| `ICC_PKI_PROVISIONER_KID`, `ICC_PKI_PROVISIONER_KID_FILE` | Its key id (thumbprint), as a value or a file |
| `ICC_PKI_PROVISIONER_KEY_FILE` | Its private key (EC P-256, PEM). ICC signs 5-minute one-time tokens with it to issue and revoke |
| `ICC_PKI_CERT_DAYS` | `365` (default): validity of device certificates; the form allows 1–730 days |
| `ICC_PKI_ADMINS` | Comma-separated sign-in names allowed to issue and revoke. Empty (default): every administrator |
| `ICC_PKI_CRL_REFRESH_S` | `1800` (default): how often ICC fetches the CRL and CA certificates from step-ca (also right after every revocation) |

### Onboarding (endpoints, BYOD)

Works with the PKI alone; SCEP is optional ([radius-pki.md](radius-pki.md#onboarding-endpoints-byod-no-mdm)). Settings such as the SSID are on the Endpoints page (`radius.yaml` › `onboarding`).

| Variable | Meaning |
|---|---|
| `ICC_PKI_SCEP_PROVISIONER` | SCEP provisioner in `ca.json` (e.g. `icc-scep`). With `ICC_ONBOARD_WEBHOOK_HOST`, Apple profiles use SCEP and nginx publishes `/scep/<name>` |
| `ICC_ONBOARD_WEBHOOK_HOST` | Name step-ca reaches ICC's webhook listener on (Helm: `<release>-sd.<namespace>.svc.cluster.local`, Compose: `icc`); goes into its certificate |
| `ICC_ONBOARD_WEBHOOK_PORT`, `ICC_ONBOARD_WEBHOOK_BIND` | `8444`, `0.0.0.0` (defaults). Keep the port cluster-internal |

### RADIUS

ICC side (the Helm chart sets these when `radius.enabled`):

| Variable | Meaning |
|---|---|
| `ICC_RADIUS_AGENT_TOKEN`, `ICC_RADIUS_AGENT_TOKEN_FILE` | Shared token of ICC and the RADIUS agents (bundle, login events, server certificates). Without it the internal `/sd/radius/*` endpoints answer 503 |
| `ICC_RADIUS_SERVER_NAME` | Name in the RADIUS servers' certificate (clients pin it), e.g. `radius.example.com` |
| `ICC_RADIUS_SERVER_CERT_DAYS` | `90` (default): validity of the RADIUS server certificates; agents renew at 2/3 |
| `ICC_RADIUS_FILE`, `ICC_RADIUS_DEVICES_FILE`, `ICC_ENDPOINTS_FILE`, `ICC_NETGROUPS_FILE`, `ICC_CERT_TEMPLATES_FILE` | Repo-relative paths if `radius.yaml`, `radius-devices.yaml`, `endpoints.yaml`, `netgroups.yaml`, `cert-templates.yaml` live elsewhere |

Agent side (`python3 /app/api/icc_radius_agent.py`, the sidecar of each FreeRADIUS pod):

| Variable | Meaning |
|---|---|
| `ICC_RADIUS_ICC_URL` | ICC's internal endpoint, e.g. `http://icc-sd:8081/sd/radius` |
| `ICC_RADIUS_AGENT_TOKEN`, `ICC_RADIUS_AGENT_TOKEN_FILE` | The shared token |
| `ICC_RADIUS_AGENT_NAME` | Name shown on Policy › RADIUS rules (default: hostname, the pod name) |
| `ICC_RADIUS_STATE_DIR` | Last good bundle and the server key (default `/state`) |
| `ICC_RADIUS_RUN_DIR` | Files for FreeRADIUS: `clients.conf`, `ca.pem`, `server.pem`, `server.key` (default `/icc`) |
| `ICC_RADIUS_NAS_SECRETS_DIR` | One file per NAS secret name (default `/secrets/nas`) |
| `ICC_RADIUS_LISTEN` | Decisions for FreeRADIUS (default `127.0.0.1:8099`; keep it on localhost) |
| `ICC_RADIUS_METRICS_LISTEN` | `/metrics` and `/healthz` (default `0.0.0.0:9812`) |
| `ICC_RADIUS_POLL_S`, `ICC_RADIUS_REPORT_S` | Bundle poll and event report intervals (default `15`) |

## The configuration repository

```
icc.yaml          instance name, AI house rules, links, Kubernetes/capacity hints, extra config files
structure.yaml    regions › sites › buildings › floors
inventory.yaml    node types, categories, nodes, services, Grafana, quick links
networks.yaml     IP plan: VLANs, subnets, DHCP scopes and reservations, UniFi controllers (optional)
planner.md        tasks by area (## headings), Markdown task list with tags
changelog.md      one line per change, newest first
access.yaml       wanted access to the AI agent, edited on the Access page (optional)
access-status.yaml  written by hermes_access_sync.py on the agent host (optional)
icons/            extra service icons
settings/users/<login>.yaml    written by ICC (theme, time zone); <login>.jpg|png|webp profile picture
settings/hermes/<login>.yaml   written by ICC (chat folders + instructions)
docs/             integrated documentation: Markdown pages, optional nav.yml, assets/ (icons, images, docs.css)
blueprints/       standards and templates for new sites, servers and apps (optional)
```

**blueprints/**: text files shown on Design › Blueprints. Files directly in the folder are listed as Standards, a
sub-folder is a group of its own (`sites/`), and each folder in `templates/` is one template. The first comment of a YAML
file is its description. Administrators can edit `.yaml`, `.yml` and `.md` files there; saving checks the YAML syntax and
commits to Git as the signed-in user. Files with `{{ }}` or `[[name]]` placeholders are saved without that check. Other
text files (scripts) are shown but only changed in Git. New files are added in Git or by the AI. ICC does not apply
blueprints to anything: building from one is a job for you or the AI.

**docs/**: every `*.md` is a page (front matter `title:` optional), searchable and editable on the Docs page; saving
commits to Git as the signed-in user. `nav.yml` orders the page tree (MkDocs `nav:` syntax); without it the tree
follows the folders. Supported: tables, admonitions (`!!! note`), collapsible blocks (`??? note`), tabs (`=== "Tab"`),
task lists, footnotes, definition lists, attribute lists, Markdown inside HTML, ```` ```mermaid ```` diagrams and icon
shortcodes like `:material-server:` (SVG in `docs/assets/icons/material-server.svg`). `docs/assets/docs.css` is loaded
for page-specific styles. Relative `.md` links open inside ICC; links from the changelog and planner to pages in
`docs/` do too. Coming from MkDocs: copy `docs/`, convert `nav:` to `nav.yml` and copy the icon SVGs you use from
`material/templates/.icons/` — that is all.

Completed pages (plans, runbooks) get a green check in the page tree: set `status: done` in the front matter
(also `completed`, `implemented`, `executed`), or start the page's first `Status:` line with one of those words,
e.g. `Status: **done 2026-12-01**`.

The files in [`example/config/`](../example/config) document every field in comments. Short reference:

**inventory.yaml node**: `id`, `name`, `site`, `type`, `logo`, `ip`, `url`, `os`, `role`, `parent`, `notes`, `probe` (`icmp` | `tcp:<port>` | `http` | `none`), `pve` (`node/NAME`, `qemu/ID`, `lxc/ID`), `k8s` (node name), `win` (windows_exporter hostname), `expect: stopped`, `building`, `floor: <bld>/<floor>`, `docs`, `inferred: true`, `priority`.

**inventory.yaml service**: `id`, `name`, `site`, `category`, `desc`, `url`, `logo`, `runs_on`, `argocd` (application name), `probe` (default `http` when `url` is set), `tls: self-signed`, `priority`.

**Incident priority** (`priority: P1 | P2 | P3 | none` on a node or service): alarms are classified like network-operations incidents. P1 critical = outage, act now · P2 high = act today · P3 low = plan a fix · `none` = informational, no badge. Without a setting: down = P2, degraded = P3, every node of a Proxmox or Kubernetes cluster down = P1, one cluster node down = P2 (redundancy lost), TLS expiring within 7 days = P2. A `priority` applies when the item is down; degraded is one step lower. Mark the things your business cannot work without as `P1`.

**planner.md task**: ``- [ ] `P1` `next` `due:2026-12-31` `owner:Jane` **Title** — details``. All tags are optional. Status is one of `backlog` (default), `next`, `doing`, `waiting`, or ticked for done. Tasks without an owner belong to the AI operator.

**changelog.md line**: ``- **Who** — `2026-11-25 10:00:00Z` — summary — [Link](url)``

Icons for `logo:` are files in `app/web/icons/` or in the repository's `icons/` directory (served when the image has no icon of that name), taken from [homarr-labs/dashboard-icons](https://github.com/homarr-labs/dashboard-icons). Built-in type icons are `type-*.svg`.


## Networks (IPAM) {#networks}

`networks.yaml` (override the path with `ICC_NETWORKS_FILE`) is the IP plan: VLANs, subnets, DHCP scopes and DHCP reservations, plus the UniFi controllers that run them. It is shown on **Inventory › Networks**:

- **VLAN map** per site: VLAN, subnet, gateway, DHCP scope, scope usage (online dynamic leases / pool size) and address usage (leases + reservations + inventory addresses + gateway / usable hosts).
- **Lease list** per network (click a row): IP, name, hostname, MAC, uplink device and port, and type: *dynamic* (from the pool), *reserved* (fixed IP) or *static* (outside the pool, or documented in the inventory). Inventory nodes are matched by IP and linked.
- **Conflicts**: an inventory address inside the DHCP pool without a reservation, or one IP seen on several MACs.
- **Drift**: every difference between the Git plan and the controller (name, VLAN, gateway/subnet, DHCP on/off, range, domain, reservations; networks or reservations that exist on only one side).
  - **Push to UniFi** applies the ticked items to the controller (only controllers with `write: true`). Each push is written to the changelog. ICC never deletes anything on a controller, and it refuses to change the subnet or VLAN of the network the controller itself is reached through.
  - **Adopt** copies the controller's values into `networks.yaml` (a Git commit). Use it once to import an existing network. Adopting rewrites the file, so comments are not kept.

Controller credentials are environment variables whose names start with `ICC_UNIFI_`: `apiKeyEnv` (UniFi OS API key, *Settings › Control Plane › Integrations*) or `userEnv` + `passEnv` (local controller user; for pushes it needs the *Site Admin* role). Live data is cached for 30 s; `ICC_UNIFI_TIMEOUT` sets the request timeout (default 10 s). The Helm chart passes them through `extraEnv`, for example:

```yaml
extraEnv:
  - name: ICC_UNIFI_HQ_API_KEY
    valueFrom: {secretKeyRef: {name: icc-unifi, key: api-key}}
```

See `example/config/networks.yaml` for every field.


## Access {#access}

`access.yaml` (override the path with `ICC_ACCESS_FILE`) is the wanted access to the AI agent. It is edited on the **Access** page.
`access-status.yaml` (`ICC_ACCESS_STATUS_FILE`) is written by `scripts/hermes_access_sync.py` on the agent host. See [Access page](access.md).
