# Contributing

Thanks for helping. ICC aims to stay small and dependency-light. Setup, layout and the full list of checks are in [docs/development.md](docs/development.md).

- **Frontend**: vanilla JavaScript in `app/web/`, no build step and no frameworks. Design rules are in [docs/design.md](docs/design.md) (no emoji, gradients or third-party CDNs; inline scripts are blocked by the CSP).
- **API**: `app/api/`, standard library + PyYAML, ldap3, python-markdown and pymdown-extensions. Configuration only through `ICC_*` environment variables; document new ones in [docs/configuration.md](docs/configuration.md).
- **Chart**: `charts/infra-command-center/`. Secrets are referenced via `existingSecret`-style values, never placed in values.
- **Docs**: technical documentation lives in `docs/` (index: [docs/index.md](docs/index.md)). Every statement should match the code.

Before opening a pull request, run at least:

```bash
node --check app/web/*.js
python3 tests/smoke_test.py       # must print "all checks passed"
helm lint charts/infra-command-center
```

CI also runs `tests/run_follow_test.py`, `tests/repo_sync_test.py`, `tests/access_sync_test.py`, an nginx config check and a container run test.

Commits: small and focused, imperative subject line. Never commit real inventories, IP plans, hostnames, keys or tokens: this is a public repository. By contributing you agree that your contribution is licensed under Apache-2.0.
