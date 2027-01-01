# Development

ICC has no build step: the web UI is vanilla JavaScript in `app/web/`, the API is Python in `app/api/`. Repository layout:

| Path | Contents |
|---|---|
| `app/api/icc_api.py` | API server (standard library + PyYAML, ldap3), all `ICC_*` settings |
| `app/api/icc_docs.py` | Integrated docs (python-markdown + pymdown-extensions) |
| `app/api/icc_blueprints.py` | Blueprints (files, syntax check) |
| `app/api/icc_ipam.py` | Networks (IPAM) and UniFi controller client |
| `app/api/icc_pki.py` | PKI: step-ca client (provisioner tokens via the openssl CLI), certificate/CSR/CRL parsing |
| `app/api/icc_radius.py`, `icc_radius_policy.py` | RADIUS: configuration model and bundle; the login decision (shared with the agent) |
| `app/api/icc_radius_agent.py` | RADIUS agent, the sidecar of each FreeRADIUS pod |
| `charts/infra-command-center/files/radius/` | FreeRADIUS configuration (EAP-TLS only) and its `run.sh` wrapper, used by Helm and Compose |
| `app/web/` | SPA (`portal.js`, `docs.js`, ...), `app.css`, login page, fonts, icons, vendored Mermaid |
| `docker/` | `entrypoint.sh` and `render_nginx.py` (nginx config from the environment) |
| `example/config/` | Example configuration repository (seed for a local repo) |
| `charts/infra-command-center/` | Helm chart |
| `deploy/compose/` | Docker Compose stack |
| `scripts/hermes_access_sync.py` | Access sync for the agent host ([access.md](access.md)) |
| `scripts/icc_pki_init.sh` | Creates the offline root, the intermediate and step-ca's `ca.json` ([radius-pki.md](radius-pki.md)) |
| `tests/` | Smoke and unit tests, mock OIDC provider |
| `.github/workflows/` | `ci.yml` (tests, image run test, Helm lint), `release.yml` (images and chart) |

## Run from a checkout

Python dependencies (same pins as the Dockerfile and CI):

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install pyyaml==6.0.2 ldap3==2.9.1 markdown==3.11.3 pymdown-extensions==13.1.2
```

Run the API alone (a local config repository seeded from `example/config`):

```bash
ICC_DATA_DIR=/tmp/icc ICC_SEED_DIR=$PWD/example/config ICC_ADMIN_USER=admin ICC_ADMIN_PASSWORD=dev \
  ICC_COOKIE_SECURE=false python3 app/api/icc_api.py      # listens on 127.0.0.1:8090
```

The UI needs nginx in front of it (sessions are checked with `auth_request`). Render the config and run nginx:

```bash
ICC_PORT=8080 ICC_API_PORT=8090 python3 docker/render_nginx.py     # writes /tmp/nginx/nginx.conf
sed -i "s#root /app/web;#root $PWD/app/web;#" /tmp/nginx/nginx.conf
nginx -e /dev/stderr -c /tmp/nginx/nginx.conf -g 'daemon off;'
```

Use the same `ICC_PORT` / `ICC_API_PORT` values for the API and `render_nginx.py`. nginx resolves upstreams with the first `nameserver` of `/etc/resolv.conf`; set `ICC_RESOLVER` to override it. Set `ICC_METRICS_URL` before rendering to proxy a metrics backend. Changes to `app/web/` need only a browser reload; API changes need an API restart.

Or build and run the image:

```bash
docker build -t icc:dev .
docker run -p 8080:8080 -e ICC_ADMIN_USER=admin -e ICC_ADMIN_PASSWORD=dev -e ICC_COOKIE_SECURE=false icc:dev
```

## Checks

Run these before every pull request; CI runs the same:

```bash
node --check app/web/*.js           # JavaScript syntax (or: for f in app/web/*.js; do node --check "$f"; done)
python3 tests/smoke_test.py         # must end with "all checks passed"
python3 tests/run_follow_test.py    # AI run following across restarts
python3 tests/repo_sync_test.py     # background Git sync, local reads, remote down
python3 tests/access_sync_test.py   # hermes_access_sync.py
python3 tests/access_test.py        # roles, AI access, directory view against a real slapd (apt: slapd ldap-utils)
python3 tests/ops_test.py           # alarms, lockout, slow Git remote, health check, backup and restore
python3 tests/ui_test.py            # a real browser through the real nginx config (Playwright, nginx, slapd)
python3 tests/pki_test.py           # PKI against a fake step-ca (needs the openssl CLI)
python3 tests/radius_test.py        # RADIUS; real EAP-TLS logins when freeradius, freeradius-rest and eapoltest are installed
python3 tests/onboard_test.py       # endpoints + onboarding; real SCEP enrollment when step, step-ca and scepclient are on PATH
helm lint charts/infra-command-center
helm template t charts/infra-command-center --set ingress.enabled=true --set ai.deploy.enabled=true \
  --set vaultwarden.enabled=true --set "auth.providers={local,ldap,oidc}" --set auth.oidc.existingSecret=o > /dev/null
```

`tests/smoke_test.py` starts the API against a temporary data directory and covers local sign-in, the OIDC flow against `tests/mock_oidc.py`, the Planner, settings and activity. `node --check` only checks syntax: also click through every page in a browser and watch the console, because errors such as a `const` used before its declaration only appear when a page renders.

## CI and releases

| Workflow | Trigger | Does |
|---|---|---|
| `ci.yml` | push to `main`, pull requests | Python and JS syntax, the tests above, nginx config render + `nginx -t`, image build and run test (sign in, read the inventory, 401 without session), Helm lint and template |
| `release.yml` | push to `main`, tags `v*` | Multi-arch image to `ghcr.io/boka89/infracommandcenter` (`main`, `sha-<commit>`). When `appVersion` in `Chart.yaml` has no tag yet, or a `v*` tag is pushed, it is a release: the image also gets `X.Y.Z-<alpha\|beta>` and the channel tag, the chart goes to `oci://ghcr.io/boka89/charts`, and the GitHub release (which makes the tag) takes its notes from the top section of `CHANGELOG.md` |

A release bumps the version in `Chart.yaml` (`version` + `appVersion`), the `Dockerfile` (`ICC_VERSION`), `app/api/icc_api.py` (`VERSION`), `release.yml`, `deploy/compose/docker-compose.yml`, the README and the install docs, adds a `CHANGELOG.md` section, and is tagged `vX.Y.Z-alpha`.

## Conventions

- Frontend: no frameworks, no build step, no third-party CDNs. The CSP is `script-src 'self'`, so no inline scripts or `onclick` attributes; attach handlers from the `.js` files. Design rules: [design.md](design.md).
- API: standard library first; new dependencies need a good reason and a pin in the Dockerfile and `ci.yml`. All settings are `ICC_*` environment variables; document new ones in [configuration.md](configuration.md).
- New nginx upstreams: proxy with variables and expect FQDNs (the resolver ignores search domains).
- Secrets never go into the config repository, Helm values or examples.
