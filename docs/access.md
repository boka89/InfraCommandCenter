# Access page

**Access** (bottom of the menu, administrators only) shows who can use ICC and the AI agent (Hermes), and what the
agent can use. You can give and take access there.

One Save is one commit to `access.yaml` in the config repo (default `<config path>/access.yaml`, override with
`ICC_ACCESS_FILE`) plus a changelog line. The History tab lists the commits.

![Access page: people, groups, roles and AI access](img/access.png)

## Roles

| Role | Can do |
|---|---|
| Viewer | read every page; own settings and picture |
| Operator | also edit the Planner and docs, adopt networks |
| Administrator | everything: policy, certificates, endpoints, access, backup |

**AI access** is a separate switch. The agent has full access to the infrastructure, so AI access needs the role
Operator or Administrator. Without it the Hermes page, *Execute* and *Check & fix* are not available. The server checks
the role on every request; hiding buttons is only for convenience.

## People & roles

Rules give a role and AI access to a person or a group (LDAP / Active Directory group, or the group name from single
sign-on). The order is:

1. blocked: no sign-in, open sessions end at once;
2. the person's own rule;
3. the strongest role of all matching groups; AI access when any of them has it;
4. *Everyone else*.

A change counts at once, also for people who are signed in. A new `access.yaml` has no rules and *Everyone else* is
Administrator with AI access. Add your admin group first, then lower it.

A person or group with a rule may sign in even when they are not in `ICC_LDAP_GROUP_DN` or `ICC_OIDC_ALLOWED_GROUPS`.

The People list shows everyone who has signed in, their groups and what the rules give them. The switch there adds a
rule for that person. ICC refreshes the groups of LDAP users every 5 minutes when it has a service account, otherwise
at each sign-in.

```yaml
people:
  icc:
    default: {role: viewer, ai: false}
    rules:
      - {type: group, name: "CN=IT,OU=Groups,DC=example,DC=com", role: admin, ai: true}
      - {type: user, name: jdoe, role: operator, ai: false}
    blocked: [former.colleague]
```

Safety rules: you cannot save a change that takes away your own administrator role, the break-glass administrator
(`ICC_ADMIN_USER`) always has full access, and the last Discord user cannot be removed (an empty allow-list is never
applied).

## Directory

The state of every LDAP server (reachable, TLS, certificate expiry, service account), the sign-in settings, and the
members of the groups ICC uses. Searching people and groups needs a read-only service account: `ICC_LDAP_BIND_DN` and
`ICC_LDAP_BIND_PASSWORD` (chart: `auth.ldap.bindDN`, `auth.ldap.existingSecret`). In Active Directory mode it is
optional and only used for this page and the group refresh. The password is never sent to the browser.

## Discord

Discord user IDs allowed to talk to the bot (`people.discord`). The agent host applies them within a minute
(`hermes_access_sync.py`); the gateway restarts (about 10 s).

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
