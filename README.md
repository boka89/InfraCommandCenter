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

How many pods, how much CPU, memory and disk to give the monitoring backend (50 to 25,000 nodes) and the RADIUS servers (1,000 to 25,000 endpoints): see [Sizing](docs/sizing.md). The figures come from synthetic measurements and estimates, not from tests on real networks.

## Documentation

Start at the [documentation index](docs/index.md).

| Area | Documents |
|---|---|
| Concepts | [Architecture](docs/architecture.md) · [Design system](docs/design.md) |
| Setup | [Install with Docker](docs/install-docker.md) · [Install on Kubernetes](docs/install-kubernetes.md) · [Configuration](docs/configuration.md) · [Sign-in: local, LDAP/AD, OIDC](docs/auth.md) · [Monitoring](docs/monitoring.md) · [AI operator: Hermes Agent](docs/ai-hermes.md) · [Access page](docs/access.md) · [Secrets and Vaultwarden](docs/secrets.md) · [RADIUS and PKI: EAP-TLS, MAB, iPSK](docs/radius-pki.md) |
| Operations | [Sizing](docs/sizing.md) · [Operations: health, backup, logs, troubleshooting](docs/operations.md) · [Upgrading](docs/upgrading.md) |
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
