#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Infra Command Center (ICC) API — served under /papi/ behind nginx in the same container.

* Sign-in: local users (PBKDF2 hashes), LDAP / Active Directory, OpenID Connect -> signed cookie
* Config = a Git repository (inventory, site structure, planner, changelog, settings). Every
  edit made in the UI is a commit. Without a remote repo ICC keeps a local repo on its volume.
* Inventory / probe targets are generated from the repo at runtime (no database).
* AI operator: Hermes Agent (API server). ICC starts runs (chat, Planner tasks, alarm fixes),
  relays their events, and by default auto-approves tool approvals (AI-first, full access).

Everything is configured with ICC_* environment variables, see docs/configuration.md.
No third-party dependencies except PyYAML (+ ldap3 when LDAP is enabled).
"""
import copy, base64, getpass, hashlib, hmac, json, os, re, secrets, shutil, ssl, subprocess, sys, threading, time, uuid
import urllib.error, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import yaml

import icc_access
import icc_alerts
import icc_backup
import icc_blueprints
import icc_docs
import icc_ipam
import icc_ldap
import icc_onboard
import icc_pki
import icc_radius
import icc_radius_policy
import icc_tls

icc_tls.install()

VERSION = os.environ.get("ICC_VERSION", "0.8.1-beta")
E = os.environ.get


def flag(name, default=False):
    v = E(name)
    return default if v is None or v == "" else v.strip().lower() in ("1", "true", "yes", "on")


PORT = int(E("ICC_API_PORT", "8090")) if E("ICC_API_PORT", "8090").isdigit() else 8090
DATA = E("ICC_DATA_DIR", "/data")
PUBLIC_URL = E("ICC_PUBLIC_URL", "").rstrip("/")
SESSION_SECRET = (E("ICC_SESSION_SECRET") or "").encode()
SESSION_TTL = int(E("ICC_SESSION_TTL", str(12 * 3600)))
COOKIE = "icc_s"
COOKIE_SECURE = flag("ICC_COOKIE_SECURE", True)

# ---- config repository
REPO = E("ICC_CONFIG_REPO", "")                      # empty = local-only repo on the data volume
BRANCH = E("ICC_CONFIG_BRANCH", "main")
CPATH = E("ICC_CONFIG_PATH", "").strip("/")          # sub-directory of the repo that holds the ICC config
SEED_DIR = E("ICC_SEED_DIR", "/app/example/config")   # copied into a new local repo
GIT_EMAIL = E("ICC_GIT_EMAIL", "icc@localhost")       # author e-mail of commits made in the UI
AGENT_EMAIL = E("ICC_AGENT_GIT_EMAIL", "")            # author e-mail the AI agent commits with (activity attribution)
GIT_WEB = E("ICC_GIT_WEB", "")                        # e.g. https://github.com/acme/infra (auto-derived for GitHub/GitLab/Gitea URLs)

# ---- auth
PROVIDERS = [p.strip() for p in E("ICC_AUTH_PROVIDERS", "local").lower().split(",") if p.strip()]
USERS_FILE = E("ICC_USERS_FILE", "/etc/icc/users.yaml")
OIDC_ISSUER = E("ICC_OIDC_ISSUER", "").rstrip("/")
OIDC_CLIENT = E("ICC_OIDC_CLIENT_ID", "")
OIDC_SECRET = E("ICC_OIDC_CLIENT_SECRET", "")
OIDC_SCOPES = E("ICC_OIDC_SCOPES", "openid profile email")
OIDC_USER_CLAIM = E("ICC_OIDC_USER_CLAIM", "preferred_username")
OIDC_GROUPS_CLAIM = E("ICC_OIDC_GROUPS_CLAIM", "groups")
OIDC_GROUPS = [g.strip() for g in E("ICC_OIDC_ALLOWED_GROUPS", "").split(",") if g.strip()]
OIDC_LABEL = E("ICC_OIDC_LABEL", "Sign in with SSO")

# ---- AI (Hermes Agent API server) + notifications
HERMES = E("ICC_HERMES_URL", "").rstrip("/")
HERMES_KEY = E("ICC_HERMES_API_KEY", "")
AUTO_APPROVE = flag("ICC_HERMES_AUTO_APPROVE", True)
NOTIFY_URL = E("ICC_NOTIFY_URL", "")                  # Hermes webhook route (deliver-only), HMAC signed
NOTIFY_SECRET = E("ICC_NOTIFY_SECRET", "")
METRICS_URL = E("ICC_METRICS_URL", "")                # only reported as a feature flag; nginx does the proxying
DOCS_URL = E("ICC_DOCS_URL", "").rstrip("/")           # optional external MkDocs site (legacy search)
DOCS_DIR = E("ICC_DOCS_DIR", "").strip("/")            # integrated docs: Markdown in the config repo (default <config path>/docs)
BLUEPRINTS_DIR = E("ICC_BLUEPRINTS_DIR", "").strip("/")  # blueprints: text files in the config repo (default <config path>/blueprints)
GRAFANA_URL = E("ICC_GRAFANA_URL", "").rstrip("/")

REPO_DIR = os.path.join(DATA, "repo")
KEY_FILE = os.path.join(DATA, ".git_key")
KNOWN_HOSTS = os.path.join(DATA, ".known_hosts")
JOBS_FILE = os.path.join(DATA, "jobs.json")
AUDIT_FILE = os.path.join(DATA, "audit.jsonl")       # sign-in accounting: personal data stays on the volume, not in Git
CHAT_ROOT = os.path.join(DATA, "chats")
audit_lock = threading.Lock()
git_lock = threading.RLock()      # the working tree; held only for local file/Git work, never while waiting for the network


class GitWrite:
    """`with git_write:` around a whole write (pull, edit, commit, push). Writers queue on their own lock; the working
    tree lock is given back while Git talks to the remote (offline()), so a slow remote never blocks readers."""

    def __init__(self):
        self.lock, self.owner = threading.RLock(), None

    def __enter__(self):
        self.lock.acquire()
        self.owner = threading.get_ident()
        self.depth = getattr(self, "depth", 0) + 1
        git_lock.acquire()

    def __exit__(self, *exc):
        git_lock.release()
        self.depth -= 1
        if not self.depth:
            self.owner = None
        self.lock.release()

    def network(self, fn):
        """run fn() without the tree lock when this thread is the writer"""
        if self.owner != threading.get_ident():
            return fn()
        saved = git_lock._release_save()  # what threading.Condition does: drops every recursion level at once
        try:
            return fn()
        finally:
            git_lock._acquire_restore(saved)


git_write = GitWrite()
_stuck_since = [0.0]


def repo_stuck_s():
    """how long the working tree lock has been unavailable (0 = free). Local Git work takes milliseconds."""
    if git_lock.acquire(timeout=2):
        git_lock.release()
        _stuck_since[0] = 0.0
        return 0.0
    _stuck_since[0] = _stuck_since[0] or time.time()
    return time.time() - _stuck_since[0]


jobs_lock = threading.Condition()
chat_lock = threading.RLock()
JOBS = {}
FAILS = {}
STATUS_RE = ("backlog", "next", "doing", "waiting", "done")
TERMINAL = {"completed", "failed", "cancelled", "interrupted"}


def log(*a):
    print(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), *a, flush=True)


# per-file overrides (repo-relative paths) for repositories that keep these files elsewhere
FILE_OVERRIDES = {"icc.yaml": E("ICC_INSTANCE_FILE", ""), "inventory.yaml": E("ICC_INVENTORY_FILE", ""), "structure.yaml": E("ICC_STRUCTURE_FILE", ""),
                  "planner.md": E("ICC_PLANNER_FILE", ""), "changelog.md": E("ICC_CHANGELOG_FILE", ""),
                  "networks.yaml": E("ICC_NETWORKS_FILE", ""), "access.yaml": E("ICC_ACCESS_FILE", ""),
                  "access-status.yaml": E("ICC_ACCESS_STATUS_FILE", ""), "radius.yaml": E("ICC_RADIUS_FILE", ""),
                  "radius-devices.yaml": E("ICC_RADIUS_DEVICES_FILE", ""), "endpoints.yaml": E("ICC_ENDPOINTS_FILE", ""),
                  "netgroups.yaml": E("ICC_NETGROUPS_FILE", ""), "cert-templates.yaml": E("ICC_CERT_TEMPLATES_FILE", "")}
SETTINGS_DIR = E("ICC_SETTINGS_DIR", "").strip("/")
ICONS_DIR = E("ICC_ICONS_DIR", "").strip("/")   # extra service icons in the config repo (default: <config path>/icons)
ICON_TYPES = {".svg": "image/svg+xml", ".png": "image/png", ".webp": "image/webp", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".ico": "image/x-icon"}


def rp(name):
    """repo-relative path of a config file"""
    if FILE_OVERRIDES.get(name):
        return FILE_OVERRIDES[name].strip("/")
    if SETTINGS_DIR and (name == "settings" or name.startswith("settings/")):
        return SETTINGS_DIR + name[len("settings"):]
    return f"{CPATH}/{name}" if CPATH else name


def resolve_link(href, rel_to):
    """relative Markdown link in a repo file -> web URL of the target (absolute links unchanged)"""
    if not href or re.match(r"^[a-z]+:", href) or href.startswith("#"):
        return href
    path = os.path.normpath(os.path.join(os.path.dirname(rp(rel_to)), href.split("#")[0])).lstrip("./")
    return web_url(path) + (("#" + href.split("#", 1)[1]) if "#" in href else "") if git_web() else href


def fp(name):
    return os.path.join(REPO_DIR, rp(name))


def docs():
    return icc_docs.Docs(REPO_DIR, DOCS_DIR or rp("docs"))


def blueprints():
    return icc_blueprints.Blueprints(REPO_DIR, BLUEPRINTS_DIR or rp("blueprints"))


def docs_head():
    return _git("log", "-1", "--format=%H", "--", docs().rel, check=False).strip() or "none"


def sanitize_html(h):
    """docs come from Git (trusted authors), still drop active content; the CSP blocks inline scripts anyway"""
    h = re.sub(r"<(script|iframe|object|embed)\b.*?</\1\s*>|<(script|iframe|object|embed)\b[^>]*>", "", h, flags=re.S | re.I)
    h = re.sub(r"<[a-zA-Z][^>]*>", lambda m: re.sub(r"\son[a-z]+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", "", m.group(0), flags=re.I), h)
    return re.sub(r"(href|src)\s*=\s*([\"'])\s*javascript:[^\"']*\2", r'\1="#"', h, flags=re.I)


def git_web():
    if GIT_WEB:
        return GIT_WEB.rstrip("/")
    m = re.match(r"^(?:git@|ssh://git@)([^:/]+)[:/](.+?)(?:\.git)?/?$", REPO) or re.match(r"^https?://(?:[^@/]+@)?([^/]+)/(.+?)(?:\.git)?/?$", REPO)
    return f"https://{m.group(1)}/{m.group(2)}" if m else ""


def web_url(path, tree=False):
    w = git_web()
    return f"{w}/{'tree' if tree else 'blob'}/{BRANCH}/{path}" if w else ""


def commit_url(sha):
    w = git_web()
    return f"{w}/commit/{sha}" if w else ""


# ------------------------------------------------------------------ instance settings (icc.yaml)
_cfg_cache = {}


def load_yaml(name, default=None):
    try:
        with open(fp(name), encoding="utf-8") as f:
            return yaml.safe_load(f) or (default if default is not None else {})
    except FileNotFoundError:
        return default if default is not None else {}


def icc_cfg():
    head = _git("rev-parse", "HEAD", check=False).strip()
    if _cfg_cache.get("head") != head:
        _cfg_cache.update(head=head, cfg=load_yaml("icc.yaml"))
    return _cfg_cache["cfg"]


def assistant_name():
    return ((icc_cfg().get("assistant") or {}).get("name") or "Hermes").strip()


def instance_name():
    return ((icc_cfg().get("instance") or {}).get("name") or "Infra Command Center").strip()


# ------------------------------------------------------------------ sessions
def _sig(b):
    return hmac.new(SESSION_SECRET, b, hashlib.sha256).hexdigest()


def sign(obj):
    body = base64.urlsafe_b64encode(json.dumps(obj).encode())
    return body.decode() + "." + _sig(body)


def unsign(v):
    if not v or "." not in v:
        return None
    body, sig = v.rsplit(".", 1)
    if not hmac.compare_digest(sig, _sig(body.encode())):
        return None
    try:
        o = json.loads(base64.urlsafe_b64decode(body))
    except ValueError:
        return None
    return o if o.get("e", 0) > time.time() else None


def make_session(user, name, via):
    return sign({"u": user, "n": name, "v": via, "e": int(time.time()) + SESSION_TTL})


def cookies(header):
    out = {}
    for part in (header or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k:
            out[k] = v
    return out


def set_cookie(name, value, max_age, path="/"):
    return f"{name}={value}; Path={path}; Max-Age={max_age}; HttpOnly; SameSite=Lax" + ("; Secure" if COOKIE_SECURE else "")


# ------------------------------------------------------------------ local users
def hash_password(pw, iterations=310000):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def check_password(pw, stored):
    try:
        algo, it, salt, dk = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), base64.b64decode(salt), int(it))
        return hmac.compare_digest(calc, base64.b64decode(dk))
    except Exception:
        return False


_BOOT_HASH = []


def local_users():
    """users.yaml (Secret / file mount, never Git): {users: [{login, name, password_hash, disabled}]}
    plus an optional bootstrap admin from ICC_ADMIN_USER + ICC_ADMIN_PASSWORD(_HASH)."""
    users = {}
    try:
        with open(USERS_FILE, encoding="utf-8") as f:
            for u in (yaml.safe_load(f) or {}).get("users") or []:
                if u.get("login") and u.get("password_hash") and not u.get("disabled"):
                    users[str(u["login"]).lower()] = u
    except FileNotFoundError:
        pass
    adm = (E("ICC_ADMIN_USER") or "").lower()
    if adm and adm not in users:
        h = E("ICC_ADMIN_PASSWORD_HASH") or (_BOOT_HASH[0] if _BOOT_HASH else "")
        if h:
            users[adm] = {"login": adm, "name": E("ICC_ADMIN_NAME", "Administrator"), "password_hash": h}
    return users


def local_login(user, password):
    u = local_users().get(user.lower())
    if not u:
        hashlib.pbkdf2_hmac("sha256", b"x", b"y" * 16, 100000)  # similar timing for unknown users
        return None, "unknown"
    return (str(u.get("name") or u["login"]), None) if check_password(password, u["password_hash"]) else (None, "invalid")


# ------------------------------------------------------------------ sign-in lockout
FAIL_WINDOW = 300
FAIL_LIMITS = (("ip+user", 5), ("ip", 30), ("user", 50))   # failures in 5 minutes: one person's typos never lock out the office
fails_lock = threading.Lock()


def _fail_keys(ip, user):
    return {"ip+user": f"{ip}|{user}", "ip": ip, "user": f"|{user}"}


def locked_out(ip, user):
    now, keys = time.time(), _fail_keys(ip, user)
    with fails_lock:
        for k in [k for k, v in FAILS.items() if v[-1] < now - FAIL_WINDOW]:
            del FAILS[k]
        return any(sum(t > now - FAIL_WINDOW for t in FAILS.get(keys[k], [])) >= n for k, n in FAIL_LIMITS)


def failed_signin(ip, user):
    with fails_lock:
        for k in _fail_keys(ip, user).values():
            FAILS.setdefault(k, []).append(time.time())
            del FAILS[k][:-60]


# ------------------------------------------------------------------ OpenID Connect (authorization code + PKCE)
_oidc_meta = {}


def oidc_meta():
    if not _oidc_meta.get("m") or time.time() - _oidc_meta.get("t", 0) > 3600:
        with urllib.request.urlopen(OIDC_ISSUER + "/.well-known/openid-configuration", timeout=10) as r:
            _oidc_meta.update(m=json.loads(r.read()), t=time.time())
    return _oidc_meta["m"]


def redirect_uri(handler):
    base = PUBLIC_URL or f"{handler.headers.get('X-Forwarded-Proto', 'https')}://{handler.headers.get('Host')}"
    return base + "/papi/oidc/callback"


def b64url(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def jwt_claims(tok):
    try:
        p = tok.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
    except Exception:
        return {}


def oidc_finish(handler, code, st):
    """Exchange the code. The ID token comes straight from the token endpoint over TLS, so per OIDC Core
    3.1.3.7 TLS server validation stands in for the signature check; iss/aud/exp/nonce are checked."""
    m = oidc_meta()
    data = urllib.parse.urlencode({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(handler),
                                   "client_id": OIDC_CLIENT, "client_secret": OIDC_SECRET, "code_verifier": st["v"]}).encode()
    req = urllib.request.Request(m["token_endpoint"], data=data, headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        tok = json.loads(r.read())
    claims = jwt_claims(tok.get("id_token", ""))
    aud = claims.get("aud")
    if claims.get("iss", "").rstrip("/") != OIDC_ISSUER or (OIDC_CLIENT not in (aud if isinstance(aud, list) else [aud])) \
            or claims.get("exp", 0) < time.time() or claims.get("nonce") != st["n"]:
        raise PermissionError("ID token rejected (issuer, audience, expiry or nonce)")
    if m.get("userinfo_endpoint") and tok.get("access_token"):
        try:
            ureq = urllib.request.Request(m["userinfo_endpoint"], headers={"Authorization": f"Bearer {tok['access_token']}"})
            with urllib.request.urlopen(ureq, timeout=10) as r:
                ui = json.loads(r.read())
            if ui.get("sub") == claims.get("sub"):
                claims = {**claims, **ui}
        except Exception as ex:
            log("oidc userinfo", ex)
    groups = claims.get(OIDC_GROUPS_CLAIM) or []
    if isinstance(groups, str):
        groups = [groups]
    login = str(claims.get(OIDC_USER_CLAIM) or claims.get("email") or claims.get("sub") or "").lower()
    login = re.sub(r"[^a-z0-9._@-]", "_", login)[:64]
    if not login:
        raise PermissionError("no user name claim")
    groups = [str(g) for g in groups]
    rules = access_rules()["rules"]
    extra = {icc_access.norm(x["name"]) for x in rules if x["type"] == "group"}
    if OIDC_GROUPS and not set(groups) & set(OIDC_GROUPS) and not {icc_access.norm(g) for g in groups} & extra \
            and login not in {x["name"] for x in rules if x["type"] == "user"}:
        raise PermissionError("not in an allowed group")
    name = str(claims.get("name") or login)
    icc_access.remember(login, name, "oidc", groups, mail=str(claims.get("email") or ""))
    if access_of({"u": login, "v": "oidc"})["role"] == "none":
        raise PermissionError("you have no access to ICC (Access page)")
    return login, name


# ------------------------------------------------------------------ Git
def _key_perms():
    """ssh refuses a group/world-readable key. A volume remount with fsGroup can re-apply 0660, so fix it on every use."""
    try:
        if os.stat(KEY_FILE).st_mode & 0o077:
            os.chmod(KEY_FILE, 0o600)
            log("git key permissions reset to 0600")
    except FileNotFoundError:
        pass


GIT_TIMEOUT = max(3, int(E("ICC_GIT_TIMEOUT", "10") or 10))   # seconds the Git server has to answer


def _git(*args, check=True, cwd=None, timeout=120):
    _key_perms()
    ssh = f"ssh -i {KEY_FILE} -o ConnectTimeout={GIT_TIMEOUT} -o ServerAliveInterval=10 -o ServerAliveCountMax=3 -o IdentitiesOnly=yes -o UserKnownHostsFile={KNOWN_HOSTS} -o StrictHostKeyChecking=" \
          + ("yes" if os.path.exists(KNOWN_HOSTS) and os.path.getsize(KNOWN_HOSTS) else "accept-new")
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", **({"GIT_SSH_COMMAND": ssh} if os.path.exists(KEY_FILE) else {}))
    try:
        r = subprocess.run(["git", "-C", cwd or REPO_DIR, *args], capture_output=True, text=True, env=env, timeout=timeout)
    except subprocess.TimeoutExpired:  # its text holds the whole command line
        if check:
            raise RuntimeError(f"The Git server does not answer (git {args[0]}, {timeout} s).") from None
        log(f"git {args[0]}: no answer within {timeout} s")
        return ""
    if check and r.returncode:
        raise RuntimeError(f"git {args[0]}: {r.stderr.strip()[-300:]}")
    return r.stdout


def remote_url():
    tok = E("ICC_GIT_TOKEN", "")
    if tok and REPO.startswith("https://"):
        return "https://" + urllib.parse.quote(E("ICC_GIT_USER", "x-access-token"), safe="") + ":" + urllib.parse.quote(tok, safe="") + "@" + REPO[8:]
    return REPO


_last_fetch = [0.0]
SYNC_S = max(5, int(E("ICC_GIT_SYNC_S", "15") or 15))   # background pull interval
fetch_lock = threading.Lock()                           # one git fetch at a time (lock order: git_write -> git_lock -> fetch_lock)
SYNC = {"ok": None, "at": 0.0, "error": "", "head": ""}  # last background sync, shown by /papi/health


def _fetch():
    with fetch_lock:
        _git("remote", "set-url", "origin", remote_url())
        # a cheap question first: a server that is gone is noticed after GIT_TIMEOUT seconds, however large a fetch may get
        head = _git("ls-remote", "origin", f"refs/heads/{BRANCH}", timeout=GIT_TIMEOUT).split()[:1]
        if head and head == _git("rev-parse", "-q", "--verify", f"refs/remotes/origin/{BRANCH}", check=False).split()[:1]:
            return
        _git("fetch", "-q", "origin", f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}")


def repo_watcher():
    """keep the local clone current in the background; requests read the local copy and never wait for the network"""
    while True:
        time.sleep(SYNC_S)
        if not REPO or not os.path.isdir(os.path.join(REPO_DIR, ".git")):
            continue
        try:
            _fetch()
            with git_write:  # never in the middle of a write; only a local reset, so readers barely wait
                remote = _git("rev-parse", f"refs/remotes/origin/{BRANCH}").strip()
                if remote != _git("rev-parse", "HEAD", check=False).strip():
                    _git("reset", "-q", "--hard", remote)  # same as before: the remote wins (a write that lost a push race was reported as failed)
                _last_fetch[0] = time.time()
            if SYNC["ok"] is False:
                log("config repo sync recovered")
            SYNC.update(ok=True, at=time.time(), error="", head=remote[:12])
        except Exception as ex:  # noqa: BLE001  network down: keep serving the local copy
            if SYNC["ok"] is not False:
                log("config repo sync failed (serving the local copy):", str(ex)[:200])
            SYNC.update(ok=False, error=str(ex)[:300])


def repo_sync(force=False):
    if not os.path.isdir(os.path.join(REPO_DIR, ".git")):
        os.makedirs(REPO_DIR, exist_ok=True)
        _git("init", "-q", "-b", BRANCH)
        _git("config", "user.name", "ICC")
        _git("config", "user.email", GIT_EMAIL)
        if REPO:
            _git("remote", "add", "origin", remote_url())
            force = True
        else:  # local-only: seed with the example config
            dst = os.path.join(REPO_DIR, CPATH) if CPATH else REPO_DIR
            shutil.copytree(SEED_DIR, dst, dirs_exist_ok=True)
            _git("add", "-A")
            _git("-c", "user.name=ICC", "-c", f"user.email={GIT_EMAIL}", "commit", "-q", "-m", "Initial ICC configuration (example)")
            log("local config repo created from", SEED_DIR)
    # reads: local copy only (repo_watcher pulls in the background). Writes (force=True) pull first so they
    # build on the latest commit; they hold git_write, so the watcher never resets under them.
    if REPO and (force or not _git("rev-parse", "-q", "--verify", "HEAD", check=False).strip()):
        git_write.network(_fetch)
        _git("reset", "-q", "--hard", f"refs/remotes/origin/{BRANCH}")
        _last_fetch[0] = time.time()


def commit_push(sess, message, paths):
    """commit paths as '<name> via ICC' and push; -> True when the remote has the commit (or there is no remote)."""
    _git("add", "-A", "--", *paths)
    if not _git("status", "--porcelain", "--", *paths).strip():
        return True
    _git("-c", f"user.name={sess['n']} via ICC", "-c", f"user.email={GIT_EMAIL}", "commit", "-q", "-m", message)
    if not REPO:
        return True
    head = _git("rev-parse", "HEAD").strip()

    def publish():
        out = _git("push", "-q", "origin", f"{head}:refs/heads/{BRANCH}", check=False, timeout=3 * GIT_TIMEOUT)
        return out, _git("ls-remote", "origin", f"refs/heads/{BRANCH}", check=False, timeout=GIT_TIMEOUT).split()[:1] == [head]
    push, ok = git_write.network(publish)
    if not ok:
        log("push failed / race", push)
        _git("reset", "-q", "--hard", f"refs/remotes/origin/{BRANCH}", check=False)  # readers must not keep seeing a change that was refused
        _last_fetch[0] = 0
    return ok


# ------------------------------------------------------------------ inventory.json + probe targets
_inv_cache = {}


def inventory():
    head = _git("rev-parse", "HEAD", check=False).strip()
    if _inv_cache.get("head") == head:
        return _inv_cache["inv"]
    inv = {"regions": [], "sites": [], "types": {}, "typeOrder": [], "categories": [], "nodes": [], "services": []}
    inv.update(load_yaml("structure.yaml"))
    inv.update(load_yaml("inventory.yaml"))
    for k in ("nodes", "services", "categories", "sites", "regions"):
        inv[k] = inv.get(k) or []
    cats = list(inv["categories"])
    for s in inv["services"]:  # services may use a category that is not declared
        if s.get("category") and s["category"] not in cats:
            cats.append(s["category"])
    inv["categories"] = cats
    cfg = icc_cfg()
    inv["icc"] = {
        "version": VERSION,
        "instance": {"name": instance_name(), "subtitle": "Infra Command Center", **(cfg.get("instance") or {})},
        "assistant": {"name": assistant_name()},
        "links": cfg.get("links") or {},
        "kubernetes": cfg.get("kubernetes") or {},
        "capacity": cfg.get("capacity") or {},
        "docs": {"url": DOCS_URL or (cfg.get("links") or {}).get("docs", ""), "sections": (cfg.get("docs") or {}).get("sections") or [],
                 "integrated": docs().enabled(), "path": docs().rel, "url_web": web_url(docs().rel, tree=True)},
        "grafana": GRAFANA_URL or (cfg.get("links") or {}).get("grafana", ""),
        "features": {"metrics": bool(METRICS_URL), "hermes": bool(HERMES), "docsSearch": bool(DOCS_URL), "docs": docs().enabled(), "auth": PROVIDERS,
                     "pki": icc_pki.enabled(), "radius": icc_radius.enabled(), "endpoints": icc_pki.enabled()},
        "repo": {"web": git_web(), "branch": BRANCH, "path": CPATH, "remote": bool(REPO),
                 "files": {n: {"path": rp(n), "url": web_url(rp(n))} for n in ("icc.yaml", "inventory.yaml", "structure.yaml", "planner.md", "changelog.md")},
                 "settings": rp("settings")},
    }
    _inv_cache.update(head=head, inv=inv)
    return inv


def probes():
    """Blackbox targets (Prometheus http_sd format). probe: http (uses url) | icmp (ip) | tcp:<port> (ip) | none.
    Services default to http when they have a url; nodes default to none."""
    inv = inventory()
    out = []
    for kind, items in (("node", inv["nodes"]), ("service", inv["services"])):
        for x in items:
            p = x.get("probe") or ("http" if x.get("url") and kind == "service" else "none")
            mod = tgt = ""
            if p == "http" and x.get("url"):
                mod, tgt = "http", x["url"]
            elif p == "icmp" and x.get("ip"):
                mod, tgt = "icmp", x["ip"]
            elif str(p).startswith("tcp:") and x.get("ip"):
                mod, tgt = "tcp", f"{x['ip']}:{str(p)[4:]}"
            if mod:
                out.append({"targets": [tgt], "labels": {"module": mod, "probe_id": x.get("id", ""), "probe_kind": kind, "site": x.get("site") or ""}})
    return out


def proxmox_targets():
    """Every Proxmox node of the inventory (pve: node/<NAME> with an ip) as its own pve-exporter target (Prometheus http_sd
    format). Each one is asked separately, so a node that is gone never hides the others."""
    return [{"targets": [str(n["ip"])], "labels": {"pve_node": n["pve"], "site": n.get("site") or ""}}
            for n in inventory()["nodes"] if str(n.get("pve") or "").startswith("node/") and n.get("ip") and n.get("expect") != "stopped"]


# ------------------------------------------------------------------ changelog.md
CL_RE = re.compile(r"^- \*\*(.+?)\*\*\s*[—–-]\s*`(\d{4}-\d\d-\d\d[ T]\d\d:\d\d(?::\d\d)?Z?)`\s*[—–-]\s*(.*)$")


def read_changelog():
    try:
        with open(fp("changelog.md"), encoding="utf-8") as f:
            lines = f.read().split("\n")
    except FileNotFoundError:
        return []
    out = []
    for line in lines:
        m = CL_RE.match(line.strip())
        if not m:
            continue
        summary, href = m.group(3).strip(), None
        lm = re.search(r"\s*[—–-]\s*\[(?:Link|Details|More)\]\(([^)\s]+)\)\s*$", summary)
        if lm:
            href, summary = lm.group(1), summary[:lm.start()].strip()
        out.append({"author": m.group(1), "ts": m.group(2), "summary": summary, "href": resolve_link(href, "changelog.md") if href else None})
    # change numbers: CHG-1 is the oldest entry; counted in time order, so they stay the same as new changes are added
    order = sorted(range(len(out)), key=lambda i: (out[i]["ts"].replace("T", " ").rstrip("Z"), -i))
    for n, i in enumerate(order, 1):
        out[i]["n"] = n
    return out


# ------------------------------------------------------------------ planner.md
TASK_RE = re.compile(r"^- \[( |x|X)\] (.*)$")
TAG_RE = re.compile(r"^`([^`]+)`\s*")


def parse_line(rest):
    t = {"prio": "P2", "status": "backlog", "due": None, "owner": assistant_name()}
    while True:
        m = TAG_RE.match(rest)
        if not m:
            break
        v = m.group(1).strip()
        if re.fullmatch(r"P[1-3]", v):
            t["prio"] = v
        elif v in ("next", "doing", "waiting", "backlog"):
            t["status"] = v
        elif re.fullmatch(r"due:\d{4}-\d\d-\d\d", v):
            t["due"] = v[4:]
        elif v.startswith("owner:") and len(v) > 6:
            t["owner"] = v[6:]
        else:
            break
        rest = rest[m.end():]
    m = re.match(r"^\*\*(.+?)\*\*\s*(?:[—–-]\s*)?(.*)$", rest)
    if m:
        t["title"], t["details"] = m.group(1).strip(), m.group(2).strip()
    else:
        t["title"], t["details"] = rest.strip(), ""
    t["details"] = re.sub(r"\s*<br\s*/?>\s*", "\n", t["details"])  # one task is one line in Git, its line breaks are <br>
    return t


_todo_cache = {}


def read_todo():
    """parsed planner.md, cached per file version (parsing reads icc.yaml per task, ~200 ms)"""
    try:
        st = os.stat(fp("planner.md")); key = (st.st_mtime_ns, st.st_size)
    except FileNotFoundError:
        key = None
    if key and _todo_cache.get("key") == key:
        return copy.deepcopy(_todo_cache["v"])
    v = _read_todo()
    if key:
        _todo_cache.update(key=key, v=copy.deepcopy(v))
    return v


def _read_todo():
    try:
        with open(fp("planner.md"), encoding="utf-8") as f:
            lines = f.read().split("\n")
    except FileNotFoundError:
        lines = ["# Planner", ""]
    tasks, sections, section = [], [], ""
    for n, line in enumerate(lines):
        if line.startswith("## "):
            section = line[3:].strip()
            sections.append(section)
            continue
        m = TASK_RE.match(line)
        if m and section:
            t = parse_line(m.group(2))
            t.update(i=len(tasks), line=n, section=section, done=m.group(1) != " ")
            if t["done"]:
                t["status"] = "done"
            dm = re.search(r"done (\d{4}-\d\d-\d\d)", t["details"])
            t["doneAt"] = dm.group(1) if dm else None
            tasks.append(t)
    return lines, tasks, sections


def clean(s, n):
    return re.sub(r"\s+", " ", str(s or "")).strip()[:n]


def build_line(t):
    done = t["status"] == "done"
    tags = [] if done else [t["prio"]]
    if not done and t["status"] != "backlog":
        tags.append(t["status"])
    if t.get("due"):
        tags.append("due:" + t["due"])
    if t.get("owner") and t["owner"] != assistant_name():
        tags.append("owner:" + t["owner"])
    det = t.get("details") or ""
    if done and not re.search(r"done \d{4}-\d\d-\d\d", det):
        det = (f"done {time.strftime('%Y-%m-%d')}" + (f": {det}" if det else ""))
    return f"- [{'x' if done else ' '}] " + "".join(f"`{x}` " for x in tags) + f"**{t['title']}**" + (" — " + det.replace("\n", "<br>") if det else "")


def validate(b, partial_from=None):
    t = dict(partial_from or {"prio": "P2", "status": "backlog", "due": None, "owner": assistant_name(), "details": ""})
    if "title" in b:
        t["title"] = clean(b["title"], 200).replace("**", "").replace("`", "'")
    if "details" in b:
        t["details"] = re.sub(r"\n{3,}", "\n\n", "\n".join(clean(x, 2000) for x in str(b["details"] or "").splitlines())).strip()[:2000]
    if "prio" in b:
        if b["prio"] not in ("P1", "P2", "P3"):
            raise ValueError("prio")
        t["prio"] = b["prio"]
    if "status" in b:
        if b["status"] not in STATUS_RE:
            raise ValueError("status")
        t["status"] = b["status"]
    if "due" in b:
        if b["due"] and not re.fullmatch(r"\d{4}-\d\d-\d\d", b["due"]):
            raise ValueError("due")
        t["due"] = b["due"] or None
    if "owner" in b:
        o = clean(b["owner"], 40) or assistant_name()
        if not re.fullmatch(r"[\w .-]{1,40}", o):
            raise ValueError("owner")
        t["owner"] = o
    if not t.get("title"):
        raise ValueError("title")
    return t


def edit_todo(sess, op, body):
    """op: create | update | delete. Re-applies once on a push race."""
    for attempt in (1, 2):
        with git_write:
            repo_sync(force=True)
            lines, tasks, sections = read_todo()
            if op == "create":
                t = validate(body)
                sec = clean(body.get("section"), 60)
                if not re.fullmatch(r"[\w &/.,()+-]{1,60}", sec or ""):
                    raise ValueError("section")
                new = build_line(t)
                in_sec = [x for x in tasks if x["section"] == sec]
                if in_sec:
                    lines.insert(max(x["line"] for x in in_sec if not x["done"]) + 1 if any(not x["done"] for x in in_sec) else in_sec[0]["line"], new)
                else:
                    while lines and lines[-1] == "":
                        lines.pop()
                    lines += ["", f"## {sec}", "", new, ""]
                title, verb = t["title"], "add"
            else:
                i = int(body.get("i", -1))
                cur = tasks[i] if 0 <= i < len(tasks) else None
                if not cur or cur["title"] != body.get("expectTitle"):
                    raise LookupError("The task changed in Git meanwhile — reload the Planner.")
                if op == "delete":
                    del lines[cur["line"]]
                    title, verb = cur["title"], "remove"
                else:
                    t = validate(body, cur)
                    lines[cur["line"]] = build_line(t)
                    title, verb = t["title"], "done" if t["status"] == "done" and not cur["done"] else "update"
            os.makedirs(os.path.dirname(fp("planner.md")) or ".", exist_ok=True)
            with open(fp("planner.md"), "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
            if commit_push(sess, f"planner: {verb} \"{title[:80]}\" (by {sess['u']} via ICC)", [rp("planner.md")]):
                log("planner", verb, title, "by", sess["u"])
                return read_todo()[1]
    raise RuntimeError("Git push failed twice, try again.")


# ------------------------------------------------------------------ access: who can use the AI agent, what it can reach
# access.yaml (Git) is the wanted state. ICC applies the ICC sign-in part itself; the agent host applies the rest
# (scripts/hermes_access_sync.py: Discord allow-list, disabled toolsets) and commits what it applied and what the
# agent can reach to access-status.yaml.
_acc_cache = {}
DISCORD_ID = re.compile(r"\d{15,21}")
TOOLSET_RX = re.compile(r"[a-z][a-z0-9_-]{1,40}")


def _acc_file(name):
    f = fp(name)
    try:
        st = os.stat(f)
    except FileNotFoundError:
        return {}
    key = (st.st_mtime_ns, st.st_size)
    c = _acc_cache.get(name)
    if c and c[0] == key:
        return c[1]
    try:
        with open(f, encoding="utf-8") as fh:
            d = yaml.safe_load(fh) or {}
    except Exception as ex:
        log("access", name, ex)
        d = {}
    _acc_cache[name] = (key, d if isinstance(d, dict) else {})
    return _acc_cache[name][1]


def read_access():
    d = _acc_file("access.yaml")
    ppl = d.get("people") or {}
    return {"people": {"discord": [{"id": str(x.get("id")), "name": str(x.get("name") or ""), "added": str(x.get("added") or ""), "by": str(x.get("by") or "")}
                                   for x in ppl.get("discord") or [] if isinstance(x, dict) and DISCORD_ID.fullmatch(str(x.get("id")))],
                       "icc": access_rules()},
            "agent": {"disabledToolsets": sorted({str(t) for t in (d.get("agent") or {}).get("disabledToolsets") or [] if TOOLSET_RX.fullmatch(str(t))}),
                      # documented access the host cannot discover (vault accounts, API users, service accounts…); edited in Git
                      "systems": [{k: str(x.get(k) or "") for k in ("name", "how", "scope", "where")} for x in (d.get("agent") or {}).get("systems") or []
                                  if isinstance(x, dict) and x.get("name")]},
            "exists": bool(d)}


_rules_cache = {}


def access_rules():
    """roles, AI access and blocked users; parsed once per version of access.yaml (asked on every request)"""
    d = _acc_file("access.yaml")
    if _rules_cache.get("raw") is not d:
        _rules_cache.update(raw=d, cfg=icc_access.parse((d.get("people") or {}).get("icc")))
    return _rules_cache["cfg"]


def is_breakglass(login, via):
    return bool(login) and login == (E("ICC_ADMIN_USER") or "").lower() and via == "local"


def access_of(sess, cfg=None):
    """{role, ai, why, by} of a session, worked out on every request: a change on the Access page counts at once"""
    login, via = sess["u"], sess.get("v", "")
    return icc_access.effective(cfg or access_rules(), login, icc_access.person(login, via).get("groups"), is_breakglass(login, via))


def is_admin(sess):
    return access_of(sess)["role"] == "admin"


def can_manage(sess):
    """certificates, RADIUS, endpoints: administrators, optionally narrowed down with ICC_PKI_ADMINS"""
    return is_admin(sess) and icc_pki.can_manage(sess["u"])


def access_people():
    """everyone ICC knows: local accounts, people who signed in, and users named in a rule; with what they may do now"""
    cfg, out, seen = access_rules(), [], set()

    def add(login, name, via, groups, at, dn="", mail=""):
        seen.add(login)
        out.append({"login": login, "name": name, "via": via, "groups": [{"name": g, "cn": icc_access.cn(g)} for g in groups], "at": at, "dn": dn, "mail": mail,
                    "breakglass": is_breakglass(login, via), **icc_access.effective(cfg, login, groups, is_breakglass(login, via))})
    ppl = icc_access.people()
    for u in local_users().values() if "local" in PROVIDERS else []:
        login = str(u["login"]).lower()
        add(login, str(u.get("name") or login), "local", [], next((p["at"] for p in ppl if p["login"] == login and p["via"] == "local"), 0))
    for p in ppl:
        if p["via"] != "local":
            add(p["login"], p["name"], p["via"], p["groups"], p["at"], p.get("dn", ""), p.get("mail", ""))
    for login in [r["name"] for r in cfg["rules"] if r["type"] == "user"] + cfg["blocked"]:
        if login not in seen:
            add(login, "", "", [], 0)
    return sorted(out, key=lambda x: (-icc_access.rank(x["role"]), (x["name"] or x["login"]).lower()))


def access_etag():
    try:
        with open(fp("access.yaml"), "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()[:16]
    except FileNotFoundError:
        return ""


def access_view(sess):
    a = read_access()
    st = _acc_file("access-status.yaml")
    applied = st.get("applied") or {}
    want_d = sorted(x["id"] for x in a["people"]["discord"])
    want_t = a["agent"]["disabledToolsets"]
    return {"access": a, "etag": access_etag(), "status": st, "file": rp("access.yaml"), "statusFile": rp("access-status.yaml"),
            "pending": {"discord": bool(st) and sorted(str(x) for x in applied.get("discord") or []) != want_d,
                        "toolsets": bool(st) and sorted(applied.get("disabledToolsets") or []) != want_t},
            "me": sess["u"], "people": access_people(),
            "signin": {"providers": PROVIDERS, "admin": (E("ICC_ADMIN_USER") or "").lower() if "local" in PROVIDERS else "",
                       "ldap": "ldap" in PROVIDERS, "canBrowse": "ldap" in PROVIDERS and icc_ldap.can_browse(),
                       "ldapGroup": icc_ldap.GROUP if "ldap" in PROVIDERS else "",
                       "oidc": {"issuer": OIDC_ISSUER, "groupsClaim": OIDC_GROUPS_CLAIM, "allowedGroups": OIDC_GROUPS} if "oidc" in PROVIDERS else None,
                       "sessionHours": round(SESSION_TTL / 3600, 1), "agent": bool(HERMES)},
            "history": git_history(rp("access.yaml"), 12)}


def access_search(q):
    """directory users and groups for the picker; users come with what they may do now"""
    cfg, out = access_rules(), []
    for x in icc_ldap.search(q):
        if x["type"] == "user":
            groups = x.pop("groups")
            x.update(icc_access.effective(cfg, x["login"], groups), groups=[icc_access.cn(g) for g in groups][:20])
        out.append(x)
    return out


def directory_refresh():
    """with a service account: keep the groups of everyone who signed in current, so that a change in the directory
    reaches ICC within minutes instead of at the next sign-in"""
    while True:
        time.sleep(300)
        for p in [x for x in icc_access.people() if x["via"] == "ldap" and time.time() - x["at"] < SESSION_TTL + 600]:
            try:
                u = icc_ldap.lookup(p["login"])
                if u and sorted(u["groups"]) != sorted(p["groups"]):
                    icc_access.remember(p["login"], u["name"] or p["name"], "ldap", u["groups"], u["dn"], u["mail"], signin=False)
                    log("directory groups changed", p["login"])
            except Exception as ex:  # noqa: BLE001 - directory not reachable: keep what we know
                log("directory refresh", str(ex)[:200])
                break


ACCESS_HEAD = """# Access to ICC and its AI agent. Edited on the ICC Access page; every change is a commit.
# people.icc (roles, AI access, blocked users) is applied by ICC on every request. people.discord and
# agent.disabledToolsets are applied on the agent host by hermes_access_sync.py, which reports in access-status.yaml.
"""


def save_access(sess, b):
    """the whole Access page in one commit. b: {etag, default, rules, blocked, discord: [{id, name}], disabledToolsets}"""
    today = time.strftime("%Y-%m-%d")
    for attempt in (1, 2):
        with git_write:
            repo_sync(force=True)
            if b.get("etag") != access_etag():
                raise LookupError("Access was changed by someone else meanwhile. Reload the page and repeat your change.")
            old = read_access()
            new = icc_access.validate(b, today, sess["n"], old["people"]["icc"])
            if (E("ICC_ADMIN_USER") or "").lower() in new["blocked"]:
                raise ValueError("The break-glass administrator cannot be blocked.")
            if access_of(sess, new)["role"] != "admin":
                raise ValueError("With this change you would no longer be an administrator. Give yourself (or one of your groups) the role Administrator first.")
            what = icc_access.describe(old["people"]["icc"], new)
            was = {x["id"]: x for x in old["people"]["discord"]}
            disc = []
            for x in b.get("discord") or []:
                i, n = str(x.get("id") or "").strip(), clean(x.get("name"), 60)
                if not DISCORD_ID.fullmatch(i):
                    raise ValueError("A Discord user ID is the 17–20 digit number (Discord › Settings › Advanced › Developer mode, then right-click the user › Copy User ID).")
                if i in {y["id"] for y in disc}:
                    raise ValueError(f"Discord user {i} is in the list twice.")
                disc.append(was.get(i) or {"id": i, "name": n or i, "added": today, "by": sess["n"]})
            if was and not disc:
                raise ValueError("At least one Discord user must keep access (an empty list would leave the agent unmanaged).")
            tools = sorted({str(t) for t in b.get("disabledToolsets") or []})
            if any(not TOOLSET_RX.fullmatch(t) for t in tools):
                raise ValueError("Unknown toolset name.")
            ids, off = {x["id"] for x in disc}, set(old["agent"]["disabledToolsets"])
            what += [f"Discord user {x['name']} ({x['id']}) can now use {assistant_name()}" for x in disc if x["id"] not in was]
            what += [f"Discord user {x['name']} ({i}) can no longer use {assistant_name()}" for i, x in was.items() if i not in ids]
            what += [f"{assistant_name()} toolset {t} switched {'off' if t in tools else 'on'}" for t in sorted(set(tools) ^ off)]
            if not what:
                return access_view(sess)
            raw = load_yaml("access.yaml")
            raw = raw if isinstance(raw, dict) else {}
            raw["people"] = {**(raw.get("people") or {}), "discord": disc, "icc": new}
            raw["agent"] = {**(raw.get("agent") or {}), "disabledToolsets": tools}
            os.makedirs(os.path.dirname(fp("access.yaml")) or ".", exist_ok=True)
            with open(fp("access.yaml"), "w", encoding="utf-8") as fh:
                fh.write(ACCESS_HEAD + yaml.safe_dump(raw, sort_keys=False, allow_unicode=True, width=200))
            text = "; ".join(what)
            changelog_add(sess, f"Access: {clean(text, 600)} (via the ICC Access page).")
            if commit_push(sess, f"access: {clean(text, 200)} (by {sess['u']} via ICC)", [rp("access.yaml"), rp("changelog.md")]):
                log("access", text, "by", sess["u"])
                _acc_cache.clear()
                return access_view(sess)
        _acc_cache.clear()
    raise RuntimeError("Git push failed twice, try again.")


# ------------------------------------------------------------------ PKI (device certificates for RADIUS EAP-TLS, issued by step-ca)
PKI_DIR = "pki/certs"   # one YAML file per certificate in the config repository (no private keys)


def pki_records():
    d = fp(PKI_DIR)
    out = []
    try:
        names = sorted(os.listdir(d))
    except FileNotFoundError:
        return out
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    for n in names:
        if not n.endswith(".yaml"):
            continue
        try:
            with open(os.path.join(d, n), encoding="utf-8") as fh:
                r = yaml.safe_load(fh) or {}
        except Exception as ex:
            log("pki record", n, ex)
            continue
        if isinstance(r, dict) and icc_pki.SERIAL_RE.fullmatch(str(r.get("serial") or "")):
            r["state"] = icc_pki.status_of(r, now)
            out.append(r)
    out.sort(key=lambda r: str(r.get("issuedAt") or ""), reverse=True)
    return out


def pki_view(sess, device=""):
    # the Certificates page is about machine certificates; the RADIUS servers' own certificates
    # (kind: server) live on the RADIUS nodes' RADIUS tab, where they can be renewed
    recs = [r for r in pki_records() if not device or r.get("device") == device]
    if not device:
        recs = [r for r in recs if r.get("kind") != "server"]
    return {"enabled": icc_pki.enabled(), "configured": icc_pki.configured(), "canManage": can_manage(sess),
            "ca": icc_pki.ca_view(), "certDays": icc_pki.CERT_DAYS, "reasons": list(icc_pki.REASONS),
            "certs": [{k: v for k, v in r.items() if k != "pem"} for r in recs], "dir": rp(PKI_DIR),
            "templates": cert_templates(),
            "publicUrls": {n: (PUBLIC_URL + "/pki/" + n) if PUBLIC_URL else "/pki/" + n for n in ("root.crt", "intermediate.crt", "intermediate.crl")}}


def pki_record(serial):
    if not icc_pki.SERIAL_RE.fullmatch(serial or ""):
        raise ValueError("serial")
    try:
        with open(fp(f"{PKI_DIR}/{serial}.yaml"), encoding="utf-8") as fh:
            r = yaml.safe_load(fh) or {}
    except FileNotFoundError:
        raise LookupError("No such certificate.")
    r["state"] = icc_pki.status_of(r)
    return r


def _pki_guard(sess):
    if not icc_pki.configured():
        raise ValueError("The certificate authority is not configured (ICC_PKI_URL, provisioner key and kid).")
    if not can_manage(sess):
        raise PermissionError("Only administrators can issue or revoke certificates.")


def _pki_commit(sess, rec, what):
    path = rp(f"{PKI_DIR}/{rec['serial']}.yaml")
    for attempt in (1, 2):
        with git_write:
            repo_sync(force=True)
            os.makedirs(os.path.dirname(os.path.join(REPO_DIR, path)), exist_ok=True)
            with open(os.path.join(REPO_DIR, path), "w", encoding="utf-8") as fh:
                fh.write("# Issued by the ICC certificate authority (Policy > Certificates). Public data only: no private keys.\n"
                         + yaml.safe_dump(rec, sort_keys=False, allow_unicode=True, width=200))
            changelog_add(sess, f"PKI: {what} (via ICC).")
            if commit_push(sess, f"pki: {what} (by {sess['u']} via ICC)", [path, rp("changelog.md")]):
                return
    raise RuntimeError("Git push failed twice; the certificate exists in the CA but its record was not saved. Try again.")


def pki_issue(sess, b):
    """b: {device, mode: csr|keygen, csr, password, dns: [..], days, template}; device may be empty (free CSR signing)"""
    _pki_guard(sess)
    device = str(b.get("device") or "")
    with git_lock:
        repo_sync()
        if device and device not in radius_devices():
            raise ValueError("Pick a device from the inventory (or an endpoint).")
    tmpl = None
    tid = str(b.get("template") or "")
    if tid:
        ts = cert_templates()
        tmpl = next((t for t in ts["preset"] + ts["custom"] if t["id"] == tid), None)
        if not tmpl:
            raise ValueError("No such signing template.")
    days = max(1, min(int(b.get("days") or (tmpl["days"] if tmpl else icc_pki.CERT_DAYS)), 730))
    mode = str(b.get("mode") or "")
    if mode == "csr":
        csr = str(b.get("csr") or "").strip()
        ci = icc_pki.csr_info(csr)
        sans = [s for s in ci["sans"] if s.split(":", 1)[0] in ("dns", "ip", "email", "uri")]
        if tmpl:
            sans += [s for s in tmpl["sans"] if s not in sans]
        cn = ci["cn"] or (tmpl["cn"] if tmpl else "") or device
        if not cn:
            raise ValueError("The CSR has no common name and no template or device fills one in.")
        if device:
            sans = icc_pki.device_sans(device, sans)
        pem = icc_pki.sign(csr + "\n", cn, icc_pki.step_sans(sans), days)
        p12 = None
    elif mode == "keygen":
        pw = str(b.get("password") or "")
        if len(pw) < 8:
            raise ValueError("Choose a PKCS#12 password of at least 8 characters.")
        dns = [d.strip().lower() for d in (b.get("dns") or []) if str(d).strip()][:10]
        if any(not re.fullmatch(r"[a-z0-9*]([a-z0-9.-]{0,251}[a-z0-9])?", d) for d in dns):
            raise ValueError("DNS names: letters, digits, dots and hyphens.")
        if not dns and not device:
            raise ValueError("Give at least one DNS name (or pick a device).")
        sans = icc_pki.device_sans(device, [f"dns:{d}" for d in dns])
        pem, p12 = icc_pki.keygen(dns[0] if dns else device, sans, pw, days)
    else:
        raise ValueError("mode")
    info = icc_pki.cert_info(pem)
    rec = icc_pki.record(info, pem, device, mode, sess["u"])
    _pki_commit(sess, rec, f"issued certificate {info['serial']} {'for ' + device + ' ' if device else ''}({info['subject']}, until {info['notAfter'][:10]})")
    log("pki issue", device, info["serial"], mode, "by", sess["u"])
    out = {"cert": {k: v for k, v in rec.items() if k != "pem"}, "pem": pem}
    if p12:
        out["p12"] = base64.b64encode(p12).decode()
    return out


def pki_revoke(sess, b, system=False):
    """system: ICC itself (onboarding supersedes an endpoint's older certificate), no administrator check"""
    if system:
        if not icc_pki.configured():
            raise ValueError("The certificate authority is not configured.")
    else:
        _pki_guard(sess)
    if b.get("confirm") is not True:
        raise ValueError("Confirm the revocation.")
    reason = str(b.get("reason") or "unspecified")
    if reason not in icc_pki.REASONS:
        raise ValueError("reason")
    with git_lock:
        repo_sync()
        rec = pki_record(str(b.get("serial") or "").lower())
    if rec.get("status") == "revoked":
        raise LookupError("Already revoked.")
    icc_pki.revoke(rec["serial"], reason)
    rec.pop("state", None)
    rec.update(status="revoked", revokedAt=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), revokedBy=sess["u"], reason=reason)
    _pki_commit(sess, rec, f"revoked certificate {rec['serial']} of {rec.get('device')} ({reason})")
    log("pki revoke", rec["serial"], reason, "by", sess["u"])
    threading.Thread(target=icc_pki.refresh, kwargs={"force": True}, daemon=True).start()
    return {k: v for k, v in rec.items() if k != "pem"}


# ------------------------------------------------------------------ Policy: groups (endpoints, network devices) + signing templates
GROUP_ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")


def groups_norm(value):
    """a group tree, flat with parent references: [{id, name, parent}]; ids unique, parents exist, no loops"""
    if value in (None, ""):
        return []
    if not isinstance(value, list):
        raise ValueError("groups")
    out, seen = [], set()
    for g in value:
        if not isinstance(g, dict):
            raise ValueError("groups")
        gid = str(g.get("id") or "").strip()
        if not GROUP_ID_RE.fullmatch(gid) or gid in seen:
            raise ValueError(f"Group id “{gid or '(empty)'}” is missing, malformed or used twice.")
        seen.add(gid)
        out.append({"id": gid, "name": str(g.get("name") or "").strip()[:80] or gid, "parent": str(g.get("parent") or "").strip()})
    ids = {g["id"] for g in out}
    for g in out:
        if g["parent"] and g["parent"] not in ids:
            raise ValueError(f"Group {g['id']}: parent “{g['parent']}” does not exist.")
    for g in out:  # a parent chain must never reach back to the group itself
        path = set()
        cur = g
        while cur["parent"]:
            if cur["id"] in path:
                raise ValueError(f"Group {g['id']}: the parents form a loop.")
            path.add(cur["id"])
            cur = next((x for x in out if x["id"] == cur["parent"]), None)
            if cur is None:
                break
    return out


def _groups_assign(assign, known_ids, group_ids):
    """filter {item: group} to existing items and groups"""
    if not isinstance(assign, dict):
        return {}
    return {str(k): str(v) for k, v in assign.items() if str(k) in known_ids and str(v) in group_ids}


CERT_TEMPLATE_HEAD = "# Signing templates of the certificate authority (Policy > Certificate authority), editable in ICC.\n"
CERT_TEMPLATE_PRESET = [
    {"id": "device", "name": "Device certificate", "days": 365, "cn": "", "sans": []},
    {"id": "server", "name": "Server certificate", "days": 365, "cn": "", "sans": []},
    {"id": "user", "name": "User certificate", "days": 365, "cn": "", "sans": []},
]


def cert_templates():
    raw = load_yaml("cert-templates.yaml")
    if isinstance(raw, dict) and raw.get("templates") is not None:
        # the file edited in the GUI replaces the predefined defaults entirely
        out = []
        for t in raw.get("templates") or []:
            if isinstance(t, dict) and GROUP_ID_RE.fullmatch(str(t.get("id") or "")):
                try:
                    days = max(1, min(int(t.get("days") or 365), 730))
                except (TypeError, ValueError):
                    days = 365
                out.append({"id": str(t["id"]), "name": str(t.get("name") or t["id"]).strip()[:80] or str(t["id"]), "days": days,
                            "cn": str(t.get("cn") or "").strip()[:120],
                            "sans": [str(s).strip() for s in (t.get("sans") or []) if str(s).strip()][:20]})
        return {"preset": [], "custom": out}
    out = []
    for t in ((raw.get("templates") if isinstance(raw, dict) else None) or []):
        if isinstance(t, dict) and GROUP_ID_RE.fullmatch(str(t.get("id") or "")):
            try:
                days = max(1, min(int(t.get("days") or 365), 730))
            except (TypeError, ValueError):
                days = 365
            out.append({"id": str(t["id"]), "name": str(t.get("name") or t["id"]).strip()[:80] or str(t["id"]), "days": days,
                        "cn": str(t.get("cn") or "").strip()[:120],
                        "sans": [str(s).strip() for s in (t.get("sans") or []) if str(s).strip()][:20]})
    return {"preset": CERT_TEMPLATE_PRESET, "custom": out}


def cert_templates_save(sess, b):
    _pki_guard(sess)
    value = b.get("value")
    if not isinstance(value, list):
        raise ValueError("templates")
    out = []
    for t in value:
        if not isinstance(t, dict):
            raise ValueError("templates")
        tid = str(t.get("id") or "").strip()
        if not GROUP_ID_RE.fullmatch(tid):
            raise ValueError(f"Template id “{tid or '(empty)'}” is missing, malformed or too long.")
        sans = []
        for s in (t.get("sans") or []):
            s = str(s).strip()
            if s and s.split(":", 1)[0] not in ("dns", "ip", "email", "uri"):
                raise ValueError(f"SAN “{s}”: use a dns:, ip:, email: or uri: prefix.")
            if s:
                sans.append(s)
        try:
            days = max(1, min(int(t.get("days") or 365), 730))
        except (TypeError, ValueError):
            raise ValueError("Template validity must be a number of days.")
        out.append({"id": tid, "name": str(t.get("name") or tid).strip()[:80] or tid, "days": days,
                    "cn": str(t.get("cn") or "").strip()[:120], "sans": sans[:20]})
    if len({t["id"] for t in out}) != len(out):
        raise ValueError("Two templates share the same id.")
    for attempt in (1, 2):
        with git_write:
            repo_sync(force=True)
            os.makedirs(os.path.dirname(fp("cert-templates.yaml")) or ".", exist_ok=True)
            with open(fp("cert-templates.yaml"), "w", encoding="utf-8") as fh:
                fh.write(CERT_TEMPLATE_HEAD + yaml.safe_dump({"templates": out}, sort_keys=False, allow_unicode=True, width=200))
            changelog_add(sess, "PKI: signing templates updated (via ICC).")
            if commit_push(sess, f"pki: signing templates updated (by {sess['u']} via ICC)", [rp("cert-templates.yaml"), rp("changelog.md")]):
                return cert_templates()
    raise RuntimeError("Git push failed twice, try again.")


NETGROUP_HEAD = "# Groups of the network devices (Policy > Network devices), editable in ICC.\n"


def _net_overrides():
    """editable name / ip / role overrides for network devices (netgroups.yaml overrides:)"""
    raw = load_yaml("netgroups.yaml")
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for did, o in (raw.get("overrides") or {}).items() if isinstance(raw.get("overrides"), dict) else []:
        if not isinstance(o, dict):
            continue
        did = str(did)
        out[did] = {k: re.sub(r"[\x00-\x1f]+", "", str(o.get(k) or "")).strip()[:80]
                    for k in ("name", "ip", "role") if str(o.get(k) or "").strip()}
    return out


def _net_devices():
    """the inventory devices that speak network protocols (type: network): switches, APs, firewalls, gateways,
    with the netgroups.yaml overrides applied (name, ip, role)"""
    ov = _net_overrides()
    out = []
    for n in inventory().get("nodes") or []:
        if n.get("type") != "network":
            continue
        d = {k: n.get(k, "") for k in ("id", "name", "site", "role", "os", "ip")}
        o = ov.get(d["id"]) or {}
        for k in ("name", "ip", "role"):
            if o.get(k):
                d[k] = o[k]
        out.append(d)
    return out


def _net_nas():
    """NAS clients of the network devices, from radius.yaml nasClients (edited on the Network devices page)"""
    try:
        return icc_radius.normalize(load_yaml("radius.yaml"))["nasClients"]
    except Exception:  # noqa: BLE001
        return []


def netgroups_view(sess):
    raw = load_yaml("netgroups.yaml")
    raw = raw if isinstance(raw, dict) else {}
    groups = groups_norm(raw.get("groups"))
    devs = _net_devices()
    ids = {d["id"] for d in devs}
    assign = _groups_assign(raw.get("devices"), ids, {g["id"] for g in groups})
    stored = icc_radius.nas_secrets_load()
    # the shared secret itself never leaves ICC in a view: secretSet says it is there, /papi/netgroups/secret shows it
    nas = [dict(n, secretSet=bool(stored.get(n["device"]))) for n in _net_nas()]
    return {"canManage": can_manage(sess), "file": rp("netgroups.yaml"), "groups": groups,
            "assign": assign, "devices": devs, "overrides": _net_overrides(), "nas": nas,
            "sites": sorted({d["site"] for d in devs if d["site"]})}


def netgroups_save(sess, b):
    _pki_guard(sess)
    groups = groups_norm(b.get("groups"))
    devs = {d["id"] for d in _net_devices()}
    assign = _groups_assign(b.get("assign"), devs, {g["id"] for g in groups})
    ov_in = b.get("overrides")
    known = {d["id"] for d in _net_devices()}
    overrides = {}
    if isinstance(ov_in, dict):
        for k, o in ov_in.items():
            if str(k) not in known or not isinstance(o, dict):
                continue
            row = {k2: re.sub(r"[\x00-\x1f]+", "", str(o.get(k2) or "")).strip()[:80]
                   for k2 in ("name", "ip", "role") if str(o.get(k2) or "").strip()}
            if row:
                overrides[str(k)] = row
    nas = b.get("nas")
    if nas is None:
        nas = _net_nas()
    # a shared secret typed here goes to the data volume, never to Git; radius.yaml then keeps the default key name (the
    # device id), so a secret typed into the older "secret name" field leaves the current radius.yaml
    new_secrets = {}
    for x in nas if isinstance(nas, list) else []:
        v = x.get("sharedSecret") if isinstance(x, dict) else None
        if isinstance(v, str) and v:
            dev = str(x.get("device") or "")
            icc_radius.nas_secret_check(dev, v)
            new_secrets[dev] = v
            x["secret"] = ""
    nas_val = icc_radius.validate_nas(nas, inventory()["nodes"])
    keep = {n["device"] for n in nas_val}
    for attempt in (1, 2):
        with git_write:
            repo_sync(force=True)
            os.makedirs(os.path.dirname(fp("netgroups.yaml")) or ".", exist_ok=True)
            with open(fp("netgroups.yaml"), "w", encoding="utf-8") as fh:
                fh.write(NETGROUP_HEAD + yaml.safe_dump(
                    {"groups": groups, "devices": assign, "overrides": overrides}, sort_keys=False, allow_unicode=True, width=200))
            # the NAS clients stay in radius.yaml (the RADIUS servers and agents read them from the bundle)
            raw = load_yaml("radius.yaml")
            raw = raw if isinstance(raw, dict) else {}
            raw["nasClients"] = nas_val
            raw = radius_ordered(raw)
            os.makedirs(os.path.dirname(fp("radius.yaml")) or ".", exist_ok=True)
            with open(fp("radius.yaml"), "w", encoding="utf-8") as fh:
                fh.write(icc_radius.HEAD + yaml.safe_dump(raw, sort_keys=False, allow_unicode=True, width=200))
            changelog_add(sess, "Network devices: groups, overrides and NAS clients updated (via ICC).")
            if commit_push(sess, f"netgroups: groups, overrides and NAS clients updated (by {sess['u']} via ICC)",
                           [rp("netgroups.yaml"), rp("radius.yaml"), rp("changelog.md")]):
                if new_secrets or set(icc_radius.nas_secrets_load()) - keep:
                    icc_radius.nas_secrets_set(new_secrets, keep)
                    if new_secrets:
                        log("radius", "NAS shared secret set for", ", ".join(sorted(new_secrets)), "by", sess["u"])
                return netgroups_view(sess)
    raise RuntimeError("Git push failed twice, try again.")


def endpoint_groups_save(sess, b):
    """save the endpoint group tree and the per-endpoint assignment"""
    _manage_guard(sess)
    groups = groups_norm(b.get("groups"))
    gids = {g["id"] for g in groups}
    for attempt in (1, 2):
        with git_write:
            repo_sync(force=True)
            raw = _endpoints_raw()
            known = {e["id"] for e in raw["endpoints"]}
            assign = b.get("assign")
            amap = {}
            if isinstance(assign, dict):
                for k, v in assign.items():
                    if str(k) in known:
                        amap[str(k)] = str(v).strip()  # "" = unassign
            raw["groups"] = groups
            for e in raw["endpoints"]:
                if e["id"] in amap:
                    if amap[e["id"]] in gids:
                        e["group"] = amap[e["id"]]
                    else:
                        e.pop("group", None)
                elif e.get("group") and e.get("group") not in gids:
                    e.pop("group", None)
            if _endpoints_write(sess, raw, "groups updated"):
                return endpoints_view(sess)
    raise RuntimeError("Git push failed twice, try again.")


def radius_server_renew_flag(agent):
    d = os.path.join(fp("pki"), "renew")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, re.sub(r"[^A-Za-z0-9._-]", "", str(agent))[:63])


# ------------------------------------------------------------------ RADIUS (EAP-TLS policy; FreeRADIUS pods + agents, see icc_radius.py)
RADIUS_SYSTEM = {"u": "radius-agent", "n": "RADIUS agent"}


def endpoints():
    e = load_yaml("endpoints.yaml")
    return [x for x in (e.get("endpoints") or []) if isinstance(x, dict)] if isinstance(e, dict) else []


def radius_devices():
    return icc_radius.device_index(inventory()["nodes"], endpoints())


def radius_cfg():
    return icc_radius.normalize(load_yaml("radius.yaml"))


def radius_devcfg():
    return icc_radius.normalize_devices(load_yaml("radius-devices.yaml"))


_rb_cache = {}


def radius_bundle():
    """compiled view for the agents (call with git_lock held); cached per Git HEAD + CA/CRL files"""
    key = (_git("rev-parse", "HEAD", check=False).strip(),
           *(os.path.getmtime(os.path.join(icc_pki.cache_dir(), n)) if os.path.exists(os.path.join(icc_pki.cache_dir(), n)) else 0
             for n in ("intermediate.crl", "root.crt", "intermediate.crt")), icc_radius.psk_mtime(), icc_radius.nas_secrets_mtime())
    if _rb_cache.get("key") == key:
        return copy.deepcopy(_rb_cache["val"])
    der = icc_pki.cached("intermediate.crl")
    try:
        crl = icc_pki.crl_info(der) if der else {}
    except Exception:  # noqa: BLE001
        crl = {}
    ca = {n: icc_pki.public_file(n + ".crt")[0].decode() for n in ("root", "intermediate")}
    ng = load_yaml("netgroups.yaml")
    ng = ng if isinstance(ng, dict) else {}
    nm = {d["id"]: {"group": str((ng.get("devices") or {}).get(d["id"], "")) if isinstance(ng.get("devices"), dict) else "",
                    "role": d["role"], "ip": d["ip"], "name": d["name"]} for d in _net_devices()}
    renew = sorted(os.path.basename(f) for f in os.listdir(os.path.join(fp("pki"), "renew"))) \
        if os.path.isdir(os.path.join(fp("pki"), "renew")) else []
    val = icc_radius.build_bundle(radius_cfg(), radius_devcfg(), radius_devices(), pki_records(), crl, ca, nm, renew,
                                  egroups=_endpoint_groups(), ngroups=_safe_groups(ng.get("groups")), psk=icc_radius.psk_load(),
                                  nas_secrets=icc_radius.nas_secrets_load())
    _rb_cache.update(key=key, val=val)
    return copy.deepcopy(val)


def _safe_groups(v):
    try:
        return groups_norm(v)
    except ValueError:
        return []


def _endpoint_groups():
    raw = load_yaml("endpoints.yaml")
    return _safe_groups(raw.get("groups") if isinstance(raw, dict) else None)


def _group_paths(groups):
    """[{id, name, path}] with the full "Parent › Child" path, in tree order"""
    by = {g["id"]: g for g in groups}
    out = []
    for g in groups:
        chain = icc_radius.group_chain(groups, g["id"])
        out.append({"id": g["id"], "name": g["name"], "path": " › ".join(by[c]["name"] for c in reversed(chain))})
    return sorted(out, key=lambda x: x["path"].lower())


def radius_ordered(raw):
    """stable key order in radius.yaml; the pre-policy-set `policies:` list is replaced by profiles + policySets"""
    out = {}
    for k in ("defaults", "nasClients", "profiles", "policySets", "onboarding"):
        if k in raw:
            out[k] = raw[k]
    for k, v in raw.items():
        if k not in out and k != "policies":
            out[k] = v
    return out


def _nas_public(n):
    """a NAS client for the RADIUS policy pages: no secret and no secret key name (Network devices edits those)"""
    return {"device": n["device"], "ip": n["ip"], "secretSet": bool(icc_radius.nas_secrets_load().get(n["device"]))}


def radius_view(sess, device=""):
    cfg, dc = radius_cfg(), radius_devcfg()
    devs = radius_devices()
    ng = netgroups_view(sess) if sess["u"] != RADIUS_SYSTEM["u"] else {"groups": [], "devices": []}
    profiles = [{**p, "builtin": True} for p in icc_radius.pol.BUILTIN_PROFILES.values()] + cfg["profiles"]
    out = {"enabled": icc_radius.enabled(), "pki": icc_pki.enabled(), "canManage": can_manage(sess),
           "serverName": icc_radius.SERVER_NAME, "file": rp("radius.yaml"), "devicesFile": rp("radius-devices.yaml"),
           "types": sorted({d["type"] for d in devs.values() if d["type"]}), "sites": sorted({d["site"] for d in devs.values() if d["site"]}),
           "groups": _group_paths(ng["groups"]), "identityGroups": _group_paths(_endpoint_groups()),
           "roles": sorted({d["role"] for d in ng["devices"] if d["role"]}), "methods": list(icc_radius.pol.METHODS),
           "profiles": profiles}
    _, etag = radius_bundle()
    out["agents"] = icc_radius.agents(etag)
    # the agents report the NAS clients they have no shared secret for (device ids; agents before 0.6.1: key names)
    names = {d["id"]: d["name"] for d in ng["devices"]}
    bykey = {n["secret"]: n["device"] for n in cfg["nasClients"]}
    for a in out["agents"]:
        miss = []
        for m in a.get("missingSecrets") or []:
            dev = m if any(n["device"] == m for n in cfg["nasClients"]) else bykey.get(m, "")
            if dev and dev not in [x["device"] for x in miss]:
                miss.append({"device": dev, "name": names.get(dev) or (devs.get(dev) or {}).get("name") or dev})
            elif not dev:
                miss.append({"device": "", "name": "a NAS client no longer in radius.yaml"})
        a["missingSecrets"] = len(a.get("missingSecrets") or [])
        a["missingNas"] = miss
    if device:
        if device not in devs:
            raise LookupError("No such device.")
        s = dc["devices"].get(device) or {}
        out["device"] = {"id": device, **devs[device], "settings": {"enabled": s.get("enabled") is not False, "profile": s.get("profile") or "",
                                                                     "vlan": s.get("vlan") or 0}}
        ag = next((a for a in icc_radius.agents("") if a.get("name") == device or a.get("agent") == device), None)
        if ag:
            out["agent"] = {"name": ag.get("name"), "online": ag.get("online"), "serverCertNotAfter": ag.get("serverCertNotAfter") or ""}
        out["nas"] = next((_nas_public(n) for n in cfg["nasClients"] if n["device"] == device), None)
        out["events"] = icc_radius.read_events(device, 20)
        out["nasEvents"] = icc_radius.read_events("", 2000) if out["nas"] else []
        out["nasEvents"] = [e for e in out["nasEvents"] if e.get("nas") == device][:20]
        return out
    out.update({k: cfg[k] for k in ("defaults", "policySets")})
    out["nasClients"] = [_nas_public(n) for n in cfg["nasClients"]]
    out["devices"] = {k: {"name": v["name"], "type": v["type"], "site": v["site"], "kind": v["kind"], **({"mac": v["mac"]} if v.get("mac") else {})}
                      for k, v in devs.items()}
    out["deviceSettings"] = dc["devices"]
    psk = icc_radius.psk_load()
    for p in out["profiles"]:
        if p.get("psk"):
            p["pskSet"] = bool(psk.get(p["id"]))
    out["events"] = icc_radius.read_events("", 200)
    hits = {}
    for e in icc_radius.read_events("", 5000):
        for k in ("policySet:" + e.get("policySet", ""), "rule:" + e.get("policySet", "") + "/" + (e.get("rule") or e.get("policy") or "")):
            hits[k] = hits.get(k, 0) + 1
    out["hits"] = hits
    out["history"] = git_history(rp("radius.yaml"), 12)
    return out


def _radius_write(sess, name, head, data, what):
    with open(fp(name), "w", encoding="utf-8") as fh:
        fh.write(head + yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=200))
    changelog_add(sess, f"RADIUS: {what} (via ICC).")
    return commit_push(sess, f"radius: {what} (by {sess['u']} via ICC)", [rp(name), rp("changelog.md")])


def radius_save(sess, b):
    """b: {section: defaults|nasClients|profiles|policySets, value}, or {sections: {<section>: value, …}} to save several
    in one commit (the RADIUS policy page's one Save)"""
    if not can_manage(sess):
        raise PermissionError("Only administrators can change RADIUS policy.")
    secs = b.get("sections") if isinstance(b.get("sections"), dict) else {str(b.get("section") or ""): b.get("value")}
    if not secs or any(k not in ("defaults", "nasClients", "profiles", "policySets") for k in secs):
        raise ValueError("section")
    for attempt in (1, 2):
        new_psk = {}
        with git_write:
            repo_sync(force=True)
            raw = load_yaml("radius.yaml")
            raw = raw if isinstance(raw, dict) else {}
            cur = icc_radius.normalize(raw)
            devs = radius_devices()
            out, what = {}, []
            profiles = cur["profiles"]
            if "profiles" in secs:
                items = secs["profiles"]
                profiles = out["profiles"] = icc_radius.validate_profiles(items)
                have = icc_radius.psk_load()
                for p, q in zip(items, profiles):
                    v = str(p.get("pskValue") or "") if isinstance(p, dict) else ""
                    if q.get("psk") and v:
                        new_psk[q["id"]] = v
                    elif q.get("psk") and not have.get(q["id"]):
                        raise ValueError(f"Profile {q['name']}: type the PSK (8 to 63 characters).")
                for k, v in new_psk.items():
                    if not icc_radius.PSK_RE.fullmatch(v):
                        raise ValueError(f"Profile {k}: a PSK is 8 to 63 printable characters (or 64 hex digits).")
                what.append(f"saved {len(profiles)} authorization profile(s)" + (f", new PSK for {', '.join(sorted(new_psk))}" if new_psk else ""))
            pids = set(icc_radius.all_profiles({"profiles": profiles}))
            sets = cur["policySets"]
            if "policySets" in secs:
                sets = out["policySets"] = icc_radius.validate_policy_sets(secs["policySets"], set(devs), pids)
                what.append(f"saved {len(sets)} policy set(s) with {sum(len(x['rules']) for x in sets)} rule(s)")
            if "profiles" in secs:  # a profile that goes away must not be in use (by the policy sets as saved now)
                used = sorted({f"{s['name']} › {r['name']}" for s in sets for r in s["rules"] if r["profile"] not in pids}
                              | {f"{s['name']} › default" for s in sets if s["default"] not in pids})
                if used:
                    raise ValueError(f"A removed profile is still the result of {', '.join(used[:4])}. Change those rules first.")
                pinned = sorted(k for k, v in radius_devcfg()["devices"].items() if v.get("profile") and v["profile"] not in pids)
                if pinned:
                    raise ValueError(f"A removed profile is still pinned on {', '.join(pinned[:5])} (RADIUS tab). Change those first.")
            if "nasClients" in secs:
                out["nasClients"] = icc_radius.validate_nas(secs["nasClients"], inventory()["nodes"])
                what.append(f"saved {len(out['nasClients'])} NAS client(s): {', '.join(n['device'] for n in out['nasClients'][:8]) or 'none'}")
            if "defaults" in secs:
                v = secs["defaults"] if isinstance(secs["defaults"], dict) else {}
                out["defaults"] = icc_radius.normalize({"defaults": v})["defaults"]
                what.append(f"defaults: stale CRL {out['defaults']['staleCrl']}")
            if "profiles" in secs or "policySets" in secs:  # the other one in its normalized form (migrates `policies:`)
                raw["profiles"], raw["policySets"] = cur["profiles"], cur["policySets"]
            raw.setdefault("profiles", cur["profiles"])
            raw.setdefault("policySets", cur["policySets"])
            raw.update(out)
            raw = radius_ordered(raw)
            os.makedirs(os.path.dirname(fp("radius.yaml")) or ".", exist_ok=True)
            if _radius_write(sess, "radius.yaml", icc_radius.HEAD, raw, "; ".join(what)):
                if "profiles" in secs:
                    icc_radius.psk_set(new_psk, {p["id"] for p in profiles if p.get("psk")})
                log("radius", ", ".join(secs), "by", sess["u"])
                return radius_view(sess)
    raise RuntimeError("Git push failed twice, try again.")


def nas_secret_reveal(sess, b):
    if not can_manage(sess):
        raise PermissionError("Only administrators can read NAS shared secrets.")
    dev = str(b.get("device") or "")
    v = icc_radius.nas_secrets_load().get(dev)
    if not v:
        raise ValueError("This device has no shared secret stored in ICC.")
    log("radius", "NAS shared secret of", dev, "shown to", sess["u"])
    return {"device": dev, "secret": v}


def radius_psk_reveal(sess, b):
    if not can_manage(sess):
        raise PermissionError("Only administrators can read identity PSKs.")
    pid = str(b.get("profile") or "")
    v = icc_radius.psk_load().get(pid)
    if not v:
        raise ValueError("This profile has no PSK yet.")
    log("radius", "PSK of profile", pid, "shown to", sess["u"])
    return {"profile": pid, "psk": v}


def radius_device_save(sess, b):
    if not can_manage(sess):
        raise PermissionError("Only administrators can change RADIUS settings.")
    device = str(b.get("device") or "")
    for attempt in (1, 2):
        with git_write:
            repo_sync(force=True)
            if device not in radius_devices():
                raise ValueError("Pick a device from the inventory.")
            raw = load_yaml("radius-devices.yaml")
            raw = raw if isinstance(raw, dict) else {}
            devs = icc_radius.normalize_devices(raw)["devices"]
            val = icc_radius.validate_device(b, set(icc_radius.all_profiles(radius_cfg())))
            if val == {"enabled": True}:
                devs.pop(device, None)
            else:
                devs[device] = val
            raw["devices"] = dict(sorted(devs.items()))
            desc = ("off" if not val["enabled"] else "on") + (f", profile {val['profile']}" if val.get("profile") else "") + (f", VLAN {val['vlan']}" if val.get("vlan") else "")
            os.makedirs(os.path.dirname(fp("radius-devices.yaml")) or ".", exist_ok=True)
            if _radius_write(sess, "radius-devices.yaml", icc_radius.DEV_HEAD, raw, f"{device} RADIUS {desc}"):
                return radius_view(sess, device)
    raise RuntimeError("Git push failed twice, try again.")


def radius_test(b):
    """which rule matches? b: {method: eap-tls|mab, device | mac, nas, ssid} -> the agent's decision for a valid
    certificate of that device (EAP-TLS) or a MAB request from that MAC"""
    bundle, _ = radius_bundle()
    method = str(b.get("method") or "eap-tls")
    nas, ssid = str(b.get("nas") or ""), str(b.get("ssid") or "")
    if method == "mab":
        mac = icc_radius.pol.norm_mac(b.get("mac")) or (bundle["devices"].get(str(b.get("device") or "")) or {}).get("mac", "")
        if not mac:
            raise ValueError("Give a MAC address (or an endpoint that has one).")
        d = icc_radius_policy.decide(bundle, {"method": "mab", "mac": mac, "user": mac, "nas": nas, "ssid": ssid})
    else:
        device = str(b.get("device") or "")
        if device not in bundle["devices"]:
            raise ValueError("Pick a device.")
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        valid = any(c.get("device") == device and c.get("status") == "active" and str(c.get("notAfter") or "") > now for c in bundle["certs"].values())
        fake = "f" * 40
        bundle["certs"][fake] = {"device": device, "status": "active", "notAfter": "9999-12-31T00:00:00Z", "kind": "client"}
        d = icc_radius_policy.decide(bundle, {"method": "eap-tls", "serial": fake, "nas": nas, "ssid": ssid})
        d["validCert"] = valid  # the rule is for a valid certificate; without one the real login is refused
    d.pop("serial", None)
    if "Tunnel-Password" in d["reply"]:  # the tester shows where a PSK goes, not the PSK
        d["reply"] = {k: (["psk-mode=ascii", "psk=••••••••"] if k == "Cisco-AVPair" else "••••••••") if k in ("Cisco-AVPair", "Aruba-MPSK-Passphrase", "Tunnel-Password") else v
                      for k, v in d["reply"].items()}
    return d


def radius_server_cert(b):
    """an agent's CSR -> server certificate for ICC_RADIUS_SERVER_NAME (EKU serverAuth); ICC picks the names, not the CSR"""
    if not icc_pki.configured():
        raise ValueError("The certificate authority is not configured.")
    agent = re.sub(r"[^A-Za-z0-9._-]", "", str(b.get("agent") or ""))[:63] or "agent"
    name = icc_radius.SERVER_NAME or "radius"
    csr = str(b.get("csr") or "").strip()
    icc_pki.csr_info(csr)  # valid + self-signed (proves the agent holds the key)
    pem = icc_pki.sign(csr + "\n", name, [name], icc_radius.SERVER_CERT_DAYS, kind="server")
    info = icc_pki.cert_info(pem)
    rec = dict(icc_pki.record(info, pem, "", "agent", f"radius-agent:{agent}"), kind="server", agent=agent)
    _pki_commit(RADIUS_SYSTEM, rec, f"server certificate {info['serial']} for RADIUS agent {agent} ({name}, until {info['notAfter'][:10]})")
    try:  # the agent re-keyed itself: the ICC-requested renewal flag is done
        os.remove(radius_server_renew_flag(agent))
    except OSError:
        pass
    chain = icc_pki.cached("intermediate.crt").decode()
    return {"pem": pem, "chain": [chain] if chain else [], "notAfter": info["notAfter"], "serial": info["serial"]}


# ------------------------------------------------------------------ endpoints + self-service onboarding (BYOD, see icc_onboard.py)
ONBOARD_SYSTEM = {"u": "onboarding", "n": "Onboarding"}


def onboard_cfg():
    return icc_onboard.settings(load_yaml("radius.yaml"))


def _endpoints_raw():
    raw = load_yaml("endpoints.yaml")
    raw = raw if isinstance(raw, dict) else {}
    raw["endpoints"] = [x for x in (raw.get("endpoints") or []) if isinstance(x, dict) and x.get("id")]
    return raw


def _endpoints_write(sess, raw, what, extra=()):
    os.makedirs(os.path.dirname(fp("endpoints.yaml")) or ".", exist_ok=True)
    payload = {"endpoints": raw["endpoints"]}
    if raw.get("groups"):
        payload["groups"] = raw["groups"]
    with open(fp("endpoints.yaml"), "w", encoding="utf-8") as fh:
        fh.write(icc_onboard.HEAD + yaml.safe_dump(payload, sort_keys=False, allow_unicode=True, width=200))
    changelog_add(sess, f"Endpoints: {what} (via ICC).")
    return commit_push(sess, f"endpoints: {what} (by {sess['u']} via ICC)", [rp("endpoints.yaml"), rp("changelog.md"), *extra])


def onboard_url(token):
    return (PUBLIC_URL or "") + "/onboard/#" + token


def _manage_guard(sess):
    if not can_manage(sess):
        raise PermissionError("Only administrators can manage endpoints.")


def endpoints_view(sess):
    certs = pki_records()
    eraw = load_yaml("endpoints.yaml")
    groups = groups_norm(eraw.get("groups") if isinstance(eraw, dict) else None)
    out = []
    for e in endpoints():
        cs = [c for c in certs if c.get("device") == e["id"]]
        act = [c for c in cs if c["state"] == "active"]
        out.append({**{k: e.get(k, "") for k in ("id", "name", "owner", "platform", "site", "status", "createdAt", "createdBy", "enrolledAt", "enrolledVia", "group", "mac")},
                    "link": icc_onboard.link_state(e["id"]), "certs": len(cs), "activeCerts": len(act),
                    "notAfter": max((c.get("notAfter") or "" for c in act), default="")})
    return {"enabled": icc_pki.enabled(), "configured": icc_pki.configured(), "canManage": can_manage(sess),
            "scep": icc_onboard.scep_enabled(), "settings": onboard_cfg(), "platforms": icc_onboard.PLATFORMS,
            "serverName": icc_radius.SERVER_NAME, "file": rp("endpoints.yaml"), "endpoints": out, "groups": groups,
            "sites": [s.get("id") for s in inventory().get("sites") or [] if s.get("id")]}


def _ep_macs(raw):
    return {icc_radius.pol.norm_mac(e.get("mac")): e["id"] for e in raw["endpoints"] if icc_radius.pol.norm_mac(e.get("mac"))}


def endpoint_create(sess, b):
    """mode "link" (default): an onboarding link for EAP-TLS; mode "mab": a MAC address only (MAB / iPSK), no link"""
    _manage_guard(sess)
    mab = b.get("mode") == "mab"
    if not mab and not icc_pki.configured():
        raise ValueError("The certificate authority is not configured, endpoints cannot get certificates yet.")
    for attempt in (1, 2):
        with git_write:
            repo_sync(force=True)
            raw = _endpoints_raw()
            macs = _ep_macs(raw)
            mac = icc_onboard.validate_mac(b.get("mac"), macs)
            if mab and not mac:
                raise ValueError("Give the endpoint's MAC address.")
            bb = dict(b)
            if mab and not str(b.get("name") or "").strip():
                bb["name"] = mac
            ep = icc_onboard.validate_endpoint(bb, set(radius_devices()))
            if mac:
                ep["mac"] = mac
            group = str(b.get("group") or "")
            if group:
                if group not in {g["id"] for g in _safe_groups(raw.get("groups"))}:
                    raise ValueError("Pick an existing identity group.")
                ep["group"] = group
            ep.update(status="mab" if mab else "pending", createdAt=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), createdBy=sess["u"])
            raw["endpoints"].append(ep)
            desc = f"added {ep['id']} ({ep['name']}{', ' + ep['owner'] if ep['owner'] else ''}, " + (f"MAB {mac})" if mab else f"{ep['platform']})")
            if _endpoints_write(sess, raw, desc):
                log("endpoint added", ep["id"], "by", sess["u"])
                if mab:
                    return {"endpoint": ep, "view": endpoints_view(sess)}
                cfg = onboard_cfg()
                tok = icc_onboard.new_link(ep["id"], cfg["linkDays"], sess["u"])
                return {"endpoint": ep, "link": onboard_url(tok), "expiresDays": cfg["linkDays"], "view": endpoints_view(sess)}
    raise RuntimeError("Git push failed twice, try again.")


def _endpoint_apply(raw, ep, b):
    """apply an edit (name, owner, system, MAC address, identity group; each optional) to endpoint ep of raw
    -> list of what changed"""
    eid, ch = ep["id"], []
    if "name" in b:
        name = re.sub(r"[\x00-\x1f]", "", str(b.get("name") or "")).strip()[:80]
        if not name:
            raise ValueError(f"{eid}: the name cannot be empty.")
        if name != ep.get("name"):
            ep["name"] = name
            ch.append("name")
    if "owner" in b:
        owner = re.sub(r"[\x00-\x1f]", "", str(b.get("owner") or "")).strip()[:80]
        if owner != (ep.get("owner") or ""):
            ep["owner"] = owner
            ch.append("owner")
    if "platform" in b and b.get("platform") != ep.get("platform"):
        if b.get("platform") not in icc_onboard.PLATFORMS:
            raise ValueError("platform")
        ep["platform"] = b["platform"]
        ch.append("system")
    if "mac" in b:
        mac = icc_onboard.validate_mac(b.get("mac"), _ep_macs(raw), own=eid)
        if mac != icc_radius.pol.norm_mac(ep.get("mac")):
            if mac:
                ep["mac"] = mac
            else:
                ep.pop("mac", None)
            ch.append(f"MAC {mac or 'removed'}")
    if "group" in b:
        group = str(b.get("group") or "")
        if group and group not in {g["id"] for g in _safe_groups(raw.get("groups"))}:
            raise ValueError("Pick an existing identity group.")
        if group != (ep.get("group") or ""):
            if group:
                ep["group"] = group
            else:
                ep.pop("group", None)
            ch.append(f"group {group or 'none'}")
    return ch


def endpoint_update(sess, b):
    """edit an endpoint: name, owner, MAC address, identity group, system"""
    _manage_guard(sess)
    eid = str(b.get("id") or "")
    for attempt in (1, 2):
        with git_write:
            repo_sync(force=True)
            raw = _endpoints_raw()
            ep = next((e for e in raw["endpoints"] if e["id"] == eid), None)
            if not ep:
                raise LookupError("No such endpoint.")
            ch = _endpoint_apply(raw, ep, b)
            if not ch:
                return {"view": endpoints_view(sess)}
            if _endpoints_write(sess, raw, f"{eid}: {', '.join(ch)}"):
                return {"view": endpoints_view(sess)}
    raise RuntimeError("Git push failed twice, try again.")


def endpoints_save(sess, b):
    """the one Save of the Endpoints page: identity group tree, group assignments, endpoint edits and the onboarding
    settings, all in one commit. b: {groups?, assign?: {id: group}, edits?: {id: {name, owner, mac, platform}},
    settings?}; a missing key leaves that part as it is, assign only touches the endpoints it names."""
    _manage_guard(sess)
    groups = groups_norm(b.get("groups")) if b.get("groups") is not None else None
    settings = icc_onboard.validate_settings(b.get("settings")) if b.get("settings") is not None else None
    assign = b.get("assign") if isinstance(b.get("assign"), dict) else {}
    edits = b.get("edits") if isinstance(b.get("edits"), dict) else {}
    for attempt in (1, 2):
        with git_write:
            repo_sync(force=True)
            raw = _endpoints_raw()
            by_id = {e["id"]: e for e in raw["endpoints"]}
            what, extra = [], []
            if groups is not None and groups != _safe_groups(raw.get("groups")):
                raw["groups"] = groups
                what.append(f"{len(groups)} identity group(s)")
            gids = {g["id"] for g in _safe_groups(raw.get("groups"))}
            moved = 0
            for e in raw["endpoints"]:
                if e["id"] in assign:
                    g = str(assign[e["id"]] or "").strip()
                    if g and g not in gids:
                        raise ValueError(f"{e['id']}: pick an existing identity group.")
                    if g != (e.get("group") or ""):
                        moved += 1
                        if g:
                            e["group"] = g
                        else:
                            e.pop("group", None)
                elif e.get("group") and e["group"] not in gids:  # its group was deleted
                    e.pop("group", None)
                    moved += 1
            if moved:
                what.append(f"{moved} group assignment(s)")
            for eid, ed in edits.items():
                ep = by_id.get(str(eid))
                if not ep:
                    raise LookupError(f"No endpoint {eid}.")
                if not isinstance(ed, dict):
                    raise ValueError("edits")
                ch = _endpoint_apply(raw, ep, {k: v for k, v in ed.items() if k in ("name", "owner", "mac", "platform", "group")})
                if ch:
                    what.append(f"{eid}: {', '.join(ch)}")
            if settings is not None:
                rad = load_yaml("radius.yaml")
                rad = rad if isinstance(rad, dict) else {}
                if onboard_cfg() != settings:
                    rad["onboarding"] = settings
                    os.makedirs(os.path.dirname(fp("radius.yaml")) or ".", exist_ok=True)
                    with open(fp("radius.yaml"), "w", encoding="utf-8") as fh:
                        fh.write(icc_radius.HEAD + yaml.safe_dump(radius_ordered(rad), sort_keys=False, allow_unicode=True, width=200))
                    extra.append(rp("radius.yaml"))
                    what.append(f"onboarding: SSID {settings['ssid'] or '(none)'}, wired {'on' if settings['wired'] else 'off'}, links {settings['linkDays']} d")
            if not what:
                return endpoints_view(sess)
            if _endpoints_write(sess, raw, "; ".join(what), extra):
                return endpoints_view(sess)
    raise RuntimeError("Git push failed twice, try again.")


def endpoint_link(sess, b):
    _manage_guard(sess)
    eid = str(b.get("id") or "")
    with git_lock:
        repo_sync()
        if eid not in {e["id"] for e in endpoints()}:
            raise LookupError("No such endpoint.")
    cfg = onboard_cfg()
    if b.get("revoke") is True:
        icc_onboard.drop_link(eid)
        return {"view": endpoints_view(sess)}
    tok = icc_onboard.new_link(eid, cfg["linkDays"], sess["u"])
    log("endpoint link", eid, "by", sess["u"])
    return {"link": onboard_url(tok), "expiresDays": cfg["linkDays"], "view": endpoints_view(sess)}


def endpoint_delete(sess, b):
    """remove an endpoint: revoke its active certificates, drop its link and its RADIUS settings"""
    _manage_guard(sess)
    if b.get("confirm") is not True:
        raise ValueError("Confirm the removal.")
    eid = str(b.get("id") or "")
    with git_write:
        repo_sync(force=True)
        if eid not in {e["id"] for e in endpoints()}:
            raise LookupError("No such endpoint.")
        active = [c for c in pki_records() if c.get("device") == eid and c["state"] == "active"]
    for c in active:
        pki_revoke(sess, {"serial": c["serial"], "reason": "cessationOfOperation", "confirm": True})
    for attempt in (1, 2):
        with git_write:
            repo_sync(force=True)
            raw = _endpoints_raw()
            raw["endpoints"] = [e for e in raw["endpoints"] if e.get("id") != eid]
            extra = []
            rd = load_yaml("radius-devices.yaml")
            if isinstance(rd, dict) and isinstance(rd.get("devices"), dict) and eid in rd["devices"]:
                rd["devices"].pop(eid)
                with open(fp("radius-devices.yaml"), "w", encoding="utf-8") as fh:
                    fh.write(icc_radius.DEV_HEAD + yaml.safe_dump(rd, sort_keys=False, allow_unicode=True, width=200))
                extra.append(rp("radius-devices.yaml"))
            if _endpoints_write(sess, raw, f"removed {eid}" + (f", revoked {len(active)} certificate(s)" if active else ""), extra):
                icc_onboard.drop_link(eid)
                log("endpoint removed", eid, "by", sess["u"])
                return {"view": endpoints_view(sess)}
    raise RuntimeError("Git push failed twice, try again.")


def onboard_settings_save(sess, b):
    _manage_guard(sess)
    val = icc_onboard.validate_settings(b.get("value"))
    for attempt in (1, 2):
        with git_write:
            repo_sync(force=True)
            raw = load_yaml("radius.yaml")
            raw = raw if isinstance(raw, dict) else {}
            raw["onboarding"] = val
            os.makedirs(os.path.dirname(fp("radius.yaml")) or ".", exist_ok=True)
            if _radius_write(sess, "radius.yaml", icc_radius.HEAD, raw, f"onboarding: SSID {val['ssid'] or '(none)'}, wired {'on' if val['wired'] else 'off'}, links {val['linkDays']} d"):
                return endpoints_view(sess)
    raise RuntimeError("Git push failed twice, try again.")


def onboard_record(eid, pem, via):
    """a certificate for an endpoint was issued (SCEP notify, Windows CSR, PKCS#12): record it, mark the endpoint enrolled,
    close the link and revoke the endpoint's older certificates (superseded)."""
    info = icc_pki.cert_info(pem)
    for attempt in (1, 2):
        with git_write:
            repo_sync(force=True)
            raw = _endpoints_raw()
            ep = next((e for e in raw["endpoints"] if e["id"] == eid), None)
            if not ep:
                raise LookupError("endpoint gone")
            older = [c for c in pki_records() if c.get("device") == eid and c["state"] == "active" and c["serial"] != info["serial"]]
            rec = icc_pki.record(info, pem, eid, via, f"onboarding:{ep.get('owner') or eid}")
            path = rp(f"{PKI_DIR}/{rec['serial']}.yaml")
            os.makedirs(os.path.dirname(os.path.join(REPO_DIR, path)), exist_ok=True)
            with open(os.path.join(REPO_DIR, path), "w", encoding="utf-8") as fh:
                fh.write("# Issued by the ICC certificate authority (self-service onboarding). Public data only: no private keys.\n"
                         + yaml.safe_dump(rec, sort_keys=False, allow_unicode=True, width=200))
            ep.update(status="enrolled", enrolledAt=rec["issuedAt"], enrolledVia=via)
            if _endpoints_write(ONBOARD_SYSTEM, raw, f"{eid} enrolled ({via}), certificate {info['serial']} until {info['notAfter'][:10]}", [path]):
                break
    else:
        raise RuntimeError("Git push failed twice; the certificate exists in the CA but its record was not saved.")
    icc_onboard.consume(eid)
    log("endpoint enrolled", eid, via, info["serial"])
    for c in older:
        try:
            pki_revoke(ONBOARD_SYSTEM, {"serial": c["serial"], "reason": "superseded", "confirm": True}, system=True)
        except Exception as ex:  # noqa: BLE001
            log("onboarding: revoking superseded", c["serial"], "failed:", ex)
    return rec


def onboard_scep_notify(pem):
    """step-ca NOTIFYING webhook: the SCEP certificate. Accepted only when it chains to our CA, names an endpoint whose
    SCEP enrollment is under way and is not on record yet (the webhook call itself is not authenticated)."""
    info = icc_pki.cert_info(pem)
    eid = next((s[len("uri:urn:icc:device:"):] for s in info["sans"] if s.startswith("uri:urn:icc:device:")), "")
    if not eid or not icc_onboard.scep_pending(eid) or not icc_onboard.verify_chain(pem):
        log("onboarding webhook: ignored certificate", info["serial"], eid or "(no endpoint)")
        return
    with git_lock:
        repo_sync()
        if any(c["serial"] == info["serial"] for c in pki_records()):
            return
    onboard_record(eid, pem, "scep")


def _onboard_ep(token):
    eid = icc_onboard.lookup(token)
    if not eid:
        return None, None
    with git_lock:
        repo_sync()
        ep = next((e for e in endpoints() if e.get("id") == eid), None)
    return eid, ep


def _ca_pems():
    root = icc_pki.public_file("root.crt")[0].decode()
    inter = icc_pki.cached("intermediate.crt").decode()
    if not root or not inter:
        raise RuntimeError("The certificate authority has not answered yet, try again in a minute.")
    return root, inter


def onboard_public(action, b):
    """the public onboarding page (no session; the link's token is the credential)"""
    eid, ep = _onboard_ep(str(b.get("token") or ""))
    if not ep:
        raise LookupError("This onboarding link is not valid any more (used, expired or replaced). Ask your administrator for a new one.")
    cfg, org = onboard_cfg(), instance_name()
    st = icc_onboard.link_state(eid)
    if action == "info":
        root = icc_pki.public_file("root.crt")[0]
        return {"endpoint": {k: ep.get(k, "") for k in ("id", "name", "owner", "platform")}, "org": org, "ssid": cfg["ssid"], "hidden": cfg["hidden"],
                "wired": cfg["wired"], "help": cfg["help"], "serverName": icc_radius.SERVER_NAME, "expires": st.get("expires", ""),
                "scep": icc_onboard.scep_enabled(), "scepStarted": st.get("scepStarted", False),
                "platforms": {k: v for k, v in icc_onboard.PLATFORMS.items() if k in icc_onboard.ONBOARD_PLATFORMS},
                "rootSha256": icc_onboard.thumb(root.decode(), "sha256") if root else "",
                "rootName": icc_onboard.root_name(root.decode()) if root else "", "certDays": cfg["certDays"]}
    if not icc_pki.configured():
        raise RuntimeError("The certificate authority is not configured.")
    root, inter = _ca_pems()
    server = icc_radius.SERVER_NAME or "radius"
    if action == "apple":
        plat = "macos" if b.get("platform") == "macos" else "ios"
        epp = dict(ep, platform=plat)
        if icc_onboard.scep_enabled():
            ch = icc_onboard.add_challenge(eid)
            prof = icc_onboard.apple_profile(epp, cfg, server, root, inter, org, PUBLIC_URL, scep_url=(PUBLIC_URL or "") + "/scep/" + icc_onboard.SCEP_PROVISIONER,
                                             challenge=ch)
            via = None
        else:
            pw = icc_onboard.password()
            pem, p12 = icc_pki.keygen(eid, icc_onboard.endpoint_sans(eid), pw, cfg["certDays"], legacy=True)
            onboard_record(eid, pem, "profile-p12")
            prof = icc_onboard.apple_profile(epp, cfg, server, root, inter, org, PUBLIC_URL, p12=p12, p12_password=pw)
            via = "profile-p12"
        t = icc_onboard.ticket(f"{eid}.mobileconfig", "application/x-apple-aspen-config", prof)
        return {"url": "/papi/onboard/dl/" + t, "enrolled": bool(via)}
    if action == "windows":
        script = icc_onboard.windows_script(ep, cfg, server, root, inter, org, PUBLIC_URL or "", str(b.get("token")), st.get("expires", "")[:10])
        t = icc_onboard.ticket(f"onboard-{eid}.ps1", "application/octet-stream", script.replace("\n", "\r\n").encode("utf-8-sig"))
        return {"url": "/papi/onboard/dl/" + t}
    if action == "csr":
        csr = icc_onboard.csr_for_endpoint(eid, str(b.get("csr") or "").strip())
        pem = icc_pki.sign(csr, eid, icc_pki.step_sans(icc_onboard.endpoint_sans(eid)), cfg["certDays"])
        onboard_record(eid, pem, "windows-csr")
        return {"pem": pem, "chain": [inter], "root": root}
    if action == "p12":
        pw = icc_onboard.password()
        pem, p12 = icc_pki.keygen(eid, icc_onboard.endpoint_sans(eid), pw, cfg["certDays"], legacy=True)
        onboard_record(eid, pem, "p12")
        t = icc_onboard.ticket(f"{eid}.p12", "application/x-pkcs12", p12, uses=3)  # a phone browser may ask, block or lose the first download
        return {"url": "/papi/onboard/dl/" + t, "password": pw, "identity": eid, "serverName": server, "ssid": cfg["ssid"],
                "rootUrl": "/pki/root.crt"}
    raise ValueError("action")


# ------------------------------------------------------------------ config files + history (read-only in the UI)
def changelog_add(sess, text):
    """add a high-level line at the top of the changelog (same format as the agent writes)"""
    f = fp("changelog.md")
    try:
        cur = open(f, encoding="utf-8").read()
    except FileNotFoundError:
        cur = "# Changelog\n\n"
    line = f"- **{sess['n']}** — `{time.strftime('%Y-%m-%d %H:%M:%SZ', time.gmtime())}` — {clean(text, 900)}\n"
    k = cur.find("\n- **")
    cur = cur[:k + 1] + line + cur[k + 1:] if k >= 0 else cur.rstrip("\n") + "\n\n" + line
    os.makedirs(os.path.dirname(f), exist_ok=True)
    open(f, "w", encoding="utf-8").write(cur)


def site_name(sid):
    return next((str(x.get("name") or sid) for x in inventory()["sites"] if x.get("id") == sid), sid)


def config_files():
    base = [("Instance settings", rp("icc.yaml"), "Name, links, AI house rules, Kubernetes/capacity hints"),
            ("Site structure", rp("structure.yaml"), "Regions, sites, buildings, floors"),
            ("Inventory", rp("inventory.yaml"), "Hosts, VMs, devices, services, probes, Grafana links"),
            ("Networks (IPAM)", rp("networks.yaml"), "VLANs, subnets, DHCP scopes, reservations, UniFi controllers"),
            ("Planner", rp("planner.md"), "Tasks (editable in the Planner)"),
            ("Changelog", rp("changelog.md"), "Infrastructure changes, newest first"),
            ("Docs", DOCS_DIR or rp("docs"), "Documentation pages (Markdown, shown on the Docs page)"),
            ("User settings", rp("settings/users"), "Per-user settings (theme, time zone)"),
            ("Hermes folders", rp("settings/hermes"), "Per-user chat folders/projects and their instructions"),
            ("Access", rp("access.yaml"), "Roles, AI access and what the AI agent may use (Access page)"),
            ("RADIUS policy", rp("radius.yaml"), "RADIUS rules, NAS clients and defaults (Policy page)"),
            ("RADIUS device settings", rp("radius-devices.yaml"), "Per-device RADIUS settings (RADIUS tab on inventory items)"),
            ("Network device groups", rp("netgroups.yaml"), "Groups of network devices and NAS clients (Policy › Network devices)"),
            ("Endpoints", rp("endpoints.yaml"), "Phones, laptops and MAC addresses, their identity groups (Policy › Endpoints)"),
            ("Certificate templates", rp("cert-templates.yaml"), "Validity and names for new certificates (Policy › Certificate authority)")]
    for x in icc_cfg().get("configFiles") or []:  # extra repo paths to show (e.g. Helm values of the platform)
        if x.get("path"):
            base.append((str(x.get("name") or x["path"]), str(x["path"]).strip("/"), str(x.get("desc") or "")))
    return base


def git_history(path, n):
    sep = "\x1f"
    raw = _git("log", f"-{int(n)}", f"--format=%H{sep}%an{sep}%ae{sep}%aI{sep}%s{sep}%(trailers:key=Requested-by,valueonly,separator=%x2C)", "--", path, check=False)
    out = []
    for line in raw.splitlines():
        parts = line.split(sep)
        if len(parts) < 6:
            continue
        h, an, ae, at, subj, req = parts[:6]
        out.append({"sha": h[:10], "author": an, "email": ae, "date": at, "subject": subj, "requestedBy": req.strip(), "url": commit_url(h)})
    return out


# ------------------------------------------------------------------ audit (sign-ins) + admin activity
def audit(ev, login, name="", ip="", why=""):
    rec = {"t": time.time(), "ev": ev, "login": login, "name": name, "ip": ip, "why": why}
    try:
        with audit_lock:
            with open(AUDIT_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if os.path.getsize(AUDIT_FILE) > 4 * 1024 * 1024:
                lines = open(AUDIT_FILE, encoding="utf-8").readlines()
                with open(AUDIT_FILE + ".tmp", "w", encoding="utf-8") as f:
                    f.writelines(lines[len(lines) // 2:])
                os.replace(AUDIT_FILE + ".tmp", AUDIT_FILE)
    except Exception as ex:
        log("audit", repr(ex))


def read_audit(n=3000):
    try:
        with audit_lock:
            lines = open(AUDIT_FILE, encoding="utf-8").readlines()[-n:]
    except FileNotFoundError:
        return []
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except ValueError:
            pass
    return out


PORTAL_LOGIN_RE = re.compile(r"\(by ([\w.@-]+) via ICC\)|^(?:settings|hermes folders): ([\w.@-]+) ")
REQ_RE = re.compile(r"^(.*?)\s*\(([\w.@-]+)\)\s*(?:via .*)?$")
_act_cache = {}


def commit_actor(an, ae, subj, req):
    if ae == GIT_EMAIL and an.endswith(" via ICC"):
        m = PORTAL_LOGIN_RE.search(subj)
        return {"name": an[:-8], "login": (m.group(1) or m.group(2)) if m else "", "via": "portal"}
    if req:
        r0 = req.split(",")[0].strip()
        m = REQ_RE.match(r0)
        return {"name": m.group(1) if m else r0, "login": m.group(2) if m else "", "via": "hermes"}
    if (AGENT_EMAIL and ae == AGENT_EMAIL) or an.lower().startswith(assistant_name().lower()):
        return {"name": f"{assistant_name()} (AI)", "login": "", "via": "agent"}
    return {"name": an, "login": "", "via": "git"}


def git_activity(n=600):
    head = _git("rev-parse", "HEAD", check=False).strip()
    if _act_cache.get("head") == head:
        return _act_cache["rows"]
    sep, rs = "\x1f", "\x1e"
    raw = _git("log", f"-{int(n)}", "--name-only", f"--format={rs}%H{sep}%an{sep}%ae{sep}%aI{sep}%s{sep}%(trailers:key=Requested-by,valueonly,separator=%x2C)", check=False)
    rows = []
    for rec in raw.split(rs)[1:]:
        head_line, _, files = rec.partition("\n")
        parts = head_line.split(sep)
        if len(parts) < 6:
            continue
        h, an, ae, at, subj, req = parts[:6]
        paths = [x for x in files.splitlines() if x.strip()]
        areas = sorted({x.split("/")[0] if "/" in x else x for x in paths})
        rows.append({"type": "change", "t": at, "sha": h[:10], "subject": subj, "author": an, "requestedBy": req.strip(),
                     "areas": areas[:6], "files": len(paths), "url": commit_url(h), **commit_actor(an, ae, subj, req.strip())})
    _act_cache.update(head=head, rows=rows)
    return rows


# ------------------------------------------------------------------ per-user settings (Git)
PREF_KEYS = {"theme": ("dark", "light"), "tz": None, "scope": None}
LOGIN_RE = re.compile(r"^[a-z0-9._@-]{1,64}$")


def user_file(user, kind):
    if not LOGIN_RE.fullmatch(user):
        raise ValueError("login")
    return rp(f"settings/{kind}/{user}.yaml")


AVATAR_MAX = 200_000
AVATAR_MAGIC = {b"\xff\xd8\xff": "jpg", b"\x89PNG\r\n\x1a\n": "png", b"RIFF": "webp"}


def avatar_path(user):
    """profile picture of a login: settings/users/<login>.jpg|png|webp in the config repo -> (repo path, ext) or (None, None)"""
    base = user_file(user, "users")[:-5]
    for ext in ("jpg", "png", "webp"):
        if os.path.isfile(os.path.join(REPO_DIR, f"{base}.{ext}")):
            return f"{base}.{ext}", ext
    return None, None


def avatar_ver(user):
    p, _ = avatar_path(user)
    return hashlib.sha1(open(os.path.join(REPO_DIR, p), "rb").read()).hexdigest()[:10] if p else None


def save_avatar(sess, data_url):
    """data URL from the browser (already cropped/scaled to a square) -> commit; '' removes the picture"""
    base = user_file(sess["u"], "users")[:-5]
    raw, ext = b"", None
    if data_url:
        m = re.fullmatch(r"data:image/(jpeg|png|webp);base64,([A-Za-z0-9+/=]+)", str(data_url))
        if not m:
            raise ValueError("picture must be a JPEG, PNG or WebP data URL")
        raw = base64.b64decode(m.group(2))
        if len(raw) > AVATAR_MAX:
            raise ValueError("picture too large (max 200 kB after scaling)")
        ext = next((e for magic, e in AVATAR_MAGIC.items() if raw.startswith(magic)), None)
        if not ext or (ext == "webp" and raw[8:12] != b"WEBP"):
            raise ValueError("not a JPEG, PNG or WebP image")
    with git_write:
        repo_sync(force=True)
        paths = [f"{base}.{e}" for e in ("jpg", "png", "webp")]
        for p in paths:
            if os.path.exists(os.path.join(REPO_DIR, p)):
                os.remove(os.path.join(REPO_DIR, p))
        if raw:
            os.makedirs(os.path.dirname(os.path.join(REPO_DIR, base)), exist_ok=True)
            with open(os.path.join(REPO_DIR, f"{base}.{ext}"), "wb") as f:
                f.write(raw)
        tracked = [x for x in _git("ls-files", "--", *paths).split("\n") if x]
        touched = sorted(set(tracked + ([f"{base}.{ext}"] if raw else [])))
        ok = commit_push(sess, f"settings: {sess['u']} - {'profile picture' if raw else 'profile picture removed'}", touched) if touched else True
    return ok


def read_prefs(user):
    try:
        return yaml.safe_load(open(os.path.join(REPO_DIR, user_file(user, "users")), encoding="utf-8")) or {}
    except FileNotFoundError:
        return {}


def save_prefs(sess, body):
    new = {}
    for k, allowed in PREF_KEYS.items():
        if k not in body:
            continue
        v = body[k]
        if k == "theme" and v not in allowed:
            raise ValueError("theme")
        if k == "tz" and not re.fullmatch(r"[A-Za-z_]+(/[A-Za-z0-9_+-]+){0,2}|UTC", str(v)):
            raise ValueError("tz")
        if k == "scope":
            if not isinstance(v, dict) or v.get("k") not in ("all", "region", "site", "building", "floor") or not re.fullmatch(r"[a-z0-9/-]{0,70}", str(v.get("id", ""))):
                raise ValueError("scope")
            v = {"k": v["k"], **({"id": v["id"]} if v.get("id") else {})}
        new[k] = v
    with git_write:
        repo_sync(force=True)
        cur = read_prefs(sess["u"])
        merged = {**cur, **new}
        if merged == cur:
            return cur
        path = user_file(sess["u"], "users")
        os.makedirs(os.path.dirname(os.path.join(REPO_DIR, path)), exist_ok=True)
        with open(os.path.join(REPO_DIR, path), "w", encoding="utf-8") as f:
            f.write(f"# ICC settings of {sess['u']} — written by ICC (Settings drawer)\n" + yaml.safe_dump(merged, sort_keys=True))
        what = ", ".join(f"{k}={v if k != 'scope' else v.get('id', v['k'])}" for k, v in new.items() if cur.get(k) != v)
        commit_push(sess, f"settings: {sess['u']} — {what}", [path])
        return merged


# ------------------------------------------------------------------ Hermes chats: folders (Git) + conversations (volume)
CID_RE = re.compile(r"^[a-z0-9]{8,16}$")


def _udir(user):
    d = os.path.join(CHAT_ROOT, re.sub(r"[^a-z0-9._@-]", "_", user))
    os.makedirs(d, exist_ok=True)
    return d


def load_chat(user, cid):
    if not CID_RE.fullmatch(cid or ""):
        return None
    try:
        with open(os.path.join(_udir(user), cid + ".json"), encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def save_chat(user, c):
    path = os.path.join(_udir(user), c["id"] + ".json")
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False)
    os.replace(path + ".tmp", path)


def _asks(text):
    """the answer ends by asking the user something (a question in its last paragraph) -> input required"""
    t = re.sub(r"```.*?```", "", text, flags=re.S).strip()
    last = re.split(r"\n\s*\n", t)[-1] if t else ""
    return "?" in last[-400:]


def chat_meta(c):
    last = c["messages"][-1] if c.get("messages") else None
    running = bool(last and last.get("role") == "assistant" and last.get("status") in ("queued", "running"))
    j = JOBS.get((last or {}).get("job") or "") if running else None
    # input = the agent waits for you (question/approval) or the run failed; working = running; ready = finished, not read yet
    asks = bool(c.get("unread") and last and last.get("status") == "completed" and _asks(last.get("text") or ""))
    state = "input" if (j and j.get("input")) or asks or (c.get("unread") and last and last.get("status") in ("failed", "interrupted")) else \
        "working" if running else "ready" if c.get("unread") else ""
    now = None
    if running:
        st = (last.get("steps") or [])
        cur = st[-1] if st and "ok" not in st[-1] else None
        now = {"since": last.get("started") or last.get("ts"), "steps": len(st),
               "doing": (f"{cur['tool']}: {cur.get('preview') or ''}" if cur else "Writing the answer" if last.get("text") else "Thinking")[:140]}
    return {k: c.get(k) for k in ("id", "title", "folder", "pinned", "archived", "created", "updated", "unread")} | {"running": running, "state": state, "asks": asks, "count": len(c.get("messages") or []),
                                         "result": (last or {}).get("result"), "duration": (last or {}).get("duration"), "now": now}


def list_chats(user, q=""):
    out, ql = [], q.lower().strip()
    with chat_lock:
        for fn in os.listdir(_udir(user)):
            if not fn.endswith(".json"):
                continue
            try:
                c = json.load(open(os.path.join(_udir(user), fn), encoding="utf-8"))
            except Exception:
                continue
            if ql and ql not in (c.get("title", "") + " " + " ".join(m.get("text", "") for m in c.get("messages") or [])).lower():
                continue
            out.append(chat_meta(c))
    return sorted(out, key=lambda x: x.get("updated") or 0, reverse=True)


def read_folders(user):
    try:
        d = yaml.safe_load(open(os.path.join(REPO_DIR, user_file(user, "hermes")), encoding="utf-8")) or {}
    except FileNotFoundError:
        d = {}
    return d.get("folders") or []


def validate_folders(fs):
    out, ids = [], set()
    for f in fs:
        fid = str(f.get("id") or "")
        if not CID_RE.fullmatch(fid) or fid in ids:
            raise ValueError("folder id")
        ids.add(fid)
        o = {"id": fid, "name": clean(f.get("name"), 80) or "Untitled"}
        if f.get("parent"):
            o["parent"] = str(f["parent"])
        ins = str(f.get("instructions") or "").strip()[:6000]
        if ins:
            o["instructions"] = ins
        out.append(o)
    byid = {f["id"]: f for f in out}
    for f in out:
        seen, cur, depth = set(), f, 0
        while cur.get("parent"):
            if cur["parent"] not in byid or cur["id"] in seen or depth > 8:
                raise ValueError("folder tree (a folder cannot move into itself)")
            seen.add(cur["id"])
            cur = byid[cur["parent"]]
            depth += 1
    return out


def save_folders(sess, fs, summary):
    with git_write:
        repo_sync(force=True)
        new = validate_folders(fs)
        path = user_file(sess["u"], "hermes")
        os.makedirs(os.path.dirname(os.path.join(REPO_DIR, path)), exist_ok=True)
        with open(os.path.join(REPO_DIR, path), "w", encoding="utf-8") as f:
            f.write(f"# Hermes chat folders/projects of {sess['u']} - written by ICC (Hermes page)\n"
                    "# instructions = system prompt for every chat in the folder (inherited by subfolders)\n"
                    + yaml.safe_dump({"folders": new}, sort_keys=False, allow_unicode=True, width=200))
        commit_push(sess, f"hermes folders: {sess['u']} - {clean(summary, 100)}", [path])
        return new


def folder_instructions(user, fid):
    fs = {f["id"]: f for f in read_folders(user)}
    chain, cur = [], fs.get(fid)
    while cur and len(chain) < 10:
        chain.append(cur)
        cur = fs.get(cur.get("parent"))
    path = " / ".join(f["name"] for f in reversed(chain))
    ins = "\n\n".join(f"[{f['name']}] {f['instructions']}" for f in reversed(chain) if f.get("instructions"))
    return path, ins


def chat_progress(j, force=False):
    """write the run's tool steps and partial answer into its chat message (the UI polls the chat)"""
    if not j.get("chat") or (not force and time.time() - j.get("_saved", 0) < 1):
        return
    j["_saved"] = time.time()
    with chat_lock:
        c = load_chat(j["login"], j["chat"])
        if not c:
            return
        for m in c["messages"]:
            if m.get("job") == j["id"]:
                if j["status"] == "running":
                    m["status"] = "running"
                m["text"] = j.get("output") or ""
                m["steps"] = (j.get("steps") or [])[-120:]
                m["started"] = j.get("started")
                if j.get("eid"):
                    m["eid"] = j["eid"]
                for k in ("todos", "thinking"):
                    if j.get(k):
                        m[k] = j[k]
        c["live"] = time.time()
        save_chat(j["login"], c)


def chat_finished(j):
    if not j.get("chat"):
        return
    with chat_lock:
        c = load_chat(j["login"], j["chat"])
        if not c:
            return
        for m in c["messages"]:
            if m.get("job") == j["id"]:
                m["status"] = j["status"]
                m["text"] = j.get("output") or ""
                m["steps"] = (j.get("steps") or [])[-120:]
                m["duration"] = int((j.get("finished") or time.time()) - (j.get("started") or j.get("created") or time.time()))
                m["started"], m["finished"] = j.get("started"), j.get("finished")
                m.pop("thinking", None)
                m.pop("eid", None)
                if j.get("todos"):
                    m["todos"] = j["todos"]
                if j.get("kind") in ("alarm", "task"):
                    m["result"] = run_result(m["text"]) if j["status"] == "completed" else "failed"
                if j.get("error") and j["status"] != "completed":
                    m["error"] = j["error"][:500]
        c["updated"], c["unread"] = time.time(), True
        save_chat(j["login"], c)


# ------------------------------------------------------------------ Hermes runs
def hermes(method, path, body=None, headers=None, timeout=30):
    if not HERMES:
        raise RuntimeError("no AI agent configured (ICC_HERMES_URL)")
    req = urllib.request.Request(HERMES + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {HERMES_KEY}", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"null")


def notify(text):
    """Hermes webhook route (deliver-only) -> True when it was accepted"""
    if not (NOTIFY_URL and NOTIFY_SECRET):
        return False
    body = json.dumps({"event_type": "icc", "message": text[:1900]}).encode()
    ts = str(int(time.time()))
    req = urllib.request.Request(NOTIFY_URL, data=body, method="POST", headers={
        "Content-Type": "application/json", "X-Webhook-Timestamp": ts, "X-Request-ID": uuid.uuid4().hex,
        "X-Webhook-Signature-V2": hmac.new(NOTIFY_SECRET.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()})
    try:
        urllib.request.urlopen(req, timeout=15).read()
        return True
    except Exception as ex:
        log("notify failed", ex)
        return False


def save_jobs():
    with open(JOBS_FILE + ".tmp", "w") as f:
        json.dump({k: {x: y for x, y in v.items() if x != "events"} for k, v in JOBS.items()}, f)
    os.replace(JOBS_FILE + ".tmp", JOBS_FILE)


APPROVE_LOCK = threading.Lock()
APPROVE_DONE = {}  # prompt id -> "ok" | "failed"


def _pending_approval(st):
    """the run's open approval prompt (canonical pending_controls, else the legacy run store field)"""
    p = next((x for x in st.get("pending_controls") or [] if x.get("kind") == "approval"), None)
    if p:
        return p
    if st.get("status") == "waiting_for_approval" and st.get("approval"):
        a = st["approval"]
        return {"kind": "approval", "prompt_id": a.get("request_id"), "question": a.get("description") or a.get("command"),
                "choices": a.get("choices") or ["once", "deny"]}
    return None


def auto_approve(j, st=None, announce=True):
    """AI-first: answer the run's open approval with its exact identity (request_id + execution_generation).
    Returns True when approved (now or before), False when Hermes refused it: the prompt is then shown in the chat."""
    try:
        st = st or hermes("GET", f"/v1/runs/{j['run_id']}", timeout=8) or {}
    except Exception as ex:  # noqa: BLE001
        log("approve: status failed", j["id"], ex)
        return False
    p = _pending_approval(st)
    if not p:
        return True
    pid = p.get("prompt_id") or p.get("request_id")
    with APPROVE_LOCK:
        if APPROVE_DONE.get(pid):
            return APPROVE_DONE[pid] == "ok"
        APPROVE_DONE[pid] = "busy"
    ch = p.get("choices") or ["once"]
    choice = "session" if "session" in ch else "once"
    gen = st.get("execution_generation", p.get("execution_generation"))
    body = {"request_id": pid, "choice": choice}
    if gen is not None:
        body["execution_generation"] = gen
    try:
        hermes("POST", f"/v1/runs/{j['run_id']}/approval", body, timeout=15)
        ok = True
    except urllib.error.HTTPError as ex:
        detail = ""
        try:
            detail = ex.read().decode("utf-8", "replace")[:300]
        except Exception:  # noqa: BLE001
            pass
        ok = ex.code == 409 and ("already_resolved" in detail or "approval_not_pending" in detail)  # settled meanwhile
        log("approve failed", j["id"], ex.code, detail)
    except Exception as ex:  # noqa: BLE001
        ok = False
        log("approve failed", j["id"], ex)
    with APPROVE_LOCK:
        APPROVE_DONE[pid] = "ok" if ok else "failed"
    if ok and announce:
        _push_event(j, {"event": "approval.request", "command": str(p.get("question") or p.get("command") or "")[:300], "auto_approved": choice})
    return ok


def watch_inputs():
    """poll running runs for pending prompts: clarify questions, and approvals (auto-approved when
    ICC_HERMES_AUTO_APPROVE is on; shown in the chat with buttons when it is off or Hermes refused the auto-approval)"""
    while True:
        time.sleep(3)
        for j in [x for x in list(JOBS.values()) if x.get("status") == "running" and x.get("run_id")]:
            try:
                st = hermes("GET", f"/v1/runs/{j['run_id']}", timeout=8) or {}
            except Exception:  # noqa: BLE001 — run store not reachable / legacy run: keep the last state
                continue
            pend = [p for p in st.get("pending_controls") or [] if p.get("kind") == "clarify"]
            ap = _pending_approval(st)
            if ap and not (AUTO_APPROVE and auto_approve(j, st)):
                pend.append(ap)
            new = None
            if pend:
                p = pend[0]
                new = {"kind": p.get("kind"), "id": p.get("prompt_id") or p.get("request_id"), "gen": st.get("execution_generation", p.get("execution_generation")),
                       "question": str(p.get("question") or (f"{p['description']}: {p.get('command') or ''}" if p.get("description") else p.get("command")) or "")[:4000], "choices": [str(c)[:300] for c in (p.get("choices") or [])][:12]}
            old = j.get("input")
            if (old or {}).get("id") != (new or {}).get("id"):
                j["input"] = new
                _push_event(j, {"event": "input.request", **{k: new[k] for k in ("kind", "question", "choices")}} if new else {"event": "input.settled"})
                if new:
                    chat_progress(j, force=True)


def job_visible(sess, j):
    """a chat belongs to the person who started it; Planner task and alarm runs are shared by everyone with AI access"""
    return j.get("login") == sess["u"] or j.get("kind") in ("task", "alarm")


def public_job(j, sess, full=False):
    keys = ["id", "kind", "title", "user", "status", "created", "started", "finished", "task", "alarm", "run_id"]
    if full:
        keys += ["output", "error", "prompt", "conv"]
    out = {k: j.get(k) for k in keys}
    out["summary"] = (j.get("output") or j.get("error") or "")[:400] if j.get("status") in TERMINAL else ""
    inp = j.get("input") if j.get("status") == "running" else None
    out["input"] = {k: inp[k] for k in ("kind", "question", "choices")} if inp else None
    out["chat"] = j.get("chat") if j.get("login") == sess["u"] else None  # the chat itself opens only for its owner
    return out


def repo_context(name, user):
    """the part of every prompt that tells the agent where the configuration lives and how to change it"""
    where = f"{REPO} (branch {BRANCH}" + (f", directory {CPATH}" if CPATH else "") + ")" if REPO else \
        "the local repository of this ICC instance (no remote configured, so you cannot change it directly: describe the change instead)"
    rules = ((icc_cfg().get("assistant") or {}).get("instructions") or "").strip()
    return (f"ICC instance \"{instance_name()}\" ({PUBLIC_URL or 'no public URL set'}). The configuration is a Git repository: {where}. "
            f"Files: {rp('inventory.yaml')} (hosts/services/probes), {rp('structure.yaml')} (regions/sites/buildings/floors), "
            f"{rp('planner.md')} (tasks), {rp('changelog.md')} (one line per infrastructure change, newest first: "
            "\"- **<who>** — `YYYY-MM-DD HH:MM:SSZ` — <summary> — [Link](<detail page>)\"). "
            f"When you change configuration, edit those files, commit with the trailer \"Requested-by: {name} ({user}) via ICC\" and push. "
            "Record every real infrastructure change in the changelog. Verify what you change."
            + (f"\n\n[House rules of this organisation]\n{rules}" if rules else ""))


TASK_PROMPT = """[ICC Planner — "Execute with {agent}", requested by {name} ({user})]

Execute this task from the Planner:

Area: {section}
Priority: {prio} · Status: {status} · Due: {due} · Owner: {owner}
Task: {title}
Details: {details}

{context}

When finished, update THIS task in the planner: tick it with "done YYYY-MM-DD" and a short result, or set it
to `waiting` with `owner:<person>` and the open question if a decision is needed. End with a short result:
what changed, what was verified, what is left."""

ALARM_PROMPT = """[ICC Alarms — "Check & fix with {agent}", requested by {name} ({user})]

An alarm is active in ICC. Investigate it and fix it.

Alarm: {title}
Priority: {level} · Site: {site} · Kind: {kind}
Reason shown in ICC: {why}
Inventory entry: {entry}

1. Confirm the alarm is real (metrics, ping/HTTP, hypervisor/Kubernetes/GitOps state, logs). If it is a false
   alarm or an inventory/monitoring error, fix the inventory or monitoring instead.
2. Find the root cause before changing anything.
3. Fix it. For anything destructive, costly or needing physical access, add a Planner task (`waiting`,
   `owner:<person>`) with your findings and proposal instead.
4. Verify the alarm is cleared (or explain why it persists).

{context}

End with this report (Markdown, these four headings, short):
### What went wrong
### Diagnosis
### Fix
### Result
Start the Result section with exactly one of: "✅ Resolved", "⚠️ Partly resolved", "❌ Not resolved" or "🙋 Needs you",
then the verified state and anything left (with the Planner task if you created one)."""


SYS_FOLDERS = {"alarms": "Alarms", "tasks": "Planner runs"}   # virtual chat folders for unattended runs
RESULT_RE = re.compile(r"(✅|⚠️|❌|🙋)\s*(Resolved|Partly resolved|Not resolved|Needs you)", re.I)


def run_result(text):
    """'resolved' | 'partial' | 'failed' | 'needs' from the report's Result section"""
    tail = text.split("### Result", 1)[-1] if "### Result" in text else text[-600:]
    m = RESULT_RE.search(tail)
    return {"✅": "resolved", "⚠️": "partial", "❌": "failed", "🙋": "needs"}.get(m.group(1)) if m else None


def run_chat(sess, folder, title, intro):
    """a chat that holds an unattended run (alarm fix / Planner task): intro card + the agent's live answer"""
    c = {"id": secrets.token_hex(6), "title": clean(title, 120), "folder": folder, "pinned": False, "archived": False,
         "created": time.time(), "updated": time.time(), "unread": False,
         "messages": [{"role": "user", "text": intro, "ts": time.time(), "system": True}]}
    with chat_lock:
        save_chat(sess["u"], c)
    return c


def attach_job(sess, c, j):
    with chat_lock:
        c = load_chat(sess["u"], c["id"]) or c
        if not any(m.get("job") == j["id"] for m in c["messages"]):
            c["messages"].append({"role": "assistant", "text": "", "ts": time.time(), "job": j["id"], "status": j["status"]})
        c["updated"] = time.time()
        save_chat(sess["u"], c)


def backfill_run_chats():
    """alarm fixes / Planner runs from before 0.3.1 get their chat in the Alarms / Planner runs folder"""
    changed = False
    for j in list(JOBS.values()):
        if j.get("kind") not in ("alarm", "task") or j.get("chat") or j.get("status") not in TERMINAL or not j.get("login"):
            continue
        a = j.get("alarm") or {}
        intro = (f"**Alarm:** {a.get('title') or j['title']}  \n**Site:** {a.get('site') or '—'}  \n**Reason:** {a.get('why') or '—'}"
                 if j["kind"] == "alarm" else f"**Planner task:** {j['title']}")
        try:
            c = run_chat({"u": j["login"]}, "alarms" if j["kind"] == "alarm" else "tasks", j["title"], intro)
            c["created"] = c["messages"][0]["ts"] = j.get("created") or time.time()
            dur = int((j.get("finished") or 0) - (j.get("started") or 0)) if j.get("finished") and j.get("started") else None
            c["messages"].append({"role": "assistant", "text": j.get("output") or "", "ts": j.get("finished") or time.time(), "job": j["id"],
                                  "status": j["status"], "duration": dur, "result": run_result(j.get("output") or "") if j["status"] == "completed" else "failed",
                                  **({"error": j["error"][:500]} if j.get("error") and j["status"] != "completed" else {})})
            c["updated"] = j.get("finished") or c["created"]
            with chat_lock:
                save_chat(j["login"], c)
            j["chat"], changed = c["id"], True
        except Exception as ex:  # noqa: BLE001
            log("backfill", j.get("id"), ex)
    if changed:
        with jobs_lock:
            save_jobs()


def start_job(kind, sess, title, prompt, conv=None, task=None, alarm=None, chat=None):
    jid = uuid.uuid4().hex[:12]
    j = {"id": jid, "kind": kind, "title": title, "user": sess["n"], "login": sess["u"], "status": "queued",
         "created": time.time(), "started": None, "finished": None, "task": task, "alarm": alarm, "conv": conv, "chat": chat,
         "prompt": prompt, "output": "", "error": "", "events": [], "run_id": None}
    with jobs_lock:
        JOBS[jid] = j
        save_jobs()
    threading.Thread(target=run_job, args=(jid,), daemon=True).start()
    return j


def _push_event(j, ev):
    with jobs_lock:
        j["events"].append(ev)
        if len(j["events"]) > 3000:
            del j["events"][:500]
        jobs_lock.notify_all()


TODO_TOOLS = ("todo", "todo_list", "todo_write")
TODO_RE = re.compile(r'"content"\s*:\s*"((?:[^"\\]|\\.)*)"\s*,\s*"status"\s*:\s*"(\w+)"|"status"\s*:\s*"(\w+)"\s*,\s*"content"\s*:\s*"((?:[^"\\]|\\.)*)"')


def parse_todos(text):
    """the agent's own task list (Hermes todo tool result; may be cut at 500 chars) -> [{text, status}]"""
    out = []
    for m in TODO_RE.finditer(text or ""):
        content, status = (m.group(1), m.group(2)) if m.group(1) is not None else (m.group(4), m.group(3))
        try:
            content = json.loads(f'"{content}"')
        except ValueError:
            pass
        out.append({"text": content[:200], "status": status if status in ("pending", "in_progress", "completed", "cancelled") else "pending"})
    return out[:30]


def run_job(jid):
    j = JOBS[jid]
    if j["kind"] in ("task", "alarm"):  # one unattended run at a time, FIFO
        while True:
            with jobs_lock:
                ahead = [x for x in JOBS.values() if x["kind"] in ("task", "alarm") and x["created"] < j["created"] and x["status"] in ("queued", "running")]
                if not ahead:
                    break
                jobs_lock.wait(10)
    skey = f"icc-chat-{j['login']}-{j['chat']}" if j.get("chat") else f"icc-chat-{j['login']}-{j['conv']}" if j["kind"] == "chat" else f"icc-task-{jid}"
    try:
        r = hermes("POST", "/v1/runs", {"input": j["prompt"]}, headers={"X-Hermes-Session-Key": skey})
        j["run_id"], j["status"], j["started"] = r.get("run_id"), "running", time.time()
        if j.get("chat"):
            with chat_lock:
                c = load_chat(j["login"], j["chat"])
                if c:
                    for m in c["messages"]:
                        if m.get("job") == j["id"]:
                            m["status"] = "running"
                    save_chat(j["login"], c)
    except Exception as ex:
        j.update(status="failed", error=f"AI agent not reachable: {ex}", finished=time.time())
        _push_event(j, {"event": "run.failed", "error": j["error"]})
        _push_event(j, {"event": "job.finished", "status": "failed"})
        with jobs_lock:
            save_jobs()
        chat_finished(j)
        return
    with jobs_lock:
        save_jobs()
    if j["kind"] in ("task", "alarm"):
        notify(f"▶️ **{assistant_name()} started {'fixing an alarm' if j['kind'] == 'alarm' else 'a Planner task'}** (ICC, by {j['user']}): **{j['title']}**")
    stream_job(j)


RUN_POLL_S = 5
RUN_LOST_S = int(os.environ.get("ICC_HERMES_LOST_S") or 1800)  # agent unreachable this long -> give the run up


def stream_job(j, last_id=None):
    """follow a run until it is terminal, then finish the job.
    Live steps come from the SSE stream (resumable via Last-Event-ID). The run's status
    (GET /v1/runs/{id}) decides whether it is still going: a run is only given up when the
    agent no longer knows it or stays unreachable for RUN_LOST_S, never after a fixed number of
    stream errors. Hermes drops the event buffer of a run nobody followed for 5 min (stream
    404) while the run goes on, e.g. after ICC was restarted by a node drain: then ICC keeps
    polling the status and takes the final answer from it."""
    jid, status = j["id"], None
    live, lost_since, unknown = True, None, 0
    while not status:
        if live:
            try:
                status = _follow_events(j, last_id)
                last_id = j.get("eid", last_id)
            except urllib.error.HTTPError as ex:
                log("stream", jid, ex)
                if ex.code == 404:  # event buffer gone; the run may still be working
                    live = False
                    j.setdefault("steps", []).append({"tool": "icc", "t": time.time(), "preview":
                                                      "Live steps are no longer available (ICC was restarted); following the run's status until it finishes"})
                    chat_progress(j, force=True)
                else:
                    time.sleep(3)
            except Exception as ex:  # noqa: BLE001 — dropped connection: reconnect after the status check
                log("stream", jid, ex)
                time.sleep(3)
            if status:
                break
        try:
            st = hermes("GET", f"/v1/runs/{j['run_id']}", timeout=15) or {}
            lost_since, unknown = None, 0
            if st.get("status") in TERMINAL:
                status = st["status"]
                j["output"] = st.get("output") or j.get("output") or ""
                j["error"] = str(st.get("error") or "")
                break
            if not live and AUTO_APPROVE:
                auto_approve(j, st)
        except urllib.error.HTTPError as ex:
            if ex.code == 404:
                unknown += 1
                if unknown >= 3:
                    status = "interrupted"
                    j["error"] = "The AI agent no longer knows this run (was it restarted?). Check what it finished before repeating the request."
                    break
            else:
                lost_since = lost_since or time.time()
        except Exception:  # noqa: BLE001 — agent not reachable right now
            lost_since = lost_since or time.time()
        if lost_since and time.time() - lost_since > RUN_LOST_S:
            status = "failed"
            j["error"] = f"The AI agent was unreachable for {RUN_LOST_S // 60} min; the run's outcome is unknown."
            break
        if not live or lost_since or unknown:
            time.sleep(RUN_POLL_S)
        else:
            time.sleep(1)  # stream ended without a terminal event: reconnect
    for x in j.get("steps") or []:
        if x.get("tool") == "icc" and "ok" not in x:
            x["ok"] = True
    _finish_job(j, status)


def _follow_events(j, last_id):
    """read the run's SSE stream until it closes; returns the terminal status or None"""
    jid, status = j["id"], None
    h = {"Authorization": f"Bearer {HERMES_KEY}", "Accept": "text/event-stream"}
    if last_id is not None:
        h["Last-Event-ID"] = str(last_id)
    req = urllib.request.Request(f"{HERMES}/v1/runs/{j['run_id']}/events", headers=h)
    with urllib.request.urlopen(req, timeout=600) as resp:
        data = []
        for raw in resp:
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line.startswith("id:"):
                last_id = j["eid"] = line[3:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].lstrip())
            elif line == "" and data:
                try:
                    ev = json.loads("\n".join(data))
                except ValueError:
                    ev = None
                data = []
                if not isinstance(ev, dict):
                    continue
                name = ev.get("event", "")
                if name == "message.delta":
                    j["output"] += ev.get("delta", "")
                elif name == "tool.started":
                    j.setdefault("steps", []).append({"tool": str(ev.get("tool") or "")[:60], "preview": str(ev.get("preview") or "")[:240], "t": time.time(),
                                                      **({"cid": str(ev["tool_call_id"])[:80]} if ev.get("tool_call_id") else {})})
                    j.pop("thinking", None)
                elif name in ("tool.completed", "tool.failed") and j.get("steps"):
                    cid = ev.get("tool_call_id")
                    st_ = next((x for x in reversed(j["steps"]) if "ok" not in x and ((cid and x.get("cid") == cid) or (not cid and x["tool"] == ev.get("tool")))), None)
                    if st_:
                        st_["ok"] = name != "tool.failed" and str(ev.get("error")).lower() not in ("true", "1")
                        st_["dur"] = ev.get("duration")
                        if ev.get("preview"):
                            st_["out"] = str(ev["preview"])[:300]
                    if ev.get("tool") in TODO_TOOLS:
                        td = parse_todos(ev.get("preview") or "")
                        if td:
                            j["todos"] = td
                elif name == "reasoning.available" and ev.get("text"):
                    j["thinking"] = str(ev["text"])[-400:]
                elif name in ("subagent.start", "subagent.complete"):
                    if name == "subagent.start":
                        j.setdefault("steps", []).append({"tool": "subagent", "preview": str(ev.get("preview") or ev.get("goal") or "")[:240], "t": time.time()})
                    else:
                        st_ = next((x for x in reversed(j.get("steps") or []) if x["tool"] == "subagent" and "ok" not in x), None)
                        if st_:
                            st_["ok"], st_["dur"] = True, round(time.time() - st_["t"], 1)
                if name == "approval.request" and AUTO_APPROVE:  # AI-first: runs started from ICC have full access
                    if auto_approve(j, announce=False):
                        ev = dict(ev, auto_approved=True)
                _push_event(j, {k: v for k, v in ev.items() if k in ("event", "delta", "tool", "preview", "duration", "error", "text", "command", "description", "auto_approved", "output", "timestamp", "seq", "tool_call_id")})
                chat_progress(j, force=name not in ("message.delta", "reasoning.available"))
                if name.startswith("run.") and name[4:] in TERMINAL:
                    status = name[4:]
                    if ev.get("output"):
                        j["output"] = ev["output"]
                    if ev.get("error"):
                        j["error"] = str(ev["error"])
                    break
    return status


def _finish_job(j, status):
    j["status"], j["finished"] = status or "failed", time.time()
    chat_finished(j)
    _push_event(j, {"event": "job.finished", "status": j["status"]})
    with jobs_lock:
        save_jobs()
        jobs_lock.notify_all()
    if j["kind"] in ("task", "alarm"):
        icon = {"completed": "✅", "cancelled": "⏹️"}.get(j["status"], "❌")
        mins = int((j["finished"] - (j["started"] or j["finished"])) / 60)
        notify(f"{icon} **{'Alarm fix' if j['kind'] == 'alarm' else 'Planner task'} {j['status']}** ({mins} min): **{j['title']}**\n\n{(j['output'] or j['error'])[:1500]}"
               + (f"\n\n<{PUBLIC_URL}/#/{'alarms' if j['kind'] == 'alarm' else 'planner'}>" if PUBLIC_URL else ""))


def resume_jobs():
    """after a restart: keep following runs the agent is still working on (their chats stay live);
    runs that never started are marked interrupted, and their chat shows it"""
    for j in [x for x in JOBS.values() if x.get("status") not in TERMINAL]:
        m = None
        if j.get("chat"):
            c = load_chat(j.get("login") or "", j["chat"]) or {}
            m = next((x for x in c.get("messages") or [] if x.get("job") == j["id"]), None)
        if HERMES and j.get("run_id"):
            try:
                st = hermes("GET", f"/v1/runs/{j['run_id']}", timeout=8) or {}
            except Exception:  # noqa: BLE001 — agent not reachable now: stream_job retries
                st = {}
            if m and m.get("eid"):  # continue after the last event seen; without a position the stream replays from the start
                j["output"], j["steps"] = m.get("text") or "", m.get("steps") or []
                if m.get("todos"):
                    j["todos"] = m["todos"]
            else:
                j["output"], j["steps"] = "", []
            j["status"] = "running"
            log("resuming run", j["id"], j["run_id"], st.get("status") or "?")
            threading.Thread(target=stream_job, args=(j, (m or {}).get("eid")), daemon=True).start()
            continue
        j.update(status="interrupted", error="ICC restarted before the run started", finished=time.time())
        chat_finished(j)
    with jobs_lock:
        save_jobs()


def alarm_entry(kind, item_id):
    if kind not in ("node", "svc") or not item_id:
        return "—"
    for x in inventory().get("nodes" if kind == "node" else "services") or []:
        if x.get("id") == item_id:
            return json.dumps(x, ensure_ascii=False)[:800]
    return "—"


def alert_inventory():
    with git_lock:
        repo_sync()
        return inventory()


# ------------------------------------------------------------------ roles: what each request needs
OPERATOR_POSTS = re.compile(r"/papi/(todo(/\d+)?|docs/page|ipam/adopt)")
AI_POSTS = re.compile(r"/papi/(hermes/.+|todo/\d+/execute|alarm/fix)")
SELF_POSTS = ("/papi/prefs", "/papi/avatar")


def get_needs(p):
    if p.startswith("/papi/access") or p == "/papi/alerts/settings":
        return "admin"
    if p.startswith("/papi/hermes/") and p not in ("/papi/hermes/health", "/papi/hermes/activity"):
        return "ai"
    return "viewer"


def post_needs(p):
    """everything that is not listed changes the infrastructure or its security: administrators only"""
    if p in SELF_POSTS:
        return "viewer"
    if AI_POSTS.fullmatch(p):
        return "ai"
    return "operator" if OPERATOR_POSTS.fullmatch(p) else "admin"


# ------------------------------------------------------------------ HTTP
class H(BaseHTTPRequestHandler):
    server_version = "icc-api"
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # noqa: A002
        if not self.path.startswith(("/papi/health", "/papi/livez", "/papi/auth", "/papi/sd/")):
            log(self.headers.get("X-Forwarded-For", self.client_address[0]), format % args)

    def ip(self):
        return (self.headers.get("X-Real-IP") or self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[0].strip()

    def parse_request(self):  # one object serves every request of a keep-alive connection
        self._body_read = False
        return super().parse_request()

    def _drain(self):
        """a refused request leaves its body in the connection, where it would be parsed as the next request"""
        n = int(self.headers.get("Content-Length") or 0) if self.headers and not self._body_read else 0
        self._body_read = True
        if 0 < n <= 1_048_576:
            self.rfile.read(n)
        elif n:
            self.close_connection = True

    def send(self, code, obj=None, headers=None):
        self._drain()
        b = b"" if code in (204, 302) else json.dumps(obj if obj is not None else {}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        for k, v in (headers or {}).items():
            for x in (v if isinstance(v, list) else [v]):
                self.send_header(k, x)
        self.end_headers()
        self.wfile.write(b)

    def send_raw(self, code, data, ctype, headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def redirect(self, url, cookie=None):
        return self.send(302, None, {"Location": url, **({"Set-Cookie": cookie} if cookie else {})})

    def body(self, limit=65536):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= limit:
            self._body_read = True
        if n > limit:
            raise ValueError("too large")
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def sess(self):
        s = unsign(cookies(self.headers.get("Cookie")).get(COOKIE))
        return s if s and "u" in s and access_of(s)["role"] != "none" else None

    def allow(self, s, needs):
        """needs: viewer | operator | admin | ai -> True, or the 403 is sent"""
        a = access_of(s)
        if (a["ai"] if needs == "ai" else icc_access.rank(a["role"]) >= icc_access.rank(needs)):
            return True
        self.send(403, {"error": f"You have no access to {assistant_name()}. An administrator can grant it on the Access page." if needs == "ai"
                        else f"This needs the role {needs.capitalize()} (you are {a['role'].capitalize()})."})
        return False

    def need(self):
        s = self.sess()
        if not s:
            self.send(401, {"error": "Sign in first."})
            return None
        if self.command != "GET" and self.headers.get("X-ICC") != "1":
            self.send(403, {"error": "missing X-ICC header"})
            return None
        return s

    def do_GET(self):
        u = urlparse(self.path)
        p = u.path
        qs = parse_qs(u.query)
        try:
            if p == "/papi/health":
                return self.send(200, {"ok": True, "version": VERSION,
                                       "repo": {"synced": SYNC["ok"], "age_s": int(time.time() - SYNC["at"]) if SYNC["at"] else None, "interval_s": SYNC_S,
                                                **({"error": SYNC["error"]} if SYNC["ok"] is False else {})}})
            if p == "/papi/livez":  # /healthz: this thread answers, and the config repo is not stuck behind a dead lock
                stuck = repo_stuck_s()
                return self.send(200 if stuck < 180 else 503, {"ok": stuck < 180, "repoLockWaitS": round(stuck)})
            if p == "/papi/auth":  # nginx auth_request: the whole UI needs a session
                return self.send(204 if self.sess() else 401)
            if p in ("/papi/sd/probes", "/papi/sd/proxmox"):  # only reachable through the internal listener (nginx :8081)
                with git_lock:
                    repo_sync()
                    return self.send(200, probes() if p == "/papi/sd/probes" else proxmox_targets())
            if p == "/papi/sd/radius/bundle":  # internal listener only: the RADIUS agents' policy bundle
                if not icc_radius.check_token(self.headers.get("Authorization")):
                    return self.send(401 if icc_radius.enabled() else 503, {"error": "RADIUS agent token missing or wrong (ICC_RADIUS_AGENT_TOKEN)."})
                with git_lock:
                    repo_sync()
                    bundle, etag = radius_bundle()
                if self.headers.get("If-None-Match") == etag:
                    return self.send_raw(304, b"", "application/json", {"ETag": etag})
                return self.send_raw(200, json.dumps(bundle).encode(), "application/json", {"ETag": etag, "Cache-Control": "no-store"})
            md = re.fullmatch(r"/papi/onboard/dl/([A-Za-z0-9_-]{20,64})", p)
            if md:  # onboarding downloads: single-use ticket from a POST /papi/onboard/<action> (no session)
                got = icc_onboard.redeem(md.group(1))
                if not got:
                    return self.send(404, {"error": "This download has expired. Go back to the onboarding page and try again."})
                name, ctype, data = got
                return self.send_raw(200, data, ctype, {"Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="{name}"'})
            mp = re.fullmatch(r"/papi/pki/public/(root\.crt|intermediate\.crt|intermediate\.crl)", p)
            if mp:  # nginx serves these as /pki/<name> without a session (CRL distribution point, issuer URL)
                data, ctype = icc_pki.public_file(mp.group(1))
                if not data:
                    return self.send(404, {"error": "not available"})
                return self.send_raw(200, data, ctype, {"Cache-Control": "public, max-age=300", "Content-Disposition": f'attachment; filename="{mp.group(1)}"'})
            if p == "/papi/auth/methods":
                inst = {}
                with git_lock:
                    try:
                        repo_sync()
                        inst = icc_cfg().get("instance") or {}
                    except Exception:
                        pass
                return self.send(200, {"password": any(x in PROVIDERS for x in ("local", "ldap")), "local": "local" in PROVIDERS,
                                       "ldap": icc_ldap.LABEL if "ldap" in PROVIDERS else None, "oidc": OIDC_LABEL if "oidc" in PROVIDERS else None,
                                       "name": inst.get("name") or "Infra Command Center", "version": VERSION})
            if p == "/papi/oidc/login":
                if "oidc" not in PROVIDERS:
                    return self.send(404, {"error": "OIDC is not enabled"})
                m = oidc_meta()
                st = {"s": secrets.token_urlsafe(24), "n": secrets.token_urlsafe(24), "v": secrets.token_urlsafe(48), "e": int(time.time()) + 600}
                q = urllib.parse.urlencode({"response_type": "code", "client_id": OIDC_CLIENT, "redirect_uri": redirect_uri(self), "scope": OIDC_SCOPES,
                                            "state": st["s"], "nonce": st["n"], "code_challenge_method": "S256",
                                            "code_challenge": b64url(hashlib.sha256(st["v"].encode()).digest())})
                ep = m["authorization_endpoint"]
                return self.redirect(ep + ("&" if "?" in ep else "?") + q, set_cookie("icc_o", sign(st), 600, "/papi/oidc/"))
            if p == "/papi/oidc/callback":
                st = unsign(cookies(self.headers.get("Cookie")).get("icc_o"))
                clear = set_cookie("icc_o", "", 0, "/papi/oidc/")
                if not st or (qs.get("state") or [""])[0] != st.get("s") or not qs.get("code"):
                    return self.redirect("/login.html?e=" + urllib.parse.quote("Sign-in expired, try again."), clear)
                try:
                    login, name = oidc_finish(self, qs["code"][0], st)
                except Exception as ex:
                    log("oidc failed", repr(ex))
                    audit("signin-failed", "?", ip=self.ip(), why=f"oidc: {ex}"[:120])
                    return self.redirect("/login.html?e=" + urllib.parse.quote(f"SSO sign-in failed: {ex}"[:200]), clear)
                audit("signin", login, name, self.ip(), "oidc")
                return self.redirect("/", [clear, set_cookie(COOKIE, make_session(login, name, "oidc"), SESSION_TTL)])
            if p == "/papi/me":
                s = self.sess()
                if not s:
                    return self.send(200, {"user": None})
                try:
                    av = avatar_ver(s["u"])
                except Exception:  # noqa: BLE001 — repo not ready yet
                    av = None
                return self.send(200, {"user": s["u"], "name": s["n"], "via": s.get("v", ""), "expires": s["e"], "avatar": av,
                                       **{k: v for k, v in access_of(s).items() if k in ("role", "ai", "why")}})
            s = self.sess()
            if not s:
                return self.send(401, {"error": "Sign in first."})
            if not self.allow(s, get_needs(p)):
                return
            if p == "/papi/pki":
                if not icc_pki.enabled():
                    return self.send(404, {"error": "The certificate authority is not enabled (ICC_PKI_URL)."})
                with git_lock:
                    repo_sync()
                    return self.send(200, pki_view(s, (qs.get("device") or [""])[0]))
            if p == "/papi/endpoints":
                with git_lock:
                    repo_sync()
                    return self.send(200, endpoints_view(s))
            if p == "/papi/netgroups":
                with git_lock:
                    repo_sync()
                    return self.send(200, netgroups_view(s))
            if p == "/papi/radius":
                with git_lock:
                    repo_sync()
                    try:
                        return self.send(200, radius_view(s, (qs.get("device") or [""])[0]))
                    except LookupError as ex:
                        return self.send(404, {"error": str(ex)})
            if p == "/papi/pki/cert":
                with git_lock:
                    repo_sync()
                    try:
                        r = pki_record(((qs.get("serial") or [""])[0]).lower())
                    except (LookupError, ValueError):
                        return self.send(404, {"error": "No such certificate."})
                return self.send(200, dict(r, info=icc_pki.cert_info(r.get("pem") or "") if r.get("pem") else None))
            if p == "/papi/avatars":  # login -> picture version, for lists of people (Admin activity)
                d = os.path.dirname(os.path.join(REPO_DIR, user_file("x", "users")))
                out = {}
                for fn in sorted(os.listdir(d)) if os.path.isdir(d) else []:
                    base, ext = os.path.splitext(fn)
                    if ext in (".jpg", ".png", ".webp") and LOGIN_RE.fullmatch(base):
                        out[base] = avatar_ver(base)
                return self.send(200, {"avatars": out})
            m = re.fullmatch(r"/papi/avatar/([a-z0-9._@-]{1,64})", p)
            if m:
                ap, ext = avatar_path(m.group(1))
                if not ap:
                    return self.send(404, {"error": "no picture"})
                data = open(os.path.join(REPO_DIR, ap), "rb").read()
                self.send_response(200)
                self.send_header("Content-Type", {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}[ext])
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "private, max-age=86400")  # URLs carry ?v=<hash>
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(data)
                return
            m = re.fullmatch(r"/papi/icons/([A-Za-z0-9._-]{1,100})", p)
            if m and os.path.splitext(m.group(1))[1].lower() in ICON_TYPES:  # icons from the config repo (nginx falls back here)
                f = os.path.join(REPO_DIR, ICONS_DIR or rp("icons"), m.group(1))
                if not os.path.isfile(f):
                    return self.send(404, {"error": "no such icon"})
                data = open(f, "rb").read()
                self.send_response(200)
                self.send_header("Content-Type", ICON_TYPES[os.path.splitext(f)[1].lower()])
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "private, max-age=3600")
                self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")
                self.end_headers()
                self.wfile.write(data)
                return
            if p == "/papi/inventory.json":
                with git_lock:
                    repo_sync()
                    return self.send(200, inventory())
            if p == "/papi/changelog":
                with git_lock:
                    repo_sync()
                    return self.send(200, {"entries": read_changelog()})
            if p == "/papi/access":
                with git_lock:
                    repo_sync()
                    return self.send(200, access_view(s))
            if p.startswith("/papi/access/"):  # read-only directory view
                if "ldap" not in PROVIDERS:
                    return self.send(404, {"error": "LDAP / Active Directory is not enabled (ICC_AUTH_PROVIDERS)."})
                try:
                    if p == "/papi/access/directory":
                        return self.send(200, icc_ldap.status(bool(qs.get("fresh"))))
                    if p == "/papi/access/search":
                        q = clean((qs.get("q") or [""])[0], 60)
                        return self.send(200, {"results": access_search(q) if len(q) >= 2 else []})
                    if p == "/papi/access/members":
                        us, more = icc_ldap.members((qs.get("dn") or [""])[0][:500])
                        cfg = access_rules()
                        known = {x["login"]: x["groups"] for x in icc_access.people() if x["via"] == "ldap"}
                        dn = (qs.get("dn") or [""])[0]
                        return self.send(200, {"members": [dict(u, **icc_access.effective(cfg, u["login"], {*known.get(u["login"], []), dn})) for u in us], "more": more})
                except icc_ldap.DirectoryError as ex:
                    return self.send(502, {"error": str(ex)})
                return self.send(404, {"error": "not found"})
            if p == "/papi/alerts":
                return self.send(200, icc_alerts.view())
            if p == "/papi/todo":
                with git_lock:
                    repo_sync()
                    _, tasks, sections = read_todo()
                return self.send(200, {"tasks": tasks, "sections": sections})
            if p == "/papi/structure":
                with git_lock:
                    repo_sync()
                    st = load_yaml("structure.yaml")
                return self.send(200, {"structure": st, "path": rp("structure.yaml")})
            if p == "/papi/ipam":
                with git_lock:
                    repo_sync()
                    plan, nodes = load_yaml("networks.yaml"), inventory().get("nodes", [])
                if qs.get("fresh"):
                    icc_ipam.invalidate()
                v = icc_ipam.build(plan, nodes)
                v.update(path=rp("networks.yaml"), url=web_url(rp("networks.yaml")), configured=bool(plan.get("networks") or plan.get("controllers")))
                return self.send(200, v)
            if p == "/papi/config":
                with git_lock:
                    repo_sync()
                    out = []
                    for name, path, desc in config_files():
                        isdir = os.path.isdir(os.path.join(REPO_DIR, path))
                        out.append({"name": name, "path": path, "desc": desc, "url": web_url(path, tree=isdir), "history": git_history(path, 1)})
                return self.send(200, {"files": out, "repo": git_web(), "remote": re.sub(r"//[^@/]+@", "//", REPO) if REPO else ""})
            if p == "/papi/blueprints":
                with git_lock:
                    repo_sync()
                    bp = blueprints()
                    return self.send(200, {"path": bp.rel, "url": web_url(bp.rel, tree=True), "files": bp.files() if bp.enabled() else []})
            if p == "/papi/blueprints/file":
                with git_lock:
                    repo_sync()
                    bp, rel = blueprints(), (qs.get("path") or [""])[0]
                    v = bp.view(rel)
                    if not v:
                        return self.send(404, {"error": "No such blueprint file."})
                    repo_path = f"{bp.rel}/{rel}"
                    v.update(url=web_url(urllib.parse.quote(repo_path)), history=git_history(f":(literal){repo_path}", 30))
                v["data"] = json.loads(json.dumps(v["data"], default=str, skipkeys=True))
                return self.send(200, v)
            if p == "/papi/history":
                path = (qs.get("path") or [""])[0]
                with git_lock:
                    repo_sync()
                    if path not in {c[1] for c in config_files()}:
                        return self.send(400, {"error": "unknown config path"})
                    return self.send(200, {"path": path, "history": git_history(path, 100)})
            if p == "/papi/activity":
                with git_lock:
                    repo_sync()
                    changes = git_activity()
                with jobs_lock:
                    runs = [{"type": "run", "t": j["created"], "id": j["id"], "kind": j["kind"], "subject": (j.get("title") or "") if job_visible(s, j) else "", "status": j.get("status"),
                             "finished": j.get("finished"), "name": j.get("user") or "", "login": j.get("login") or "", "via": "portal"}
                            for j in JOBS.values()]
                auth = [{"type": "auth", "t": a["t"], "ev": a["ev"], "name": a.get("name") or a["login"], "login": a["login"], "ip": a.get("ip", ""),
                         "why": a.get("why", ""), "via": "portal"} for a in read_audit()] if is_admin(s) else []
                return self.send(200, {"changes": changes, "runs": runs, "auth": auth, "repo": git_web(), "authSince": auth[0]["t"] if auth else None})
            if p.startswith("/papi/docs/"):
                return self.docs_get(p, qs, s)
            if p == "/papi/prefs":
                with git_lock:
                    repo_sync()
                    return self.send(200, {"prefs": read_prefs(s["u"])})
            if p == "/papi/hermes/health":
                if not HERMES:
                    return self.send(200, {"ok": False, "error": "No AI agent configured (ICC_HERMES_URL)"})
                try:
                    req = urllib.request.Request(HERMES + "/health", headers={"Authorization": f"Bearer {HERMES_KEY}"})
                    with urllib.request.urlopen(req, timeout=4) as r:
                        return self.send(200, {"ok": r.status == 200})
                except Exception as ex:
                    return self.send(200, {"ok": False, "error": f"{type(ex).__name__}: {getattr(ex, 'reason', ex)}"})
            if p == "/papi/hermes/activity":
                with jobs_lock:
                    js = sorted((x for x in JOBS.values() if job_visible(s, x)), key=lambda x: x["created"], reverse=True)[:20] if access_of(s)["ai"] else []
                    return self.send(200, {"jobs": [public_job(x, s) for x in js]})
            m = re.fullmatch(r"/papi/hermes/jobs/([0-9a-f]{12})(/events)?", p)
            if m:
                j = JOBS.get(m.group(1))
                if not j or not job_visible(s, j):
                    return self.send(404, {"error": "unknown job"})
                if not m.group(2):
                    return self.send(200, public_job(j, s, full=True))
                return self.stream(j, int((qs.get("from") or ["0"])[0]))
            if p == "/papi/hermes/chats":
                with git_lock:
                    repo_sync()
                    fs = read_folders(s["u"])
                return self.send(200, {"folders": fs, "chats": list_chats(s["u"], (qs.get("q") or [""])[0])})
            m = re.fullmatch(r"/papi/hermes/chats/([a-z0-9]{8,16})", p)
            if m:
                with chat_lock:
                    c = load_chat(s["u"], m.group(1))
                    if not c:
                        return self.send(404, {"error": "unknown chat"})
                    if c.get("unread"):
                        c["unread"] = False
                        save_chat(s["u"], c)
                return self.send(200, c)
            return self.send(404, {"error": "not found"})
        except Exception as ex:
            log("GET error", p, repr(ex))
            return self.send(500, {"error": str(ex)[:300]})

    def stream(self, j, start):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        i = max(0, start)
        try:
            while True:
                with jobs_lock:
                    if i >= len(j["events"]) and j["status"] not in TERMINAL:
                        jobs_lock.wait(15)
                    evs = j["events"][i:]
                    done = j["status"] in TERMINAL and i + len(evs) >= len(j["events"])
                if evs:
                    for ev in evs:
                        i += 1
                        self.wfile.write(f"id: {i}\ndata: {json.dumps(ev)}\n\n".encode())
                else:
                    self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
                if done:
                    if not any(e.get("event") == "job.finished" for e in j["events"]):
                        self.wfile.write(f"id: {i + 1}\ndata: {json.dumps({'event': 'job.finished', 'status': j['status'], 'error': j.get('error', '')})}\n\n".encode())
                        self.wfile.flush()
                    return
        except (BrokenPipeError, ConnectionResetError):
            return

    def docs_get(self, p, qs, s):
        d = docs()
        arg = lambda k: (qs.get(k) or [""])[0]  # noqa: E731
        with git_lock:
            repo_sync()
            if not d.enabled():
                return self.send(404, {"error": f"No docs: create {d.rel}/ in the config repository" + ("" if icc_docs.markdown else " (python-markdown missing)")})
            head = docs_head()
            if p == "/papi/docs/nav":
                css = [f"/papi/docs/asset/{c}" for c in ("assets/docs.css",) if os.path.isfile(d.safe(c) or "")]
                return self.send(200, {"nav": d.nav(), "pages": len(d.pages()), "path": d.rel, "web": web_url(d.rel, tree=True), "css": css, "head": head[:12]})
            if p == "/papi/docs/page":
                rel = d.resolve(arg("path"))
                if not rel:
                    return self.send(404, {"error": "No such page.", "path": arg("path")})
                pg = dict(d.render(rel, head))
                pg["html"] = sanitize_html(pg["html"])
                hist = git_history(f"{d.rel}/{rel}", 1)
                return self.send(200, {**pg, "web": web_url(f"{d.rel}/{rel}"), "updated": hist[0] if hist else None})
            if p == "/papi/docs/raw":
                rel = d.resolve(arg("path"))
                if not rel:
                    return self.send(404, {"error": "No such page."})
                with open(d.safe(rel), encoding="utf-8") as f:
                    text = f.read()
                return self.send(200, {"path": rel, "text": text, "sha": hashlib.sha256(text.encode()).hexdigest()[:16]})
            if p == "/papi/docs/search":
                return self.send(200, {"hits": d.search(arg("q"), head)})
            if p == "/papi/docs/history":
                rel = d.resolve(arg("path"))
                return self.send(200, {"history": git_history(f"{d.rel}/{rel}", 50) if rel else []})
            m = re.fullmatch(r"/papi/docs/asset/(.+)", p)
            if m:
                f = d.safe(urllib.parse.unquote(m.group(1)))
                ext = os.path.splitext(f or "")[1].lower()
                if not f or not os.path.isfile(f) or ext not in icc_docs.ASSET_TYPES:
                    return self.send(404, {"error": "no such file"})
                data = open(f, "rb").read()
                self.send_response(200)
                self.send_header("Content-Type", icc_docs.ASSET_TYPES[ext])
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "private, max-age=300")
                self.send_header("X-Content-Type-Options", "nosniff")
                if ext == ".svg":
                    self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")
                self.end_headers()
                self.wfile.write(data)
                return
        return self.send(404, {"error": "unknown docs endpoint"})

    def docs_save(self, s, b):
        """create or edit a page: {path, text, sha (of the version the editor started from; empty for new pages)}"""
        d = docs()
        rel = str(b.get("path") or "").strip().lstrip("/")
        if not re.fullmatch(r"[A-Za-z0-9._ /-]{1,200}\.md", rel) or ".." in rel.split("/"):
            return self.send(400, {"error": "Page path must look like section/page-name.md"})
        text = str(b.get("text") or "").replace("\r\n", "\n")
        if len(text) > 1_000_000:
            return self.send(400, {"error": "Page too large (1 MB max)."})
        with git_write:
            repo_sync(force=True)
            f = d.safe(rel)
            if not f:
                return self.send(400, {"error": "bad path"})
            old = open(f, encoding="utf-8").read() if os.path.isfile(f) else None
            if (old is None) != (not b.get("sha")) or (old is not None and hashlib.sha256(old.encode()).hexdigest()[:16] != b.get("sha")):
                return self.send(409, {"error": "The page changed in Git meanwhile (or already exists) — reload it."})
            if old == text:
                return self.send(200, {"ok": True, "path": rel, "unchanged": True})
            os.makedirs(os.path.dirname(f), exist_ok=True)
            with open(f, "w", encoding="utf-8") as fh:
                fh.write(text if text.endswith("\n") else text + "\n")
            msg = f"docs: {'edit' if old is not None else 'add'} {rel} (by {s['u']} via ICC)"
            if not commit_push(s, msg, [f"{d.rel}/{rel}"]):
                _git("reset", "-q", "--hard", f"origin/{BRANCH}", check=False) if REPO else None
                return self.send(409, {"error": "Someone else pushed at the same time — reload and try again."})
            audit_note = _git("rev-parse", "--short", "HEAD").strip()
        return self.send(200, {"ok": True, "path": rel, "commit": audit_note, "url": commit_url(audit_note)})

    def blueprint_save(self, s, b):
        """edit an existing blueprint: {path, text, sha of the version the editor started from}"""
        rel, text = str(b.get("path") or ""), str(b.get("text") or "").replace("\r\n", "\n")
        text = text if text.endswith("\n") else text + "\n"
        if not icc_blueprints.editable(rel):
            return self.send(400, {"error": "Only YAML and Markdown blueprints can be edited here."})
        try:
            icc_blueprints.check(rel, text)
        except ValueError as ex:
            return self.send(400, {"error": str(ex)})
        with git_write:
            repo_sync(force=True)
            bp = blueprints()
            old = bp.read(rel)
            if old is None:
                return self.send(404, {"error": "No such blueprint file."})
            if icc_blueprints.sha(old) != b.get("sha"):
                return self.send(409, {"error": "The file changed in Git meanwhile. Copy your text, discard and edit again."})
            if old != text:
                with open(bp.path(rel), "w", encoding="utf-8") as fh:
                    fh.write(text)
                if not commit_push(s, f"blueprints: edit {rel} (by {s['u']} via ICC)", [f":(literal){bp.rel}/{rel}"]):
                    return self.send(409, {"error": "Someone else pushed at the same time. Save again."})
        return self.send(200, {"ok": True, "path": rel, "sha": icc_blueprints.sha(text), "unchanged": old == text})

    def do_POST(self):
        p = urlparse(self.path).path
        try:
            if p in ("/papi/sd/radius/events", "/papi/sd/radius/server-cert"):  # internal listener only (RADIUS agents)
                if not icc_radius.check_token(self.headers.get("Authorization")):
                    return self.send(401 if icc_radius.enabled() else 503, {"error": "RADIUS agent token missing or wrong (ICC_RADIUS_AGENT_TOKEN)."})
                b = self.body(1_048_576)
                if p.endswith("/events"):
                    agent = icc_radius.agent_seen(b.get("agent"), b.get("status") or {})
                    return self.send(200, {"ok": True, "stored": icc_radius.add_events(agent, b.get("events") or [])})
                try:
                    return self.send(200, radius_server_cert(b))
                except ValueError as ex:
                    return self.send(400, {"error": str(ex)})
                except RuntimeError as ex:
                    return self.send(502, {"error": str(ex)})
            mo = re.fullmatch(r"/papi/onboard/(info|apple|windows|csr|p12)", p)
            if mo:  # public onboarding page: the link's token is the credential, no session
                ip = self.ip()
                if icc_onboard.throttled(ip):
                    return self.send(429, {"error": "Too many attempts, wait 10 minutes."})
                try:
                    return self.send(200, onboard_public(mo.group(1), self.body()))
                except LookupError as ex:
                    icc_onboard.failed(ip)
                    return self.send(404, {"error": str(ex)})
                except ValueError as ex:
                    return self.send(400, {"error": str(ex) if len(str(ex)) > 12 else "Check the values."})
                except RuntimeError as ex:
                    return self.send(502, {"error": str(ex)})
            if p == "/papi/login":
                if not any(x in PROVIDERS for x in ("local", "ldap")):
                    return self.send(404, {"error": "Password sign-in is disabled."})
                ip = self.ip()
                b = self.body()
                user = str(b.get("user", "")).strip().split("\\")[-1].lower()
                if locked_out(ip, user):
                    return self.send(429, {"error": "Too many failed sign-ins, wait 5 minutes."})
                if not re.fullmatch(r"[a-z0-9._@-]{1,64}", user):
                    failed_signin(ip, user)
                    return self.send(401, {"error": "Wrong username or password."})
                pw = str(b.get("password", ""))
                name, why, via, rec = None, "unknown", "", {}
                if "local" in PROVIDERS:
                    name, why = local_login(user, pw)
                    via = "local"
                if not name and why == "unknown" and "ldap" in PROVIDERS:
                    user = user.split("@")[0] if icc_ldap.MODE == "ad" else user
                    rules = access_rules()["rules"]
                    rec, why = icc_ldap.login(user, pw, [x["name"] for x in rules if x["type"] == "group"], {x["name"] for x in rules if x["type"] == "user"})
                    rec = rec or {}
                    name, via = rec.get("name"), "ldap"
                if name:
                    icc_access.remember(user, name, via, rec.get("groups") or [], rec.get("dn", ""), rec.get("mail", ""))
                    if access_of({"u": user, "v": via})["role"] == "none":
                        name, why = None, "blocked" if user in access_rules()["blocked"] else "not in group"
                if not name:
                    failed_signin(ip, user)
                    log("login failed", user, ip, why)
                    reason = why if why in ("not in group", "invalid", "unknown", "blocked") else "directory unreachable"
                    audit("signin-failed", user, ip=ip, why=reason)
                    msg = "Your access to ICC was removed." if why == "blocked" else \
                          "You have no access to ICC. Ask an administrator." if why == "not in group" else \
                          "Wrong username or password." if why in ("invalid", "unknown") else "The directory server is not reachable."
                    return self.send(401, {"error": msg})
                log("login ok", user, via, ip)
                audit("signin", user, name, ip, via)
                return self.send(200, {"user": user, "name": name}, {"Set-Cookie": set_cookie(COOKIE, make_session(user, name, via), SESSION_TTL)})
            if p == "/papi/logout":
                so = self.sess()
                if so:
                    audit("signout", so["u"], so["n"], self.ip())
                return self.send(200, {}, {"Set-Cookie": set_cookie(COOKIE, "", 0)})
            s = self.need()
            if not s or not self.allow(s, post_needs(p)):
                return
            if p == "/papi/docs/page":
                return self.docs_save(s, self.body(2_100_000))
            if p == "/papi/blueprints/file":
                return self.blueprint_save(s, self.body(1_600_000))
            b = self.body(400_000 if p == "/papi/avatar" else 65536)
            if p == "/papi/todo":
                return self.send(200, {"tasks": edit_todo(s, "create", b)})
            if p == "/papi/access":
                try:
                    return self.send(200, save_access(s, b))
                except ValueError as ex:
                    return self.send(400, {"error": str(ex) if len(str(ex)) > 12 else "Check the value."})
            if p == "/papi/alerts/test":
                res = icc_alerts.send_test(s["n"])
                return self.send(200 if res else 400, {"results": res} if res else {"error": "No notification channel is configured (see docs/monitoring.md)."})
            if p == "/papi/backup":
                try:
                    data = icc_backup.create(str(b.get("passphrase") or ""), include_repo=not REPO)
                except ValueError as ex:
                    return self.send(400, {"error": str(ex)})
                log("backup downloaded by", s["u"])
                audit("backup", s["u"], s["n"], self.ip())
                return self.send_raw(200, data, "application/octet-stream", {"Cache-Control": "no-store"})
            me = re.fullmatch(r"/papi/endpoints/(create|update|link|delete|settings|groups|save)", p)
            if me:
                if not icc_pki.enabled():
                    return self.send(404, {"error": "The certificate authority is not enabled (ICC_PKI_URL)."})
                fn = {"create": endpoint_create, "update": endpoint_update, "link": endpoint_link, "delete": endpoint_delete, "settings": onboard_settings_save,
                      "groups": endpoint_groups_save, "save": endpoints_save}[me.group(1)]
                try:
                    return self.send(200, fn(s, b))
                except PermissionError as ex:
                    return self.send(403, {"error": str(ex)})
                except LookupError as ex:
                    return self.send(404, {"error": str(ex)})
                except ValueError as ex:
                    return self.send(400, {"error": str(ex) if len(str(ex)) > 12 else "Check the values."})
                except RuntimeError as ex:
                    return self.send(502, {"error": str(ex)})
            if p == "/papi/radius/server-renew":
                if not can_manage(s):
                    return self.send(403, {"error": "Only administrators can renew server certificates."})
                agent = re.sub(r"[^A-Za-z0-9._-]", "", str(b.get("agent") or ""))[:63]
                if not any((a.get("name") or a.get("agent")) == agent for a in icc_radius.agents("")):
                    return self.send(404, {"error": "No such RADIUS agent."})
                open(radius_server_renew_flag(agent), "w").close()
                log("radius", "server certificate renewal requested for", agent, "by", s["u"])
                return self.send(200, {"ok": True, "agent": agent,
                                       "note": "The RADIUS pod re-keys itself on its next bundle poll (within a few minutes)."})
            if p in ("/papi/radius/save", "/papi/radius/device", "/papi/radius/test", "/papi/radius/psk"):
                try:
                    if p.endswith("/psk"):
                        return self.send(200, radius_psk_reveal(s, b))
                    if p.endswith("/test"):
                        with git_lock:
                            repo_sync()
                            return self.send(200, radius_test(b))
                    return self.send(200, radius_save(s, b) if p.endswith("/save") else radius_device_save(s, b))
                except PermissionError as ex:
                    return self.send(403, {"error": str(ex)})
                except ValueError as ex:
                    return self.send(400, {"error": str(ex) if len(str(ex)) > 12 else "Check the values."})
                except RuntimeError as ex:
                    return self.send(502, {"error": str(ex)})
            if p in ("/papi/netgroups", "/papi/netgroups/secret"):
                try:
                    return self.send(200, nas_secret_reveal(s, b) if p.endswith("/secret") else netgroups_save(s, b))
                except PermissionError as ex:
                    return self.send(403, {"error": str(ex)})
                except ValueError as ex:
                    return self.send(400, {"error": str(ex) if len(str(ex)) > 12 else "Check the groups."})
                except RuntimeError as ex:
                    return self.send(502, {"error": str(ex)})
            if p in ("/papi/pki/issue", "/papi/pki/revoke", "/papi/pki/templates"):
                if not icc_pki.enabled():
                    return self.send(404, {"error": "The certificate authority is not enabled (ICC_PKI_URL)."})
                try:
                    return self.send(200, cert_templates_save(s, b) if p.endswith("templates")
                                     else (pki_issue(s, b) if p.endswith("issue") else pki_revoke(s, b)))
                except PermissionError as ex:
                    return self.send(403, {"error": str(ex)})
                except ValueError as ex:
                    return self.send(400, {"error": str(ex) if len(str(ex)) > 12 else "Check the values."})
                except RuntimeError as ex:
                    return self.send(502, {"error": str(ex)})
            if p == "/papi/ipam/apply":  # Git -> UniFi (selected drift items)
                ids = [str(x) for x in (b.get("ids") or [])][:200]
                if not ids or b.get("confirm") is not True:
                    return self.send(400, {"error": "Select changes and confirm."})
                with git_lock:
                    repo_sync()
                    plan = load_yaml("networks.yaml")
                try:
                    res = icc_ipam.apply(plan, ids)
                except ValueError as ex:
                    return self.send(409, {"error": str(ex)})
                done = [r["msg"] for r in res if r["ok"]]
                log("ipam apply", s["u"], json.dumps(res)[:800])
                if done:
                    with git_write:
                        repo_sync(force=True)
                        changelog_add(s, "Network pushed to UniFi from the Git plan: " + "; ".join(done))
                        commit_push(s, f"Network: pushed {len(done)} change(s) to UniFi (by {s['u']} via ICC)", [rp("changelog.md")])
                return self.send(200, {"results": res})
            if p == "/papi/ipam/adopt":  # UniFi -> Git
                nets = b.get("networks")
                with git_write:
                    repo_sync(force=True)
                    plan = load_yaml("networks.yaml")
                    new = icc_ipam.adopt(plan, None if nets is None else [str(x) for x in nets], bool(b.get("unplanned")))
                    os.makedirs(os.path.dirname(fp("networks.yaml")), exist_ok=True)
                    head = "# ICC networks (IPAM) — VLANs, subnets, DHCP scopes, reservations. Docs: docs/configuration.md#networks\n"
                    with open(fp("networks.yaml"), "w", encoding="utf-8") as f:
                        f.write(head + yaml.safe_dump(new, sort_keys=False, allow_unicode=True, width=200))
                    what = "all networks" if nets is None else ", ".join(nets) or "unplanned networks"
                    ok = commit_push(s, f"networks: adopted live UniFi values for {what} (by {s['u']} via ICC)", [rp("networks.yaml")])
                return self.send(200 if ok else 409, {"ok": ok} if ok else {"error": "Git push failed, try again."})
            if p == "/papi/prefs":
                return self.send(200, {"prefs": save_prefs(s, b)})
            if p == "/papi/avatar":
                ok = save_avatar(s, b.get("image") or "")
                return self.send(200 if ok else 409, {"ok": True, "avatar": avatar_ver(s["u"])} if ok else {"error": "Git push failed, try again."})
            m = re.fullmatch(r"/papi/todo/(\d+)(/execute)?", p)
            if m and not m.group(2):
                return self.send(200, {"tasks": edit_todo(s, "update", dict(b, i=int(m.group(1))))})
            if m:
                with git_write:
                    repo_sync(force=True)
                    _, tasks, _ = read_todo()
                    ctx = repo_context(s["n"], s["u"])
                i = int(m.group(1))
                t = tasks[i] if i < len(tasks) else None
                if not t or t["title"] != b.get("expectTitle"):
                    return self.send(409, {"error": "The task changed in Git meanwhile — reload the Planner."})
                prompt = TASK_PROMPT.format(agent=assistant_name(), name=s["n"], user=s["u"], context=ctx,
                                            **{k: (t.get(k) or "—") for k in ("section", "prio", "status", "due", "owner", "title", "details")})
                intro = f"**Planner task:** {t['title']}  \n**Section:** {t.get('section') or '—'} · **Priority:** {t.get('prio') or '—'} · **Owner:** {t.get('owner') or '—'}" + \
                        (f"\n\n{t['details']}" if t.get("details") else "")
                c = run_chat(s, "tasks", t["title"], intro)
                j = start_job("task", s, t["title"], prompt, task={"i": i, "title": t["title"], "section": t["section"]}, chat=c["id"])
                attach_job(s, c, j)
                return self.send(202, public_job(j, s))
            m = re.fullmatch(r"/papi/hermes/jobs/([0-9a-f]{12})/answer", p)
            if m:  # answer the agent's question (clarify) or an approval prompt
                j = JOBS.get(m.group(1))
                if j and not job_visible(s, j):
                    return self.send(404, {"error": "unknown job"})
                inp = (j or {}).get("input")
                if not j or not inp or j.get("status") != "running":
                    return self.send(409, {"error": "Nothing is waiting for an answer (any more)."})
                ans = clean(b.get("answer"), 4000)
                if not ans:
                    return self.send(400, {"error": "Empty answer."})
                if inp["kind"] == "approval" and ans not in inp["choices"]:
                    return self.send(400, {"error": f"Choose one of: {', '.join(inp['choices'])}"})
                body = {"request_id": inp["id"], "execution_generation": inp["gen"], ("answer" if inp["kind"] == "clarify" else "choice"): ans}
                if inp["gen"] is None:
                    body.pop("execution_generation")
                try:
                    hermes("POST", f"/v1/runs/{j['run_id']}/{'clarify' if inp['kind'] == 'clarify' else 'approval'}", body)
                except urllib.error.HTTPError as ex:
                    return self.send(409, {"error": f"{assistant_name()} did not accept the answer ({ex.code})."})
                j["input"] = None
                _push_event(j, {"event": "input.settled", "answer": ans})
                log("answer", s["u"], j["id"], inp["kind"])
                return self.send(200, {"ok": True})
            m = re.fullmatch(r"/papi/hermes/jobs/([0-9a-f]{12})/stop", p)
            if m:
                j = JOBS.get(m.group(1))
                if not j or not job_visible(s, j) or not j.get("run_id"):
                    return self.send(404, {"error": "unknown or not started"})
                hermes("POST", f"/v1/runs/{j['run_id']}/stop", {})
                return self.send(200, {"ok": True})
            if p == "/papi/hermes/chats":
                fid = str(b.get("folder") or "") or None
                c = {"id": secrets.token_hex(6), "title": clean(b.get("title"), 120) or "New chat", "folder": fid, "pinned": False,
                     "archived": False, "created": time.time(), "updated": time.time(), "unread": False, "messages": []}
                with chat_lock:
                    save_chat(s["u"], c)
                return self.send(200, c)
            m = re.fullmatch(r"/papi/hermes/chats/([a-z0-9]{8,16})(/messages)?", p)
            if m:
                with chat_lock:
                    c = load_chat(s["u"], m.group(1))
                    if not c:
                        return self.send(404, {"error": "unknown chat"})
                    if not m.group(2):
                        if "title" in b:
                            c["title"] = clean(b["title"], 120) or c["title"]
                        if "folder" in b:
                            c["folder"] = str(b["folder"] or "") or None
                        for k in ("pinned", "archived"):
                            if k in b:
                                c[k] = bool(b[k])
                        save_chat(s["u"], c)
                        return self.send(200, chat_meta(c))
                    msg = str(b.get("message", "")).strip()[:12000]
                    if not msg:
                        return self.send(400, {"error": "empty message"})
                    last = c["messages"][-1] if c["messages"] else None
                    if last and last.get("role") == "assistant" and last.get("status") in ("queued", "running"):
                        return self.send(409, {"error": f"{assistant_name()} is still answering in this chat."})
                with git_lock:
                    repo_sync()
                    fpath, ins = folder_instructions(s["u"], c.get("folder")) if c.get("folder") else ("", "")
                    ctx = repo_context(s["n"], s["u"])
                head = f"[ICC chat - {s['n']} ({s['u']}) - chat \"{c['title']}\"" + (f" - folder {fpath}" if fpath else "") + f". {ctx}]"
                if ins:
                    head += f"\n[Folder instructions - follow them in this chat]\n{ins}"
                title = c["title"] if c["messages"] or c["title"] != "New chat" else clean(msg, 70)
                j = start_job("chat", s, title[:80], head + "\n\n" + msg, conv=c["id"], chat=c["id"])
                with chat_lock:
                    c = load_chat(s["u"], m.group(1))
                    c["title"] = title
                    c["messages"] += [{"role": "user", "text": msg, "ts": time.time()},
                                      {"role": "assistant", "text": "", "ts": time.time(), "job": j["id"], "status": j["status"]}]
                    if j["status"] in TERMINAL:
                        c["messages"][-1].update(text="", error=j.get("error", ""))
                    c["updated"] = time.time()
                    save_chat(s["u"], c)
                return self.send(202, {"job": public_job(j, s), "chat": c})
            if p == "/papi/hermes/folders":
                with git_lock:
                    repo_sync()
                    fs = read_folders(s["u"])
                op = b.get("op")
                if op == "create":
                    fs.append({"id": secrets.token_hex(6), "name": clean(b.get("name"), 80) or "New folder", **({"parent": b["parent"]} if b.get("parent") else {})})
                    what = f"add {fs[-1]['name']}"
                else:
                    f = next((x for x in fs if x["id"] == b.get("id")), None)
                    if not f:
                        return self.send(404, {"error": "unknown folder"})
                    if op == "update":
                        if "name" in b:
                            f["name"] = clean(b["name"], 80) or f["name"]
                        if "instructions" in b:
                            f["instructions"] = str(b["instructions"] or "")
                        if "parent" in b:
                            if b["parent"]:
                                f["parent"] = str(b["parent"])
                            else:
                                f.pop("parent", None)
                        what = f"edit {f['name']}"
                    elif op == "delete":
                        for x in fs:
                            if x.get("parent") == f["id"]:
                                if f.get("parent"):
                                    x["parent"] = f["parent"]
                                else:
                                    x.pop("parent", None)
                        fs = [x for x in fs if x["id"] != f["id"]]
                        with chat_lock:
                            for meta in list_chats(s["u"]):
                                if meta.get("folder") == f["id"]:
                                    c = load_chat(s["u"], meta["id"])
                                    c["folder"] = f.get("parent")
                                    save_chat(s["u"], c)
                        what = f"delete {f['name']}"
                    else:
                        return self.send(400, {"error": "op"})
                return self.send(200, {"folders": save_folders(s, fs, what)})
            if p == "/papi/alarm/fix":
                a = {k: clean(b.get(k), 300) for k in ("key", "title", "why", "site", "kind", "id")}
                lv = str(b.get("level") or "0")
                a["level"] = min(int(lv), 3) if lv.isdigit() else 0
                if not a["key"] or not a["title"]:
                    return self.send(400, {"error": "invalid alarm"})
                with jobs_lock:
                    dup = next((x for x in JOBS.values() if x["kind"] == "alarm" and (x.get("alarm") or {}).get("key") == a["key"] and x["status"] in ("queued", "running")), None)
                if dup:
                    return self.send(200, public_job(dup, s))
                with git_lock:
                    repo_sync()
                    entry = alarm_entry(a["kind"], a["id"])
                    ctx = repo_context(s["n"], s["u"])
                levels = ["no priority (informational)", "P3 low: plan a fix", "P2 high: act today", "P1 critical: outage, act now"]
                prompt = ALARM_PROMPT.format(agent=assistant_name(), name=s["n"], user=s["u"], title=a["title"], level=levels[a["level"]], site=a["site"] or "—",
                                             kind=a["kind"] or "other", why=a["why"] or "—", entry=entry, context=ctx)
                intro = (f"**Alarm:** {a['title']}  \n**Priority:** {levels[a['level']]} · **Site:** {site_name(a['site']) if a['site'] else '—'}  \n"
                         f"**Reason:** {a['why'] or '—'}\n\n{assistant_name()} checks and fixes it; the report ends with What went wrong, Diagnosis, Fix and Result.")
                c = run_chat(s, "alarms", f"Alarm: {a['title']}", intro)
                j = start_job("alarm", s, f"Alarm: {a['title']}", prompt, alarm=a, chat=c["id"])
                attach_job(s, c, j)
                return self.send(202, public_job(j, s))
            return self.send(404, {"error": "not found"})
        except LookupError as ex:
            return self.send(409, {"error": str(ex)})
        except ValueError as ex:
            return self.send(400, {"error": f"invalid {ex}"})
        except Exception as ex:
            log("POST error", p, repr(ex))
            return self.send(500, {"error": str(ex)[:300]})

    def do_DELETE(self):
        p = urlparse(self.path).path
        try:
            s = self.need()
            if not s or not self.allow(s, "ai" if p.startswith("/papi/hermes/") else "operator"):
                return
            mc = re.fullmatch(r"/papi/hermes/chats/([a-z0-9]{8,16})", p)
            if mc:
                with chat_lock:
                    f = os.path.join(_udir(s["u"]), mc.group(1) + ".json")
                    if os.path.exists(f):
                        os.remove(f)
                return self.send(200, {"ok": True})
            m = re.fullmatch(r"/papi/todo/(\d+)", p)
            if not m:
                return self.send(404, {"error": "not found"})
            b = self.body()
            return self.send(200, {"tasks": edit_todo(s, "delete", dict(b, i=int(m.group(1))))})
        except LookupError as ex:
            return self.send(409, {"error": str(ex)})
        except Exception as ex:
            log("DELETE error", p, repr(ex))
            return self.send(500, {"error": str(ex)[:300]})


def main():
    global SESSION_SECRET
    os.makedirs(DATA, exist_ok=True)
    os.makedirs(CHAT_ROOT, exist_ok=True)
    if not SESSION_SECRET:  # persist a generated secret so sessions survive restarts
        sf = os.path.join(DATA, ".session_secret")
        if not os.path.exists(sf):
            with open(sf, "w") as f:
                f.write(secrets.token_hex(32))
            os.chmod(sf, 0o600)
        SESSION_SECRET = open(sf).read().strip().encode()
    if E("ICC_ADMIN_PASSWORD") and not E("ICC_ADMIN_PASSWORD_HASH"):
        _BOOT_HASH.append(hash_password(E("ICC_ADMIN_PASSWORD"), 100000))
    key = E("ICC_GIT_SSH_KEY", "")
    if key:
        with open(KEY_FILE, "w") as f:
            f.write(key.replace("\\n", "\n").strip() + "\n")  # .env files often carry the key on one line with \n
        os.chmod(KEY_FILE, 0o600)
    kh = E("ICC_GIT_KNOWN_HOSTS", "")
    if kh:
        with open(KNOWN_HOSTS, "w") as f:
            f.write(kh.strip() + "\n")
    if "ldap" in PROVIDERS:
        try:
            import ldap3  # noqa: F401
        except ImportError:
            log("WARNING: ldap provider enabled but ldap3 is not installed")
    if os.path.exists(JOBS_FILE):
        try:
            for k, v in json.load(open(JOBS_FILE)).items():
                v["events"] = []
                JOBS[k] = v
        except Exception as ex:
            log("jobs.json unreadable", ex)
    try:
        with git_write:
            repo_sync(force=True)
            log("config repo ready:", REPO or "(local)", BRANCH, CPATH or "/", "·", len(read_todo()[1]), "tasks,", len(inventory()["nodes"]), "nodes")
    except Exception as ex:
        log("config repo init failed (will retry on request):", ex)
    log(f"ICC {VERSION} · auth: {','.join(PROVIDERS)} · agent: {HERMES or 'none'} · metrics: {METRICS_URL or 'none'}")
    if icc_pki.enabled() and not icc_pki.configured():
        log("WARNING: ICC_PKI_URL is set but the provisioner key or kid is missing: certificates cannot be issued or revoked")
    if "local" in PROVIDERS and not local_users():
        log("WARNING: local sign-in is enabled but there are no users (set ICC_ADMIN_USER + ICC_ADMIN_PASSWORD or mount ICC_USERS_FILE)")
    backfill_run_chats()
    resume_jobs()
    if HERMES:
        threading.Thread(target=watch_inputs, daemon=True).start()
    threading.Thread(target=repo_watcher, daemon=True).start()
    icc_ldap.log = icc_alerts.log = log
    if "ldap" in PROVIDERS and icc_ldap.BIND_DN:
        threading.Thread(target=directory_refresh, daemon=True).start()
    if METRICS_URL and icc_alerts.ENABLED:
        threading.Thread(target=icc_alerts.loop, args=(alert_inventory, notify if NOTIFY_URL and NOTIFY_SECRET else None, instance_name, PUBLIC_URL), daemon=True).start()
    if icc_pki.enabled():
        threading.Thread(target=icc_pki.watcher, daemon=True).start()
    if icc_onboard.scep_enabled():  # step-ca's SCEP webhooks (challenge check, issued certificate)
        threading.Thread(target=icc_onboard.Webhook(onboard_scep_notify, log).serve, daemon=True).start()
    elif icc_onboard.SCEP_PROVISIONER:
        log("WARNING: ICC_PKI_SCEP_PROVISIONER is set but ICC_ONBOARD_WEBHOOK_HOST or the CA provisioner is missing: Apple profiles carry a PKCS#12 instead of SCEP")
    ThreadingHTTPServer.request_queue_size = 128  # default 5: a page load fires ~40 requests (nginx auth subrequests); overflow = 1 s SYN retry
    srv = ThreadingHTTPServer((E("ICC_API_BIND", "127.0.0.1"), PORT), H)
    srv.daemon_threads = True
    log("icc-api listening on", PORT)
    srv.serve_forever()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "hash-password":
        pw = sys.stdin.readline().rstrip("\n") if not sys.stdin.isatty() else getpass.getpass("Password: ")
        print(hash_password(pw))
    elif len(sys.argv) > 1 and sys.argv[1] in ("backup", "restore"):
        icc_backup.cli(sys.argv[1:], include_repo=not REPO)
    else:
        main()
