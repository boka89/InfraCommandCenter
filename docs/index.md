# ICC documentation

Technical documentation for Infra Command Center (ICC) 0.7.1-beta. The product overview is on https://infracc.bokors.net.

## Concepts

| Document | Contents |
|---|---|
| [Architecture](architecture.md) | Components, ports, request flow, Git as the database, where state lives, security boundaries, UI pages |
| [Design system](design.md) | Colours, typography, components and rules of the web UI |

## Setup

| Document | Contents |
|---|---|
| [Install with Docker](install-docker.md) | Docker Compose stack, single container, production checklist |
| [Install on Kubernetes](install-kubernetes.md) | Helm chart, example values, Secrets, chart notes |
| [Configuration](configuration.md) | Every `ICC_*` environment variable, the configuration repository layout and file formats, networks (IPAM) |
| [Sign-in](auth.md) | Local users, LDAP / Active Directory, OpenID Connect |
| [Monitoring](monitoring.md) | Bundled VictoriaMetrics + blackbox exporter + Grafana, or bring your own; metrics ICC reads |
| [AI operator](ai-hermes.md) | Connecting Hermes Agent, what ICC sends to it, approvals, the experimental bundled agent |
| [Access page](access.md) | Who can use the agent and what it can use; `hermes_access_sync.py` on the agent host |
| [Secrets](secrets.md) | Where secrets live, using your own vault, the optional Vaultwarden |
| [RADIUS and PKI](radius-pki.md) | Network access control (optional): certificate authority (step-ca), device certificates and revocation, FreeRADIUS servers with simple policy sets — **EAP-TLS**, **MAB** and **iPSK** — VLAN/ACL authorization profiles, NAS clients, login log, self-service BYOD onboarding |

## Operations

| Document | Contents |
|---|---|
| [Sizing](sizing.md) | Pods, CPU, memory and disk for node monitoring (50–25,000 nodes) and RADIUS (1,000–25,000 endpoints); synthetic measurements and estimates |
| [Operations](operations.md) | Health checks, logs, backup and restore, resources, troubleshooting, uninstall |
| [Upgrading](upgrading.md) | Version pinning, Helm and Compose upgrades, rollback |

## Reference

| Document | Contents |
|---|---|
| [Configuration › Environment variables](configuration.md#environment-variables) | All `ICC_*` variables with defaults |
| [Configuration › Repository](configuration.md#the-configuration-repository) | `icc.yaml`, `structure.yaml`, `inventory.yaml`, `planner.md`, `changelog.md`, `networks.yaml`, `access.yaml`, `settings/`, `docs/` |
| [Example configuration](../example/config) | Annotated example repository (ACME Ltd) used as the seed |
| [Helm values](../charts/infra-command-center/values.yaml) | All chart values with comments |
| [Compose files](../deploy/compose) | `docker-compose.yml`, `.env.example`, `vm-scrape.yml`, `blackbox.yml` |
| [Changelog](../CHANGELOG.md) | Changes per release |
| [Roadmap](../ROADMAP.md) | Planned work |
| [Security policy](../SECURITY.md) | Reporting vulnerabilities, supported versions |

## Development

| Document | Contents |
|---|---|
| [Development](development.md) | Running ICC from a checkout, tests, CI, release process |
| [Contributing](../CONTRIBUTING.md) | Rules for pull requests |
