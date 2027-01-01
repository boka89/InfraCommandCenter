# Upgrading

ICC is beta: minor versions can change configuration or behaviour. Read the [changelog](../CHANGELOG.md) for every version between yours and the target before upgrading. Only the latest release gets fixes ([SECURITY.md](../SECURITY.md)).

## Versions and pinning

| Artifact | Tags | Pin in production |
|---|---|---|
| Image `ghcr.io/boka89/infracommandcenter` | `X.Y.Z-<alpha|beta>` per release; `alpha` / `beta` (latest release of that channel); `main` and `sha-<commit>` (builds of the main branch, unreleased) | a release tag, e.g. `0.8.1-beta` |
| Chart `oci://ghcr.io/boka89/charts/infra-command-center` | `X.Y.Z-<alpha|beta>`, same as the app version | `--version 0.8.1-beta` |
| Git tag | `vX.Y.Z-beta` (earlier `vX.Y.Z-alpha`) | for installs from a checkout or Argo CD `targetRevision` |

The chart's `image.tag` defaults to its `appVersion`, so pinning the chart version pins the image. If you set `image.tag` explicitly, change it together with the chart version. Do not run `main`, `alpha` or `beta` in production: the version would change on every restart.

Check what is running: `curl -s https://icc.example.com/papi/health` (field `version`), or the version under the user in the sidebar.

## Before you upgrade

1. Read the changelog entries between the two versions (`### Changed` sections can need action).
2. Back up the data volume ([operations.md](operations.md#backup-and-restore)). Configuration is in Git and needs nothing extra.
3. Note that ICC restarts with a short outage (single replica, `Recreate`). Running AI runs continue in Hermes; ICC picks them up again after the restart.

## Helm

```bash
helm upgrade icc oci://ghcr.io/boka89/charts/infra-command-center --version <new-version> \
  -n icc -f my-values.yaml
kubectl -n icc rollout status deploy/icc
curl -s https://icc.example.com/papi/health
```

Compare the defaults before upgrading: `helm show values oci://ghcr.io/boka89/charts/infra-command-center --version <new-version>`. The bundled VictoriaMetrics, Grafana, Vaultwarden and Hermes images are pinned in the chart values and move with the chart; override `monitoring.victoriametrics.image`, `monitoring.grafana.image`, `vaultwarden.image` or `ai.deploy.image` to hold them back.

With Argo CD or Flux, change the chart version (Argo CD `targetRevision`) and, if you set it, `image.tag` in the same commit. Use existing Secrets instead of chart-generated ones ([operations.md](operations.md#troubleshooting), last row).

## Docker Compose

The image tag comes from `ICC_TAG` (default: the version of the checked-out `docker-compose.yml`).

```bash
cd InfraCommandCenter && git fetch --tags && git checkout v<new-version>   # updates the compose files and default tag
cd deploy/compose && docker compose pull && docker compose up -d
```

Or keep your compose files and only set `ICC_TAG=<new-version>` in `.env`, then `docker compose pull icc && docker compose up -d icc`. Compare `deploy/compose/.env.example`, `vm-scrape.yml` and `blackbox.yml` with your copies after checking out a new tag.

## Rollback

| Install | Rollback |
|---|---|
| Helm | `helm rollback icc <revision> -n icc` (`helm history icc -n icc` lists revisions) |
| Argo CD / Flux | revert the version commit |
| Compose | set `ICC_TAG` back and `docker compose up -d icc` |

A rollback keeps the data volume (chat JSON files, `jobs.json`, `audit.jsonl`); restore the backup taken before the upgrade if the older version cannot read it. Configuration files in Git are rolled back with `git revert`.

## Version-specific notes

| Upgrading to | Note |
|---|---|
| 0.2.0 | Alarms became incidents (P1/P2/P3/none) instead of warning levels; set `priority:` on inventory items that are critical. The chart sets `enableServiceLinks: false` |
| 0.2.1 | Fixes the Git key `bad permissions` failure after volume remounts; all bundled pods use `fsGroupChangePolicy: OnRootMismatch` |
| 0.4.5 | The config repository is pulled in the background every `ICC_GIT_SYNC_S` seconds (default 15); `/papi/health` reports the sync state |
| 0.5.0 | New `access.yaml` / `access-status.yaml` in the config repository and `scripts/hermes_access_sync.py` for the agent host ([access.md](access.md)); optional |
| 0.5.2 | Required for auto-approval with current Hermes Agent versions |
| 0.6.0 | Optional PKI, RADIUS and endpoint onboarding (off unless `pki.enabled` / `radius.enabled`, [radius-pki.md](radius-pki.md)); new config files `radius.yaml`, `radius-devices.yaml`, `endpoints.yaml`, `netgroups.yaml`, `cert-templates.yaml`, `pki/certs/`. Pages that edit configuration now have one Save button (bottom right) and ask before you leave unsaved changes |
| 0.6.1 | NAS shared secrets can be typed on Policy › Network devices (kept on the data volume, not in Git); the NAS Secret keeps working. If you typed a real secret into the older "RADIUS secret" (key name) field, it is in `radius.yaml` and its Git history: type it again as the shared secret (that resets the key name) and consider changing it on the device |
| 0.7.0 | **Roles.** Until you save rules on the Access page everybody who can sign in stays an administrator with AI access, as before; the page shows a warning. Give your admin group *Administrator* first, then lower *Everyone else* ([access.md](access.md)). `groups` and `users` in an existing `access.yaml` are read as rules. **AI chats are private** to the person who started them. **Alarms** of P1 and P2 are now sent to `ICC_NOTIFY_URL` if you have set it; `ICC_ALERTS=false` switches that off ([monitoring.md](monitoring.md#alarms-without-a-browser)). **`/healthz`** now fails when the API hangs. Behind your own reverse proxy set `ICC_TRUSTED_PROXIES` (chart: `trustedProxies`), so the sign-in lockout sees the real client address |
| 0.7.1 | Nothing to change. **RADIUS on Kubernetes users should upgrade**: 0.7.0 and older load new NAS clients, shared secrets and renewed certificates only after a restart of the RADIUS pods. A RADIUS condition without a value is now refused on save; check that no rule shows "any" where you meant to limit it. `radius.nasSecret` is optional. New: `ICC_CA_FILE` (chart: `trustedCA`) and `ICC_GIT_TIMEOUT` ([configuration.md](configuration.md)). Docker Compose with PKI: take the new `docker-compose.yml` (it adds `ca-init`) and run `chmod 644 deploy/compose/pki/root_ca.crt` |
| 0.7.2 | Nothing to change. The RADIUS pods restart one after the other during the upgrade; from this version each one stops at once instead of after 30 seconds. K3s with two RADIUS servers on its built-in ServiceLB: check the node labels in [radius-pki.md](radius-pki.md). |
| 0.8.0 | Nothing to change. New page Design › Blueprints; it is empty until the configuration repository has a `blueprints/` folder ([configuration.md](configuration.md#the-configuration-repository)) |
| 0.8.1 | Nothing breaks. **Proxmox users should change the scrape job** so that every node is asked: use the target list `/sd/proxmox.json` ([monitoring.md](monitoring.md#proxmox)). With a job that asks one node, all Proxmox data still stops when that node is down; ICC now sends an alarm for that. |
