# Install with Docker

```bash
git clone https://github.com/boka89/InfraCommandCenter
cd InfraCommandCenter/deploy/compose
cp .env.example .env      # at least ICC_ADMIN_PASSWORD
docker compose up -d
```

Open `http://<host>:8080/` and sign in as `admin`. The stack is ICC, VictoriaMetrics and the blackbox exporter. Add `--profile vaultwarden` to also run Vaultwarden (published on `VAULTWARDEN_PORT`, default 8222).

| File | Purpose |
|---|---|
| `docker-compose.yml` | Services `icc`, `victoriametrics`, `blackbox`, `vaultwarden` (profile); volumes `icc-data`, `vm-data`, `vw-data` |
| `.env` (from `.env.example`) | `ICC_*` settings ([configuration.md](configuration.md)), plus `ICC_TAG` (image tag, default the release of the checkout), `ICC_HTTP_PORT` (published port, default 8080) and the Vaultwarden settings |
| `vm-scrape.yml` | Scrape config of the bundled VictoriaMetrics: add your exporters here |
| `blackbox.yml` | blackbox exporter modules `http`, `tcp`, `icmp` |

## Optional: certificate authority and RADIUS (EAP-TLS, MAB, iPSK)

Network access control is off by default. To run ICC's own certificate authority (step-ca) and the two RADIUS servers, create the PKI once with `scripts/icc_pki_init.sh`, then start the stack with the profiles:

```bash
docker compose --profile pki --profile radius up -d
```

The settings (`ICC_PKI_*`, `ICC_RADIUS_AGENT_TOKEN`, `ICC_RADIUS_SERVER_NAME`) and the switch / access-point side are in [radius-pki.md](radius-pki.md#2b-docker-compose).

## Production checklist

- Put a TLS reverse proxy (Caddy, Traefik, nginx) in front, set `ICC_PUBLIC_URL=https://...`, and remove `ICC_COOKIE_SECURE=false`.
- Point `ICC_CONFIG_REPO` at your repository and give ICC a deploy key (`ICC_GIT_SSH_KEY` + `ICC_GIT_KNOWN_HOSTS`).
- Back up the `icc-data` volume (chats, job history, audit log). Configuration is already in Git. See [operations.md](operations.md#backup-and-restore).
- Pin `ICC_TAG` to a release and follow [upgrading.md](upgrading.md) for updates.
- Only the web port (8080) should be published. 8081 (probe targets) stays on the compose network.

## Single container (no bundled monitoring)

```bash
docker run -d --name icc -p 8080:8080 -v icc-data:/data \
  -e ICC_ADMIN_USER=admin -e ICC_ADMIN_PASSWORD=change-me -e ICC_COOKIE_SECURE=false \
  -e ICC_METRICS_URL=http://prometheus.lan:9090 \
  ghcr.io/boka89/infracommandcenter:0.7.0-beta
```

Without bundled monitoring, `ICC_METRICS_URL` must be reachable from the container and resolvable by nginx (set `ICC_RESOLVER` if the container's DNS cannot resolve it).

Next: [configuration](configuration.md) · [sign-in](auth.md) · [monitoring](monitoring.md) · [AI operator](ai-hermes.md) · [operations](operations.md)
