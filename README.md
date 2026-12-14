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

ICC itself always runs as **one pod** (its data volume is `ReadWriteOnce`). What grows with your network is the metrics backend (node monitoring) and the RADIUS pods (network access control), sized in the two tables below. Numbers come from the benchmark described under the RADIUS table where marked *measured*; the rest are estimates, so check them against your own metrics after go-live.

### Node monitoring

| Monitored nodes | Active series | VictoriaMetrics pods | CPU per pod (request / limit) | Memory per pod (request / limit) | Disk (90 days, 60 s scrape) | blackbox exporter pods | ICC pod (request / limit) |
|---|---|---|---|---|---|---|---|
| up to 50 (chart defaults) | 50k | 1 single-node | 50m / 1 | 128Mi / 1Gi | 15Gi (default is 10Gi: enough for about 35 nodes) | 1 | 20m, 96Mi / 500m, 384Mi (defaults) |
| up to 250 | 250k | 1 single-node | 250m / 2 | 1Gi / 3Gi | 60Gi | 1 | defaults |
| up to 1,000 | 1M | 1 single-node | 1 / 4 | 4Gi / 8Gi | 250Gi | 1 | 50m, 128Mi / 1, 512Mi |
| up to 2,500 | 2.5M | 1 single-node | 2 / 6 | 10Gi / 20Gi | 600Gi | 2 | 100m, 256Mi / 1, 1Gi |
| up to 5,000 | 5M | 1 single-node | 4 / 8 | 20Gi / 40Gi | 1.2Ti | 2 | 100m, 256Mi / 2, 1Gi |
| up to 10,000 | 10M | cluster: 3 vmstorage, 2 vminsert, 2 vmselect, 2 vmagent | vmstorage 4 / 6, vminsert 1 / 2, vmselect 2 / 4, vmagent 1 / 2 | vmstorage 16Gi / 24Gi, vminsert 1Gi / 2Gi, vmselect 4Gi / 8Gi, vmagent 1Gi / 2Gi | 1.5Ti per vmstorage (4.5Ti total, every sample stored twice) | 3 | 200m, 512Mi / 2, 2Gi |
| up to 25,000 | 25M | cluster: 6 vmstorage, 3 vminsert, 3 vmselect, 4 vmagent | as for 10,000 | vmstorage 24Gi / 32Gi, the rest as for 10,000 | 1.8Ti per vmstorage (11Ti total) | 4 | 200m, 512Mi / 2, 2Gi |

- **Series per node**: a Linux node with node-exporter or a Windows node with windows_exporter is about **1,000 series**, an ICMP/TCP/HTTP probe about **20**, a Proxmox guest about **30**. The table assumes one exporter and one probe per node; probe-only devices (switches, APs, printers) cost about 1/50 of a node.
- **Disk** is about **0.2 MB per series** for 90 days at a 60 s scrape (VictoriaMetrics compresses to about 1 byte per sample; the figure adds the index and 25 % free space for merges). It scales linearly: 45 days or a 120 s scrape halves it. In the cluster rows every sample is stored on two vmstorage pods (`-replicationFactor=2`), so one of them can fail.
- **CPU and memory** follow VictoriaMetrics' published sizing (about 500k series per vCPU and 4 GB), with headroom for queries from open ICC tabs and Grafana.
- **Up to 5,000 nodes** the Helm chart's bundled single-node VictoriaMetrics is enough: set `monitoring.victoriametrics.resources`, `.storage`, `.retention` and `.scrapeInterval`. **From 10,000 nodes** run a VictoriaMetrics cluster (e.g. the `victoria-metrics-cluster` Helm chart) and point ICC at its vmselect with `monitoring.url`; the chart does not deploy a cluster itself.
- **ICC's browser UI** is the limit above about 2,500 nodes: every 30 s each open tab matches metrics to nodes with a linear search, which costs about 0.1 s at 1,000 nodes, 0.35 s at 2,500 and 6 s at 10,000 (*measured* in Node.js). Indexing that lookup is a planned fix; until then, monitor 10,000 nodes in Grafana and keep the inventory in ICC.

### RADIUS nodes and endpoints

| Endpoints (certificate + MAC-only) | RADIUS pods (`radius.replicas`) | FreeRADIUS container (request / limit) | Agent container (request / limit) | Disk per RADIUS pod | ICC pod (request / limit) | Login capacity with one pod down: EAP-TLS / MAB and iPSK | Bundle rebuild after a change |
|---|---|---|---|---|---|---|---|
| up to 1,000 (chart defaults) | 2 | 20m, 48Mi / 1, 256Mi | 10m, 32Mi / 500m, 128Mi | 64Mi (default) | defaults | 300 / 700 logins/s | under 1 s |
| up to 10,000 | 2 | 250m, 128Mi / 1, 256Mi | 100m, 64Mi / 500m, 128Mi | 64Mi | 50m, 256Mi / 1, 768Mi | 300 / 700 logins/s | about 6 s |
| up to 25,000 | 3 | 500m, 128Mi / 2, 256Mi | 200m, 128Mi / 1, 256Mi | 128Mi | 100m, 512Mi / 2, 1.5Gi | 600 / 1,400 logins/s | about 15 s |
| above 25,000 | not recommended yet: ICC keeps endpoints and certificate records in Git, and rebuilding the policy bundle becomes the bottleneck | | | | | | |

- **Measured per pod** (one FreeRADIUS + agent): EAP-TLS about **300 logins/s** (the test client was the limit; FreeRADIUS used about 2.1 ms and the agent 0.3 ms CPU per login, so about 450/s fit in 1 CPU), MAB and iPSK about **700 logins/s** (about 0.45 ms CPU per login, limited by round-trip latency). FreeRADIUS used 60–100 MiB of memory under load.
- **Login capacity** counts one pod less than you run, because NAS devices fail over to the other server while a pod restarts. For scale: 10,000 devices that all log in again at once (power cut, controller reboot) are through in under a minute, and with a one-hour `Session-Timeout` they make only about 3 logins/s. Wi-Fi roaming without 802.11r/OKC costs one full EAP-TLS login per roam.
- **Agent memory** holds the policy bundle: about **1.5 MiB per 1,000 endpoints**, plus a second copy while a new one is swapped in. **Bundle rebuild** runs in ICC only after a change (not on every agent poll), parses one YAML file per certificate and holds ICC's Git lock, so UI saves wait for it.
- More pods add login capacity and failure tolerance, not endpoint capacity. A third pod needs a third address on every NAS (`radius.service.loadBalancerIPs`). The CA (step-ca, one pod) only works when certificates are issued or revoked, so it keeps its defaults.

**How the RADIUS numbers were measured** (ICC 0.6.1, December 2026): the `tests/radius_test.py` environment (FreeRADIUS 3.2 with the chart's configuration, the ICC agent, a fake step-ca) on a 4-vCPU cloud VM without CPU limits, driven by `eapol_test` (8 in parallel, RSA 2048 keys) for EAP-TLS and a UDP load generator (up to 256 outstanding requests) for MAB; CPU per login from `/proc` of the FreeRADIUS and agent processes; bundle sizes, parse times and agent memory with synthetic 1,000 / 10,000 / 50,000-endpoint bundles. Watch `icc_radius_logins_total` and the pods' CPU after go-live.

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
