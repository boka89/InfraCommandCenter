# Access page

**Access** (bottom of the menu) shows who can use the AI agent (Hermes) and what the agent can use. You can add
and remove access there.

Every change is a commit to `access.yaml` in the config repo (default `<config path>/access.yaml`, override with
`ICC_ACCESS_FILE`) plus a changelog line. The page's History card lists the commits.

## Who can use the agent

| Channel | Managed on the page | Applied by |
|---|---|---|
| Discord | Discord user IDs allowed to talk to the bot (`people.discord`) | the agent host (`hermes_access_sync.py`), within a minute; the gateway restarts (~10 s) |
| ICC sign-in | extra directory/SSO groups, extra users, and users whose access is removed (`people.icc`) | ICC itself, at sign-in; a removed user's open sessions end at once |

Rules that come from the deployment (`ICC_LDAP_GROUP_DN`, `ICC_OIDC_ALLOWED_GROUPS`, local accounts, the break-glass
admin) are shown for reference and changed in the Helm values / environment.

Everyone who can sign in to ICC can use the agent on the Hermes page and manage the Access page.

Safety rules: the last Discord user cannot be removed (an empty allow-list is never applied), you cannot remove your
own ICC access, and the break-glass admin cannot be removed here.

## What the agent can use

The agent host reports what the agent holds. It reports names and fingerprints only, never secret values:

- Kubernetes contexts (kubeconfig)
- SSH keys and `~/.ssh/config` hosts
- the names of credential variables in the agent's `.env`
- GitHub CLI accounts
- the installed toolsets, with the channels each one is enabled in

**Toolsets** can be switched off and on. This uses `agent.disabledToolsets` in `access.yaml`. The agent host applies
it to `agent.disabled_toolsets` in the agent's `config.yaml` and restarts the gateway. A toolset that is off is gone
from every channel.

**Documented access** covers accounts the host cannot discover, such as a password-vault account or API users of
other systems. These are listed under `agent.systems` in `access.yaml` and edited in Git:

```yaml
agent:
  systems:
    - {name: Password vault, how: own vault account (CLI), scope: all items of that account, where: vault.example.com}
```

## Agent host: hermes_access_sync.py

Run `scripts/hermes_access_sync.py` on the host where Hermes runs. Give it a **dedicated** clone of the config repo:
the script hard-resets that clone to the remote.

```bash
git clone git@github.com:example/infra-config.git ~/.hermes/icc-access/config
cp scripts/hermes_access_sync.py ~/.hermes/icc-access/
python3 ~/.hermes/icc-access/hermes_access_sync.py --repo ~/.hermes/icc-access/config \
  --file icc/access.yaml --dry-run          # shows what would change
```

systemd user units (`~/.config/systemd/user/`):

```ini
# hermes-access-sync.service
[Unit]
Description=Apply ICC access.yaml to Hermes
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 %h/.hermes/icc-access/hermes_access_sync.py --repo %h/.hermes/icc-access/config --file icc/access.yaml --restart "systemctl --user restart hermes-gateway"

# hermes-access-sync.timer
[Unit]
Description=Apply ICC access.yaml to Hermes every minute
[Timer]
OnBootSec=2min
OnUnitActiveSec=60s
[Install]
WantedBy=timers.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now hermes-access-sync.timer
```

The script:

1. sets `DISCORD_ALLOWED_USERS` in `<hermes home>/.env`;
2. sets `agent.disabled_toolsets` in `config.yaml`, editing only that line so comments and order are kept;
3. backs up both files as `*.bak-access`;
4. restarts the gateway only when something changed;
5. commits `access-status.yaml`, next to `access.yaml`, only when its content changed.

The page compares `access.yaml` with `access-status.yaml` to show each change as *waiting for the agent host* or
*applied*.

The script needs Python 3.8+ with PyYAML, `git`, and `ssh-keygen`, plus push access to the config repo.
