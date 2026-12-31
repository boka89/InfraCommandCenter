# Operations

Day-2 tasks for a running ICC: health checks, logs, backup and restore, resources, troubleshooting and uninstall. Upgrades are in [upgrading.md](upgrading.md). Commands assume the Helm release `icc` in namespace `icc` (objects `icc`, `icc-vm`, ...; see [architecture](architecture.md#components)) or the Compose project in `deploy/compose`.

## Health checks

| Endpoint | Port | Auth | Answers | Use |
|---|---|---|---|---|
| `GET /healthz` | 8080 | none | `ok` when the API answers; fails when it is stopped or stuck | Docker `HEALTHCHECK`, Kubernetes readiness and liveness probes |
| `GET /healthz` | 8081 | none | `ok` from the internal nginx server | in-cluster checks of the probe-target port |
| `GET /papi/health` | 8080 | none | `{"ok": true, "version": "...", "repo": {"synced": true, "age_s": 12, "interval_s": 15, "error": "..."}}` | API up, running version, background Git sync state (`synced: false` + `error` when the remote is unreachable; `null` before the first background sync or for a local-only repo) |
| `GET /papi/auth/methods` | 8080 | none | enabled sign-in methods, instance name, version | API up and config repository readable (CI waits for this one) |
| `GET /papi/hermes/health` | 8080 | session | `{"ok": true}` or `{"ok": false, "error": "..."}` | ICC can reach the Hermes Agent API server |
| `GET /sd/probes.json` | 8081 | none (internal port) | Prometheus `http_sd` target list | probe targets generated from the inventory |
| `GET /sd/proxmox.json` | 8081 | none (internal port) | Prometheus `http_sd` target list | Proxmox nodes for the pve-exporter, from the inventory |

Bundled components: VictoriaMetrics `/health` (8428), blackbox exporter `/-/healthy` (9115), Grafana `/api/health` (3000), Vaultwarden `/alive`. The chart uses these as readiness probes.

```bash
curl -s https://icc.example.com/papi/health
kubectl -n icc exec deploy/icc -- wget -qO- http://127.0.0.1:8081/sd/probes.json | head -c 500
```

The sidebar shows the running version under the signed-in user; the footer status line shows the last refresh and failed metric queries.

## Logs

Everything goes to the container's stdout/stderr:

| Source | Format |
|---|---|
| nginx access log | stdout, combined format |
| nginx errors | stderr (`warn` and above) |
| ICC API | `<UTC timestamp> <message>`; requests are logged with the client IP, except `/papi/health`, `/papi/auth` and `/papi/sd/` |

```bash
kubectl -n icc logs deploy/icc -f
docker compose logs -f icc            # from deploy/compose
```

Lines worth knowing:

| Line | Meaning |
|---|---|
| `config repo ready: <repo> <branch> <path> · N tasks, N nodes` | startup clone/pull succeeded |
| `ICC <version> · auth: ... · agent: ... · metrics: ...` | effective configuration at startup |
| `config repo init failed (will retry on request): ...` | first clone failed (URL, key, network); the API keeps running |
| `config repo sync failed (serving the local copy): ...` / `config repo sync recovered` | background sync lost / regained the remote |
| `git key permissions reset to 0600` | the SSH key had lost its mode after a volume remount; fixed automatically |
| `push failed / race ...` | a UI write could not be pushed (no write access, branch protection, or a concurrent push) |
| `local config repo created from ...` | no `ICC_CONFIG_REPO`: a local repository was seeded from the example |
| `WARNING: local sign-in is enabled but there are no users ...` | set `ICC_ADMIN_USER` + `ICC_ADMIN_PASSWORD` or mount `ICC_USERS_FILE` |
| `WARNING: ldap provider enabled but ldap3 is not installed` | only in custom builds without `ldap3` |
| `icc: a process exited (api=..., web=...), stopping container` | the API or nginx died; the orchestrator restarts the container |

## Backup and restore

### What to back up

| Data | Location | How |
|---|---|---|
| Configuration (inventory, sites, Planner, changelog, docs, settings, access) | Config Git repository | Back up your Git server. Every UI edit is already a commit there |
| Local-only configuration repository (no `ICC_CONFIG_REPO`) | `/data/repo` | **Only copy.** Back up the data volume, or move to a remote repository (below) |
| Chat transcripts | `/data/chats/` | data volume backup |
| AI job history | `/data/jobs.json` | data volume backup |
| Sign-in audit log | `/data/audit.jsonl` | data volume backup |
| Session signing key | `/data/.session_secret` (absent when `ICC_SESSION_SECRET` is set) | optional; without it users sign in again |
| Secrets (admin password, Git key/token, OIDC/LDAP/Hermes secrets, users file) | Kubernetes Secrets or `.env` | your vault |
| Metrics | VictoriaMetrics volume (`storage-icc-vm-0` / compose `vm-data`) | optional; VictoriaMetrics snapshots or `vmbackup` |
| Grafana | `icc-grafana` PVC (`grafana.db`) | when bundled |
| Vaultwarden | `data-icc-vaultwarden-0` PVC / compose `vw-data` | follow Vaultwarden's backup guidance; it holds your credentials |
| Certificate authority (when `pki.enabled`) | step-ca PVC `db-<release>-ca-0` / compose `ca` volume; offline root key from `icc_pki_init.sh` | PVC snapshot or volume backup; keep the root key offline (USB key or vault) |
| iPSK passphrases, onboarding links | `/data/radius-psk.json`, `/data/onboard.json` | data volume backup (secrets: protect the archive) |
| Bundled Hermes Agent | `data-icc-hermes-0` PVC (`/opt/data`) | when `ai.deploy.enabled` |

`/data/repo`, `/data/.git_key` and `/data/.known_hosts` do not need a backup when the configuration is in a remote repository: the clone is recreated and the key files are rewritten from the environment on every start.

### Encrypted backup of ICC's own data

**Design › Config › Backup** (administrators) downloads one encrypted file with everything in `/data` that is not in
Git: chats, AI job history, logs, PSKs, NAS shared secrets, session key, and the local config repository if you use
one. Choose a passphrase of at least 12 characters; without it nobody can open the file. On the command line:

```bash
kubectl -n icc exec deploy/icc -- env ICC_BACKUP_PASSPHRASE='...' python3 /app/api/icc_api.py backup > icc.iccbackup   # no -t: it would damage the file
kubectl -n icc exec -i deploy/icc -- env ICC_BACKUP_PASSPHRASE='...' python3 /app/api/icc_api.py restore --force < icc.iccbackup
kubectl -n icc rollout restart deploy/icc
```

`restore` checks the passphrase and the file before it changes anything, and refuses a volume in use without `--force`.
Not included: metrics, step-ca and Vaultwarden (see the table above).

### Back up the data volume

```bash
# Kubernetes: copy the files out of the running pod (the image has tar)
kubectl -n icc exec deploy/icc -- tar czf - -C /data --exclude=./repo chats jobs.json audit.jsonl .session_secret > icc-data-$(date +%F).tgz

# Docker Compose (volume icc_icc-data)
docker run --rm -v icc_icc-data:/data -v "$PWD":/backup alpine tar czf /backup/icc-data-$(date +%F).tgz -C /data .
```

Add `repo` (drop `--exclude=./repo`) when you run with a local-only repository, and `radius-psk.json onboard.json` when you use RADIUS iPSK or endpoint onboarding. Volume snapshots (Longhorn, CSI snapshots, ZFS) work as well; ICC writes small JSON files atomically, so a crash-consistent snapshot is fine.

### Restore

1. Install ICC with the same values / `.env` and Secrets (same `ICC_CONFIG_REPO`).
2. Scale it down (`kubectl -n icc scale deploy/icc --replicas=0`, or `docker compose stop icc`) and copy the archive into the data volume, owned by uid/gid 10001, e.g. with a temporary pod/container that mounts the volume.
3. Start ICC. It clones the repository again and resumes following AI runs that the agent still knows.

### Move from the local repository to your own Git server

The remote is only attached when the clone is created, so:

1. Copy the local repository out (`kubectl -n icc exec deploy/icc -- tar czf - -C /data repo > repo.tgz`) and push its history to the new remote (`git remote add origin <url> && git push origin main`).
2. Set `ICC_CONFIG_REPO` (Helm `config.repo`) and the deploy key.
3. Delete `/data/repo` (`kubectl -n icc exec deploy/icc -- rm -rf /data/repo`) and restart ICC; it clones the new remote.

## Resources and scaling

ICC runs as **one replica**: the data volume is `ReadWriteOnce`, the Deployment uses `strategy: Recreate`, and running AI jobs are tracked by that one process. Do not scale it beyond one. Expect a short outage on every restart or upgrade.

| Workload | Chart default requests / limits | Storage default |
|---|---|---|
| ICC (`resources`) | 20m CPU, 96Mi / 500m CPU, 384Mi | `persistence.size: 2Gi` |
| VictoriaMetrics (`monitoring.victoriametrics.resources`) | 50m, 128Mi / 1 CPU, 1Gi | `storage: 10Gi`, `retention: 90d`, `scrapeInterval: 60s` |
| Grafana (`monitoring.grafana.resources`) | 50m, 192Mi / 1 CPU, 1Gi | `storage: 5Gi` |
| Hermes Agent (`ai.deploy.resources`) | 100m, 512Mi / 2 CPU, 4Gi | `storage: 10Gi` |
| Vaultwarden | none set | `storage: 2Gi` |

The ICC volume holds the clone, chats and job history; 2 GiB is plenty for typical installs. Size VictoriaMetrics by the number of series you scrape and the retention, and the RADIUS pods by endpoints: see [Sizing](sizing.md). The Compose file sets no limits.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Empty pages, HTTP 500 on inventory/Planner, log `Load key "/data/.git_key": bad permissions` | Before 0.2.1: a volume remount with `fsGroup` made the SSH key group-readable, so ssh refused it | Upgrade to 0.2.1 or later (the key is reset to 0600 before every Git call, and the chart uses `fsGroupChangePolicy: OnRootMismatch`). Quick fix on old versions: `kubectl -n icc exec deploy/icc -- chmod 600 /data/.git_key` |
| `502 Bad Gateway` on `/api/vm/...`, no metrics anywhere | The metrics URL uses a short in-cluster name (`http://vm:8428`); nginx's resolver ignores search domains | Use the FQDN, e.g. `http://vm.monitoring.svc.cluster.local:8428`. The chart's bundled URL already is. In other environments set `ICC_RESOLVER` to a DNS server that resolves the name |
| `503` on `/api/vm/...`: `no metrics backend configured` | `ICC_METRICS_URL` is empty | Enable the bundled VictoriaMetrics or set `monitoring.url` / `ICC_METRICS_URL` |
| Container exits at start: nginx render error or `invalid upstream URL` | Kubernetes service links injected `ICC_PORT=tcp://...` (a Service named `icc`), or a metrics/docs URL without `http(s)://` | Since 0.2.0 the chart sets `enableServiceLinks: false` and non-numeric port variables are ignored. In your own manifests set `enableServiceLinks: false`. Use full URLs for `ICC_METRICS_URL` and `ICC_DOCS_URL` |
| Sign-in "succeeds" but you land on the login page again | Plain HTTP with secure cookies | Use HTTPS, or set `ICC_COOKIE_SECURE=false` for local testing only |
| Login page shows no username/password form | Neither `local` nor `ldap` in `ICC_AUTH_PROVIDERS` | Add a provider ([auth.md](auth.md)) |
| `Too many failed sign-ins, wait 5 minutes.` | 5 failures of that person from that address within 5 minutes (30 per address, 50 per person) | Wait. Behind a proxy set `ICC_TRUSTED_PROXIES` (chart: `trustedProxies`) so ICC sees the real client addresses |
| Everyone is locked out after one person mistypes, the log shows `10.42.0.1` for every sign-in | K3s ServiceLB hides the client address from Traefik, so all sign-ins count for one address | Set `externalTrafficPolicy: Local` on the Traefik Service (K3s: a `HelmChartConfig` named `traefik` in `kube-system` with `service.spec.externalTrafficPolicy: Local`) |
| OIDC: redirect URI mismatch, or SSO sign-in failed | `ICC_PUBLIC_URL` does not match the registered redirect `https://<icc>/papi/oidc/callback`, or the user is not in `ICC_OIDC_ALLOWED_GROUPS` | Fix the URL / groups; the reason is in the API log and in Admin activity |
| A Git change does not show in ICC | Background sync runs every `ICC_GIT_SYNC_S` seconds | Wait up to that interval; check `/papi/health` for `repo.synced` and `repo.error` |
| UI saves fail; log `push failed / race` | Deploy key or token without write access, branch protection on `ICC_CONFIG_BRANCH`, or a host key mismatch | Grant write access; allow pushes from the ICC key; check `ICC_GIT_KNOWN_HOSTS` |
| Grafana dashboards do not embed (blank frame) | CSP `frame-src` does not include the Grafana origin, or the dashboard is not public | Set `monitoring.grafanaUrl` / `ICC_GRAFANA_URL` (extra origins: `ICC_FRAME_SRC`) and use public dashboards |
| Every internal probe is down; public ones are fine | The blackbox exporter cannot resolve internal names | Set `monitoring.blackbox.dnsServers` (and `dnsSearches`) |
| Longhorn shows only some volumes | Scraping the `longhorn-backend` Service hits one manager per scrape | Scrape every `longhorn-manager` pod ([monitoring.md](monitoring.md#longhorn)) |
| Hermes page: `No AI agent configured (ICC_HERMES_URL)` | No agent URL | Set `ai.url` / `ICC_HERMES_URL` and the API key ([ai-hermes.md](ai-hermes.md)) |
| AI runs stop at an approval | `ICC_HERMES_AUTO_APPROVE=false`, or Hermes refused the automatic answer | Answer the approval card in the chat; before 0.5.2 auto-approval failed on current Hermes versions, upgrade |
| Argo CD shows the chart permanently OutOfSync; generated passwords change | Helm `lookup` returns nothing under Argo CD, so generated Secrets (`icc-admin`, `icc-hermes`, `icc-grafana-admin`) are re-rendered | With GitOps, create these Secrets yourself and set `auth.local.existingSecret`, `ai.existingSecret`, `monitoring.grafana.adminSecret` |

To look inside the container: `kubectl -n icc exec -it deploy/icc -- sh` (Alpine; `git`, `wget`, `python3` available). The rendered nginx config is `/tmp/nginx/nginx.conf`.

## Uninstall

### Helm

```bash
helm uninstall icc -n icc
```

Kept after uninstall, delete them yourself if you want the data gone:

| Object | Why it stays |
|---|---|
| PVC `icc-data` | `helm.sh/resource-policy: keep` |
| Secrets `icc-admin`, `icc-hermes`, `icc-grafana-admin` (when generated) | `helm.sh/resource-policy: keep` |
| PVCs `storage-icc-vm-0`, `data-icc-hermes-0`, `data-icc-vaultwarden-0` | StatefulSet volume claims are not deleted with the StatefulSet |
| Secrets you created (Git key, OIDC, Hermes, ...) | not managed by the chart |

The `icc-grafana` PVC is part of the release and is deleted. Then `kubectl delete namespace icc` removes everything left in the namespace. Your configuration repository is untouched.

### Docker Compose

```bash
docker compose down        # stops and removes the containers, keeps the volumes
docker compose down -v     # also deletes icc-data, vm-data and vw-data
```
