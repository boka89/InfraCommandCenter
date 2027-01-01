# Roadmap

ICC is in **beta** (current release 0.8.0-beta). Priorities can change based on feedback, so open an issue to vote or propose. What shipped in each version is in the [changelog](CHANGELOG.md).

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

## Shipped (0.6 beta)
- **Certificate authority** (step-ca, one pod): device certificates from a CSR or a generated key, signing templates, revocation from the GUI, public CRL
- **RADIUS** (FreeRADIUS, two pods with an ICC agent sidecar that keeps working while ICC restarts): **EAP-TLS**, **MAB** and **iPSK**, easy-to-read policy sets, authorization rules and profiles (VLAN, ACL, reauthentication, identity PSK), NAS clients, live login log
- **Self-service onboarding** of BYOD endpoints without an MDM (Apple profile with SCEP, Windows script, Android and Linux guides); endpoints and identity groups under Policy
- One Save button per page, with an unsaved-changes warning

## Shipped (0.7 beta)
- **Roles** (viewer, operator, administrator) and a separate switch for the AI, per person or directory group
- **Access page** with the LDAP / Active Directory status, people and group search, group members, block and unblock
- **Alarms without a browser**: chat webhook, e-mail or the Hermes webhook
- Encrypted backup and restore, private AI chats, keyboard access, phone layout

## Shipped (0.8 beta)
- **Blueprints**: standards and templates for new sites, servers and apps, readable and editable under Design

## Next
- **RADIUS and PKI, next steps** ([radius-pki.md](docs/radius-pki.md)): user certificates, auto-renewal of device certificates, OCSP
- First-run wizard: create the configuration repository from the example, connect Git, invite the AI
- Inventory discovery as a built-in AI task (subnet scan → pull request against inventory.yaml)
- Pull-request mode for UI and AI changes, as an alternative to direct commits
- Helm chart repository on GitHub Pages, signed images (cosign), SBOM

## Later
- Backup status as a first-class view (Proxmox Backup Server, restic, Synology)
- Certificate and domain expiry overview
- Multi-cluster Kubernetes views
- Plugin API for vendor-specific panels (UniFi, FortiGate, MikroTik, Synology, QNAP)
