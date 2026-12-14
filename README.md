# Infra Command Center (ICC)

ICC is a self-hosted, AI-first command center for the infrastructure of a small or medium business. One small container (nginx + a Python API) shows one organisation's inventory, sites, live health, alarms, Kubernetes state, networks (IPAM), plans, changes and documentation — and, optionally, network access control: its own certificate authority and RADIUS servers for 802.1X **EAP-TLS**, **MAB** and **iPSK** with easy-to-read policies. Its "database" is a Git repository you own: configuration is plain YAML/Markdown, and every edit made in the UI is a commit. An AI operator ([Hermes Agent](https://github.com/NousResearch/hermes-agent)) can be connected to chat with, execute Planner tasks and fix alarms through the same repository. Git server, monitoring, sign-in, vault and agent are bring-your-own, with bundled fallbacks (VictoriaMetrics, blackbox exporter, Grafana, Vaultwarden, Hermes Agent).

Product overview: **https://infracc.bokors.net**. This repository holds the code and all technical documentation.

> **Status: 0.6.1-beta.** Usable, but configuration and APIs can still change before 1.0. Read the [changelog](CHANGELOG.md) before upgrading, and [open an issue](https://github.com/boka89/InfraCommandCenter/issues) for anything that breaks.

![ICC overview with the example configuration](docs/img/overview.png)

## Quick start

### Docker Compose (single host)

```bash
git clone https://github.com/boka89/InfraCommandCenter && cd InfraCommandCenter/deploy/compose
cp .env.example .env          # set ICC_ADMIN_PASSWORD
docker compose up -d          # ICC 0.6.1-beta + VictoriaMetrics + blackbox exporter
# open http://<host>:8080/ and sign in as admin
```

### Kubernetes (Helm)

```bash
helm install icc oci://ghcr.io/boka89/charts/infra-command-center --version 0.6.1-beta \
  -n icc --create-namespace \
  --set ingress.enabled=true --set ingress.host=icc.example.com
kubectl -n icc get secret icc-admin -o jsonpath='{.data.admin-password}' | base64 -d; echo
```

Both start with an example configuration (ACME Ltd, 2 sites, 15 nodes, 8 services) in a local Git repository on the data volume. Next steps:

1. Point ICC at your own repository (`ICC_CONFIG_REPO` / Helm `config.repo`) and copy `example/config/` into it as a starting point. See [Configuration](docs/configuration.md).
2. Connect your AI agent (`ICC_HERMES_URL` / Helm `ai.url`). See [AI operator](docs/ai-hermes.md).
3. Add metrics sources (node-exporter, pve-exporter, kube-state-metrics, windows_exporter). See [Monitoring](docs/monitoring.md).

## Sizing

ICC itself always runs as **one replica** (the data volume is `ReadWriteOnce`), so it does not scale out. What grows with your network is the metrics backend (monitoring) and the RADIUS pods (network access control). The two tables below say what to give each of them. Numbers marked *measured* come from the benchmark described under the tables; everything else is an estimate, so check it against your own metrics.

### Node monitoring

ICC stores no metrics. The bundled VictoriaMetrics scrapes the exporters and the blackbox probes, and every open ICC tab runs about 30 instant queries every 30 seconds. The load therefore follows the number of **active series**: a Linux node with node-exporter or a Windows node with windows_exporter is about **1,000 series**, an ICMP/TCP/HTTP probe about **20**, and a Proxmox guest about **30**.

| Tier | Monitored nodes (with an exporter) | Probe-only targets | Active series (approx.) | VictoriaMetrics `resources` (requests / limits) | VictoriaMetrics `storage` (60 s scrape, 90 d) | ICC `resources` |
|---|---|---|---|---|---|---|
| Small (chart defaults) | up to 40 | up to 500 | 50k | 50m, 128Mi / 1 CPU, 1Gi | `10Gi` (default) | defaults (20m, 96Mi / 500m, 384Mi) |
| Medium | up to 250 | up to 2,000 | 300k | 250m, 1Gi / 2 CPU, 2Gi | `60Gi` | defaults |
| Large | up to 1,000 | up to 5,000 | 1.1M | 1 CPU, 4Gi / 4 CPU, 8Gi | `250Gi` | 50m, 128Mi / 1 CPU, 512Mi |
| Beyond 1,000 nodes | bring your own backend (VictoriaMetrics cluster, Mimir, Thanos) with `monitoring.url` | | | | | ICC's UI is not tested past about 1,000 inventory nodes |

- **Storage** is about **0.2 MB per active series** for 90 days at a 60 s scrape (VictoriaMetrics compresses to about 1 byte per sample; the figure adds index and 25 % free space for merges). Halve the scrape interval or double the retention and the storage doubles. Disk, not CPU, is what the chart default runs out of first.
- **CPU and memory** follow VictoriaMetrics' own published sizing (about 500k active series per vCPU and 4 GB at a 30 s scrape); the limits above keep headroom for queries from several open ICC tabs and Grafana.
- Helm keys: `monitoring.victoriametrics.resources`, `monitoring.victoriametrics.storage`, `monitoring.victoriametrics.scrapeInterval`, `monitoring.victoriametrics.retention` and `resources` (ICC). More in [Operations › Resources and scaling](docs/operations.md#resources-and-scaling).

### RADIUS nodes and endpoints

Every RADIUS pod (FreeRADIUS plus the ICC agent sidecar) decides every login locally from its cached policy bundle, so login rate scales with pods while the **number of endpoints** is limited by ICC, which keeps endpoints and certificate records in the Git repository and rebuilds the bundle after every change. Keep at least **two pods** (NAS devices list both), and size them so that **one pod alone** can carry all logins while the other restarts.

| Tier | Endpoints (certificates + MAC-only) | RADIUS pods (`radius.replicas`) | FreeRADIUS container (requests / limits) | Agent container (requests / limits) | ICC `resources` | Bundle rebuild after a change |
|---|---|---|---|---|---|---|
| Small (chart defaults) | up to 1,000 | 2 | 20m, 48Mi / 1 CPU, 256Mi | 10m, 32Mi / 500m, 128Mi | defaults | under 1 s |
| Medium | up to 10,000 | 2 | 250m, 128Mi / 1 CPU, 256Mi | 100m, 64Mi / 500m, 128Mi | 50m, 256Mi / 1 CPU, 768Mi | about 6 s |
| Large | up to 25,000 | 2–3 | 500m, 128Mi / 2 CPU, 256Mi | 200m, 128Mi / 1 CPU, 256Mi | 100m, 512Mi / 2 CPU, 1.5Gi | about 15 s |
| Beyond 25,000 | not recommended: Git as the store becomes the bottleneck | | | | | |

Login capacity of **one pod** (limits as in the Small tier):

| Method | Measured | CPU per login (FreeRADIUS + agent) | Per-pod ceiling at 1 CPU (estimate) | What it means |
|---|---|---|---|---|
| EAP-TLS (full handshake, RSA 2048 server key) | ~300 logins/s, test client was the limit | ~2.1 ms + ~0.3 ms | ~450 logins/s | 10,000 devices that all log in again at once (power cut, controller reboot) are through in under a minute |
| MAB (PAP/CHAP, MAC lookup) | ~700 logins/s | ~0.2 ms + ~0.25 ms | ~700 logins/s (bound by round-trip latency, not CPU) | MAB is never the bottleneck |
| iPSK (MAB with a PSK in the reply) | same as MAB | same as MAB | ~700 logins/s | as MAB |

- Steady-state load is low: with a reauthentication timer (`Session-Timeout`) of one hour, 10,000 endpoints make about **3 logins/s**. Wi-Fi roaming without 802.11r/OKC adds a full EAP-TLS login per roam; that is where a busy site spends its RADIUS capacity.
- Memory: FreeRADIUS used 60–100 MiB under load (*measured*). The agent holds the bundle, which grows by about **1.5 MiB per 1,000 endpoints** (12 MiB JSON at 50,000), plus a second copy while it swaps in a new one; raise its limit to 256Mi above 10,000 endpoints.
- The rebuild runs while ICC holds its Git lock, so UI saves wait for it. Rebuilds happen only after a change, not on every agent poll.
- More pods add login capacity and failure tolerance, not endpoint capacity. A third pod needs a third address on every NAS (`radius.service.loadBalancerIPs`).
- The CA (step-ca, one pod) only works when certificates are issued or revoked; logins need only the cached chain and CRL, so it needs no sizing beyond the defaults.

**How these were measured** (ICC 0.6.1, December 2026): the repository's `tests/radius_test.py` environment (FreeRADIUS 3.2 with the chart's configuration, the ICC agent, a fake step-ca) on a 4-vCPU cloud VM without CPU limits, driven by `eapol_test` (8 in parallel) for EAP-TLS and a UDP load generator (up to 256 outstanding requests) for MAB; CPU per login is from `/proc` of the FreeRADIUS and agent processes. Bundle sizes, parse times and agent memory were measured with synthetic 1,000 / 10,000 / 50,000-endpoint bundles. Your NAS, network latency and certificate key sizes will move these numbers; watch `icc_radius_logins_total` and the pods' CPU after go-live.

## Documentation

Start at the [documentation index](docs/index.md).

| Area | Documents |
|---|---|
| Concepts | [Architecture](docs/architecture.md) · [Design system](docs/design.md) |
| Setup | [Install with Docker](docs/install-docker.md) · [Install on Kubernetes](docs/install-kubernetes.md) · [Configuration](docs/configuration.md) · [Sign-in: local, LDAP/AD, OIDC](docs/auth.md) · [Monitoring](docs/monitoring.md) · [AI operator: Hermes Agent](docs/ai-hermes.md) · [Access page](docs/access.md) · [Secrets and Vaultwarden](docs/secrets.md) · [RADIUS and PKI: EAP-TLS, MAB, iPSK](docs/radius-pki.md) |
| Operations | [Operations: health, backup, logs, troubleshooting](docs/operations.md) · [Upgrading](docs/upgrading.md) |
| Development | [Development](docs/development.md) · [Contributing](CONTRIBUTING.md) |
| Project | [Changelog](CHANGELOG.md) · [Roadmap](ROADMAP.md) · [Security policy](SECURITY.md) · [License](LICENSE) |

## Artifacts

| Artifact | Location |
|---|---|
| Container image | `ghcr.io/boka89/infracommandcenter:<version>`, e.g. `0.6.1-beta`. Builds of `main` are tagged `main` and `sha-<commit>`. |
| Helm chart | `oci://ghcr.io/boka89/charts/infra-command-center` (chart version = app version) |
| Releases | [GitHub releases](https://github.com/boka89/InfraCommandCenter/releases): prereleases, tags `vX.Y.Z-beta` (earlier `vX.Y.Z-alpha`) |

## License

[Apache License 2.0](LICENSE). Bundled third-party assets are listed in [NOTICE](NOTICE): Lato fonts (SIL OFL 1.1) and service icons from homarr-labs/dashboard-icons (Apache-2.0). Hermes Agent is a separate project by Nous Research (MIT).
