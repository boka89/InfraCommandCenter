# Roadmap

ICC is in **alpha** (current release 0.5.2-alpha). Priorities can change based on feedback, so open an issue to vote or propose. What shipped in each version is in the [changelog](CHANGELOG.md).

## Shipped (0.1 – 0.5 alpha)
- Single image (nginx + Python API), Helm chart and docker-compose
- Git-backed configuration: inventory, sites, planner, changelog, per-user settings
- Sign-in: local users, LDAP / Active Directory, OpenID Connect
- Monitoring: bundled VictoriaMetrics + blackbox exporter, or any Prometheus-compatible backend; optional bundled Grafana
- AI operator: Hermes Agent (chat with folders, Planner task execution, alarm Check & fix), full access by default; approval prompts answered in the chat when auto-approve is off
- Incident priorities (P1/P2/P3), one page per device and service, change numbers
- Integrated docs (Markdown in the config repository, editable in the browser)
- Networks (IPAM) with UniFi controller drift, push and adopt
- Access page: who can use the AI agent and what it can use
- Optional Vaultwarden deployment

## Next
- First-run wizard: create the configuration repository from the example, connect Git, invite the AI
- Roles: viewer / operator / admin (who may start AI runs, who may edit the Planner)
- Inventory discovery as a built-in AI task (subnet scan → pull request against inventory.yaml)
- Pull-request mode for UI and AI changes, as an alternative to direct commits
- Helm chart repository on GitHub Pages, signed images (cosign), SBOM

## Later
- Alert routing (e-mail, chat platforms) from ICC alarms without the AI in the loop
- Backup status as a first-class view (Proxmox Backup Server, restic, Synology)
- Certificate and domain expiry overview
- Multi-cluster Kubernetes views
- Plugin API for vendor-specific panels (UniFi, FortiGate, MikroTik, Synology, QNAP)
