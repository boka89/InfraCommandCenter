# Architecture

ICC is one container image (`ghcr.io/boka89/infracommandcenter`) with two processes: nginx (static web UI, session gate, read-only proxies) and a Python API (sessions, Git, inventory, AI runs). There is no database: configuration lives in a Git repository, runtime state on a small data volume, metrics in a Prometheus-compatible backend. Everything else is optional and either bring-your-own or bundled by the Helm chart / Compose file.

## Components

| Component | Where | Port | Role | Required |
|---|---|---|---|---|
| nginx (web) | ICC container | 8080 | Serves the SPA (`/app/web`, vanilla JS, no build step), gates every page with `auth_request`, proxies `/papi/` to the API and `/api/vm/` to the metrics backend | yes |
| nginx (internal) | ICC container | 8081 | Serves `/sd/probes.json` and `/sd/proxmox.json` (blackbox and Proxmox targets, Prometheus `http_sd` format), `/sd/radius/*` (RADIUS agents, bearer token) and `/healthz`. Not for external exposure | yes |
| ICC API (`app/api/icc_api.py`) | ICC container | 127.0.0.1:8090 | Python standard library HTTP server + PyYAML, ldap3, python-markdown. Sign-in, sessions, Git clone and commits, inventory/probe generation, Planner, changelog, settings, docs, IPAM, Access, Hermes runs | yes |
| Config repository | Your Git server (GitHub, GitLab, Gitea, ...) or a local repo on the data volume | SSH / HTTPS | The "database": all configuration and user settings | yes |
| VictoriaMetrics | Bundled (`<release>-vm` StatefulSet / compose `victoriametrics`) or BYO Prometheus-compatible API | 8428 | Stores metrics and scrapes the blackbox exporter and your exporters | optional (no metrics without it) |
| blackbox exporter | Bundled (`<release>-blackbox` / compose `blackbox`) | 9115 | HTTP, TCP and ICMP probes of inventory items | optional |
| Grafana | Bundled (`monitoring.grafana.enabled`, served at `/grafana` on the ICC host) or BYO (`ICC_GRAFANA_URL`) | 3000 | Dashboards; public dashboards are embedded on Inventory › Dashboards | optional |
| step-ca | Bundled (`pki.enabled`, `<release>-ca` StatefulSet, one pod) / compose profile `pki`, or BYO | 9000 | Certificate authority for RADIUS EAP-TLS: signs and revokes device certificates, generates the CRL ([radius-pki.md](radius-pki.md)) | optional |
| ICC onboarding webhook | ICC container (`onboarding.scep`) | 8444 HTTPS | step-ca's SCEP webhooks: checks one-time challenges, records issued endpoint certificates. Cluster-internal only | optional |
| FreeRADIUS + ICC agent | Bundled (`radius.enabled`, `<release>-radius` StatefulSet, two pods) / compose profile `radius` | 1812/1813 UDP, agent 9812 | EAP-TLS, MAB and iPSK logins. The agent pulls the policy bundle from the internal port, decides every login locally and keeps working on its last bundle while ICC is down ([radius-pki.md](radius-pki.md#radius)) | optional |
| Vaultwarden | Bundled (`vaultwarden.enabled` / compose profile `vaultwarden`) or your own vault | 8080 in the pod, Service port 80 | Password vault for people and the AI operator. ICC itself does not read it | optional |
| Hermes Agent | BYO (`ICC_HERMES_URL`) or bundled, experimental (`ai.deploy.enabled`, `<release>-hermes` StatefulSet) | 8642 | AI operator: chat, Planner task execution, alarm Check & fix | optional (no AI features without it) |
| Directory / IdP | Your LDAP/AD or OIDC provider | LDAPS / HTTPS | Sign-in | optional (local users work without) |

`<release>` is the Helm fullname: the release name if it contains `icc`, otherwise `<release>-icc`. With `helm install icc ...` the objects are `icc`, `icc-sd`, `icc-vm`, `icc-blackbox`, `icc-grafana`, `icc-hermes`, `icc-vaultwarden`.

## Diagram

```mermaid
flowchart LR
  user([Browser]) -->|HTTPS via ingress / reverse proxy| web

  subgraph icc["ICC container (uid 10001)"]
    web["nginx :8080<br/>SPA + auth_request"]
    sd["nginx :8081<br/>/sd/probes.json"]
    api["ICC API<br/>127.0.0.1:8090"]
    vol[("/data volume<br/>repo clone, chats,<br/>jobs, audit log")]
    web -->|"/_auth → /papi/auth"| api
    web -->|"/papi/*"| api
    sd -->|"/papi/sd/probes"| api
    api --- vol
  end

  api <-->|"git fetch / push (SSH or HTTPS)"| git[("Config Git repository")]
  api <-->|"/v1/runs + SSE events"| hermes["Hermes Agent API server :8642"]
  api -->|"LDAP(S) / OIDC"| idp["Directory / IdP"]
  web -->|"/api/vm/* (GET query API only)"| vm["VictoriaMetrics / Prometheus"]
  vm -->|"http_sd"| sd
  vm -->|scrape| bb["blackbox exporter :9115"]
  vm -->|scrape| exp["node / pve / windows exporters,<br/>kube-state-metrics, ..."]
  grafana["Grafana /grafana"] --> vm
  hermes -->|"commits with Requested-by trailer"| git
```

## Request flow

1. The browser requests a page or asset on :8080. nginx sends an `auth_request` subrequest to `/_auth`, which proxies to `GET /papi/auth` on the API. The API answers `204` for a valid session cookie (`icc_s`) and `401` otherwise; on `401` nginx serves `/login.html`.
2. Public without a session: `/healthz`, the login page and its assets (`login.html`, `login.js`, `app.css`, logos, favicons) and `/fonts/`.
3. `/papi/*` is proxied to the API with `auth_request off`: the API checks the session itself on every endpoint except `/papi/health`, `/papi/auth`, `/papi/auth/methods`, `/papi/login`, `/papi/logout` and the OIDC endpoints. Buffering is off and the read timeout is 1 h, so AI run event streams (SSE) pass through. Request bodies are limited to 2100 KiB by nginx (docs pages) and to 64 KiB by the API for every other endpoint (400 KB for profile pictures).
4. `/api/vm/api/v1/{query,query_range,series,labels,label/<name>/values}` is proxied to `ICC_METRICS_URL`, GET only, with the browser's cookie removed and `ICC_METRICS_AUTH_HEADER` as `Authorization`. Any other `/api/vm/` path returns 403; without a metrics backend it returns 503.
5. `/icons/<name>` is served from the image; missing icons fall back to the config repository's `icons/` directory through the API.
6. `/papi/sd/` is blocked (404) on :8080. Probe targets are only reachable through :8081.

nginx resolves upstream hostnames at request time (`proxy_pass` with variables) using the first `nameserver` of `/etc/resolv.conf` or `ICC_RESOLVER`. That resolver does not apply search domains, so in-cluster upstreams must be fully qualified (`<svc>.<ns>.svc.cluster.local`). The chart's defaults already are.

The container entrypoint (`docker/entrypoint.sh`) renders `/tmp/nginx/nginx.conf` from the environment (`docker/render_nginx.py`), validates it, starts the API and nginx under `tini`, and stops the container when either process exits, so the orchestrator restarts it.

## Data flow: Git is the database

- **Clone**: on start the API clones `ICC_CONFIG_REPO` (branch `ICC_CONFIG_BRANCH`) into `/data/repo`. With an empty `ICC_CONFIG_REPO` it creates a local repository there, seeded from `example/config` (`ICC_SEED_DIR`).
- **Reads**: every request reads the local clone, never the network. Parsed results are cached per commit.
- **Sync**: a background thread fetches every `ICC_GIT_SYNC_S` seconds (default 15, minimum 5) and hard-resets the clone to the remote branch, so the remote always wins. If the remote is unreachable, ICC keeps serving the local copy; `/papi/health` reports `repo.synced`, `age_s` and the last error.
- **Writes**: every UI write fetches and resets first, edits one file, commits as `<Name> via ICC` (author e-mail `ICC_GIT_EMAIL`), pushes and checks with `ls-remote` that the remote has the commit. Planner and Access edits retry once when they lose a push race; Docs saves are refused if the page changed since it was opened.

| UI action | File(s) committed |
|---|---|
| Planner: add, edit, move, delete a task | `planner.md` |
| Settings: theme, time zone; profile picture | `settings/users/<login>.yaml`, `settings/users/<login>.{jpg,png,webp}` |
| Hermes: chat folders and their instructions | `settings/hermes/<login>.yaml` |
| Docs: edit or create a page | `docs/<page>.md` |
| Access: roles, AI access, blocked people, Discord users, toolsets | `access.yaml` + a line in `changelog.md` |
| Networks: Adopt (controller → Git) | `networks.yaml` |
| Networks: Push to UniFi | a line in `changelog.md` |
| Policy / RADIUS tab: issue or revoke a certificate | `pki/certs/<serial>.yaml` + a line in `changelog.md` |
| Policy: RADIUS rules, NAS clients, defaults | `radius.yaml` + a line in `changelog.md` |
| Design › Blueprints: edit a file | the file in `blueprints/` |
| RADIUS tab: device settings | `radius-devices.yaml` + a line in `changelog.md` |
| Inventory › Endpoints: add, remove, onboarding settings | `endpoints.yaml` (settings: `radius.yaml`) + a line in `changelog.md` |
| Onboarding page: a device enrolls | `endpoints.yaml` + `pki/certs/<serial>.yaml` + a line in `changelog.md` (committed as "Onboarding via ICC") |
| RADIUS agent: new server certificate | `pki/certs/<serial>.yaml` + a line in `changelog.md` (committed as "RADIUS agent via ICC") |

The inventory, site structure and instance settings (`inventory.yaml`, `structure.yaml`, `icc.yaml`) are read-only in the UI: people change them in Git or ask the AI. The AI commits with a `Requested-by: <name> (<login>) via ICC` trailer; Changelog › Admin activity attributes commits to the accountable person (`ICC_AGENT_GIT_EMAIL` identifies the agent's own commits).

## Where state lives

| What | Where | Back up? |
|---|---|---|
| Inventory, sites, networks, Planner, changelog, instance settings, docs, access wishes | Config Git repository | Your Git server's backup. With a local repository (no `ICC_CONFIG_REPO`) the only copy is `/data/repo` |
| Per-user settings, profile pictures, chat folders and instructions | Config Git repository (`settings/`) | as above |
| Repository clone | `/data/repo` | no, re-cloned on start (unless it is the local-only repo) |
| Chat transcripts | `/data/chats/<login>/<chat-id>.json` | yes |
| AI job history (Planner runs, alarm fixes, chat runs) | `/data/jobs.json` | yes |
| Sign-in audit log (sign-in, failed sign-in, sign-out) | `/data/audit.jsonl` (trimmed when it exceeds 4 MiB) | yes |
| Session signing key (when `ICC_SESSION_SECRET` is not set) | `/data/.session_secret` | optional; losing it signs everyone out |
| Git deploy key and known_hosts, written from `ICC_GIT_SSH_KEY` / `ICC_GIT_KNOWN_HOSTS` on every start | `/data/.git_key` (0600), `/data/.known_hosts` | no, they come from your Secret / `.env` |
| Metrics | VictoriaMetrics volume or your Prometheus | per your retention needs |
| Grafana users, folders, dashboards | Grafana volume (`grafana.db`) | yes, when bundled |
| Secrets (passwords, keys, tokens) | Kubernetes Secrets / `.env` / your vault | yes, in your vault |

Chats, jobs and the audit log can contain command output and personal data, so they are kept out of Git.

## AI operator

ICC is a client of the [Hermes Agent API server](https://github.com/NousResearch/hermes-agent). Chat messages, *Execute with Hermes* on Planner tasks and *Check & fix* on alarms each start a run (`POST /v1/runs`). The prompt contains the requester, the repository location and conventions, and the house rules (`assistant.instructions` in `icc.yaml`). The API follows the run's event stream (`/v1/runs/<id>/events`) and relays it to the browser; if the stream is lost it polls `GET /v1/runs/<id>` and gives a run up only when the agent no longer knows it or stays unreachable for `ICC_HERMES_LOST_S` seconds. With `ICC_HERMES_AUTO_APPROVE=true` (default) it answers approval prompts itself; otherwise they appear in the chat. Unattended runs (Planner tasks, alarms) are queued one at a time. Runs survive an ICC restart. Details: [ai-hermes.md](ai-hermes.md).

## UI pages

| Page | Content | Source |
|---|---|---|
| Overview › Overview / Alarms | Incident priority (P1/P2/P3) per site and building, capacity, Kubernetes state, recent changes, top Planner tasks; all open alarms with *Check & fix* | inventory + metrics + `planner.md` + `changelog.md` |
| Design | Site structure (region › site › building › floor), blueprints for new sites, servers and apps, and config files with Git history | `structure.yaml`, `blueprints/`, `icc.yaml` `configFiles` |
| Inventory | Devices, Services, Kubernetes, Topology, Networks (IPAM), Dashboards; one page per device/service (Details, Metrics, Alarms, Changes, Docs) | `inventory.yaml`, `networks.yaml`, metrics, UniFi controllers |
| Planner | Task board with *Execute with Hermes* | `planner.md` |
| Changelog | Changes with numbers (`CHG-0001`), Admin activity (commits, AI runs, sign-ins) | `changelog.md`, Git log, `/data/jobs.json`, `/data/audit.jsonl` |
| Docs | Page tree, search, Mermaid, in-place editing | `docs/` in the config repository |
| Hermes | AI chats with folders, status strip, run logs | Hermes Agent, `/data/chats`, `settings/hermes/` |
| Access | Who can use the agent, what the agent can use | `access.yaml`, `access-status.yaml` |
| Policy | RADIUS rules, NAS clients, logins and server health; certificate authority (root, intermediate, CRL) and all device certificates with revoke; per device on Inventory › item › RADIUS | `radius.yaml`, `radius-devices.yaml`, `/data/radius-events.jsonl`, step-ca, `pki/certs/` |

## Security boundaries

| Boundary | Control |
|---|---|
| Browser → ICC | TLS terminated by your ingress / reverse proxy. Session cookie `icc_s`: HMAC-SHA256 signed, `HttpOnly; SameSite=Lax; Secure` (unless `ICC_COOKIE_SECURE=false`), lifetime `ICC_SESSION_TTL` (default 12 h) |
| Every page and API call | Session required (nginx `auth_request` for pages, the API for `/papi/`). The role (viewer, operator, administrator) and AI access are checked on every request; every write without an explicit rule needs an administrator. A blocked user loses open sessions at once |
| Writes | Require the header `X-ICC: 1`, which a cross-site form cannot set (CSRF) |
| Sign-in | Lockout for 5 minutes after 5 failures per person and address, 30 per address, or 50 per person; failed sign-ins are audited. Wrong LDAP passwords are not retried on the next server |
| Browser content | CSP `default-src 'self'; script-src 'self'` (no inline script), `frame-src` only `'self'`, the Grafana origin and `ICC_FRAME_SRC`, `frame-ancestors 'self'`; fonts and icons are vendored, no third-party origins |
| Metrics | Read-only proxy: GET on query endpoints only, browser cookies stripped |
| Probe targets | Only on the internal port 8081 (Service `<release>-sd`); never publish it |
| API | Binds to 127.0.0.1 (`ICC_API_BIND`); only nginx in the same container reaches it |
| Container | Non-root uid/gid 10001, `runAsNonRoot`, `allowPrivilegeEscalation: false`, all capabilities dropped, seccomp `RuntimeDefault`. Writable paths: `/data` and `/tmp` |
| Secrets | Environment variables from Kubernetes Secrets or `.env`; never in the config repository or Helm values ([secrets.md](secrets.md)) |
| AI operator | **The AI has full access by default, so anyone with AI access can do everything through it.** Give it only to people you trust with that ([access.md](access.md)). Until you save rules, everyone who can sign in has it. Chats are private to their owner; alarm and Planner runs are shared |

The bundled blackbox exporter is the exception to non-root: ICMP probes need a raw socket, so it runs as root with `NET_RAW` (`monitoring.blackbox.enabled=false` if your policy forbids that).
