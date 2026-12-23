# SPDX-License-Identifier: Apache-2.0
"""Alarms without a browser: every minute ICC checks the same things the Alarms page shows and tells people about
new alarms and their end, through the Hermes webhook, a chat webhook and/or e-mail.

An alarm counts after two checks in a row (no message for a one-minute blip) and is over after two clean checks.
When the metrics backend does not answer, nothing is opened or closed; after five minutes that is reported itself.
"""
import json
import os
import re
import smtplib
import ssl
import threading
import time
import urllib.parse
import urllib.request
from email.message import EmailMessage

E = os.environ.get


def _flag(name, default):
    v = (E(name) or "").strip().lower()
    return default if not v else v in ("1", "true", "yes", "on")


ENABLED = _flag("ICC_ALERTS", True)
METRICS_URL = E("ICC_METRICS_URL", "").rstrip("/")
AUTH = E("ICC_METRICS_AUTH_HEADER", "")
INTERVAL = max(5, int(E("ICC_ALERT_INTERVAL_S", "60") or 60))
MIN_LEVEL = {"P1": 3, "P2": 2, "P3": 1}.get((E("ICC_ALERT_MIN_PRIORITY") or "P2").upper(), 2)
WEBHOOK = E("ICC_ALERT_WEBHOOK_URL", "")
SMTP_HOST = E("ICC_SMTP_HOST", "")
SMTP_PORT = int(E("ICC_SMTP_PORT", "587") or 587)
SMTP_TLS = (E("ICC_SMTP_TLS") or ("ssl" if SMTP_PORT == 465 else "starttls")).lower()   # starttls | ssl | none
SMTP_USER = E("ICC_SMTP_USER", "")
SMTP_PASSWORD = E("ICC_SMTP_PASSWORD", "")
SMTP_FROM = E("ICC_SMTP_FROM", "") or SMTP_USER
SMTP_TO = [a.strip() for a in E("ICC_ALERT_EMAIL_TO", "").split(",") if a.strip()]
STATE_FILE = os.path.join(E("ICC_DATA_DIR", "/data"), "alerts.json")
CONFIRM = 2          # checks in a row before an alarm opens or closes
BLIND_S = 300        # no metrics for this long is an alarm of its own
MAX_TRIES = 60
PNAME = {3: "P1", 2: "P2", 1: "P3", 0: "—"}
log = print

QUERIES = {
    "probe": "probe_success", "tls": "probe_ssl_earliest_cert_expiry - time()", "pve": "pve_up",
    "k8s": 'kube_node_status_condition{condition="Ready",status="true"}', "win": 'up{job="windows-exporter"}',
    "argo": "argocd_app_info", "lh": "longhorn_volume_robustness",
}
_lock = threading.Lock()
_state = {"open": {}, "outbox": [], "checkedAt": 0, "okAt": 0, "error": "", "blind": False}
_ctx = {"hermes": None, "name": lambda: "ICC", "url": ""}


# ------------------------------------------------------------------ status model (same rules as app/web/app.js)
def query(expr):
    req = urllib.request.Request(f"{METRICS_URL}/api/v1/query?query=" + urllib.parse.quote(expr), headers={"Authorization": AUTH} if AUTH else {})
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.loads(r.read())
    return [(x["metric"], float(x["value"][1])) for x in d["data"]["result"]]


def _rank(p):
    return {"p1": 3, "p2": 2, "p3": 1, "none": 0}.get(str(p or "").lower())


def evaluate(inv, m):
    """-> {key: {name, site, why, level}}"""
    def val(q, label, want):
        return next((v for lb, v in m[q] if lb.get(label) == want), None)
    sites = {s.get("id"): s.get("name") for s in inv.get("sites") or []}
    out, groups = {}, {}

    def add(key, name, site, why, level):
        out[key] = {"name": name, "site": sites.get(site) or site or "", "why": why, "level": level}
    for n in inv["nodes"]:
        why, off = [], n.get("expect") == "stopped"
        if n.get("pve") and val("pve", "id", n["pve"]) == 0 and not off:
            why.append("Proxmox: not running")
        if n.get("k8s") and val("k8s", "node", n["k8s"]) == 0:
            why.append("K8s node NotReady")
        if val("probe", "probe_id", n.get("id")) == 0 and not off:
            why.append(f"probe {n.get('probe') or 'http'} failed")
        g = None if off else "Proxmox cluster" if str(n.get("pve") or "").startswith("node/") else "Kubernetes cluster" if n.get("k8s") else None
        if g:
            groups.setdefault((n.get("site"), g), []).append((n, bool(why)))
        o = _rank(n.get("priority"))
        if why:
            add(f"node:{n.get('id')}", n.get("name") or n.get("id"), n.get("site"), ", ".join(why), 2 if o is None else o)
        elif n.get("win") and val("win", "hostname", n["win"]) == 0:
            add(f"node:{n.get('id')}", n.get("name") or n.get("id"), n.get("site"), "windows_exporter not scraped", 1 if o is None else max(0, o - 1))
    for (site, g), ns in groups.items():
        if len(ns) > 1 and all(down for _, down in ns):
            add(f"other:{g}:{site}", g, site, f"all {len(ns)} nodes down", 3)
    for x in inv["services"]:
        o, key, name = _rank(x.get("priority")), f"svc:{x.get('id')}", x.get("name") or x.get("id")
        why, level = [], 0
        if val("probe", "probe_id", x.get("id")) == 0:
            why.append("probe failed")
            level = 2 if o is None else o
        app = next((lb for lb, _ in m["argo"] if x.get("argocd") and lb.get("name") == x["argocd"]), None)
        if app and app.get("health_status") in ("Degraded", "Missing"):
            why.append(f"ArgoCD {app['health_status']}")
            level = max(level, 2 if o is None else o)
        t = val("tls", "probe_id", x.get("id"))
        if t is not None and t < 14 * 86400 and x.get("tls") != "self-signed":
            why.append(f"TLS expires in {int(t // 86400)}d")
            level = max(level, (2 if t < 7 * 86400 else 1) if o is None else max(0, o - 1))
        if why:
            add(key, name, x.get("site"), ", ".join(why), level)
    for lb, v in m["lh"]:  # one numeric series per volume, or one per state (state="faulted" 1)
        code = {"degraded": 2, "faulted": 3}.get(lb.get("state"), 0) if "state" in lb and v == 1 else v if "state" not in lb else 0
        if code >= 2:
            vol = lb.get("pvc") or lb.get("volume") or "?"
            add(f"other:Longhorn {vol}", f"Longhorn {vol}", lb.get("site"), "faulted" if code == 3 else "degraded (redundancy lost)", 2 if code == 3 else 1)
    return out


# ------------------------------------------------------------------ channels
def channels():
    out = []
    if _ctx["hermes"]:
        out.append("hermes")
    if WEBHOOK:
        out.append("webhook")
    if SMTP_HOST and SMTP_TO:
        out.append("email")
    return out


def _webhook(text):
    host = urllib.parse.urlparse(WEBHOOK).hostname or ""
    if host.endswith(("discord.com", "discordapp.com")):
        body = {"content": text[:1900], "allowed_mentions": {"parse": []}}
    else:  # Slack, Mattermost, Teams workflows and most others read `text`; Slack writes bold with one star
        body = {"text": re.sub(r"\*\*(.+?)\*\*", r"*\1*", text)[:3500]}
    req = urllib.request.Request(WEBHOOK, data=json.dumps(body).encode(), method="POST", headers={"Content-Type": "application/json", "User-Agent": "infra-command-center"})
    urllib.request.urlopen(req, timeout=15).read()


def _email(text, subject):
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = subject, SMTP_FROM, ", ".join(SMTP_TO)
    m.set_content(text.replace("**", ""))
    ctx = ssl.create_default_context()
    with (smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=20, context=ctx) if SMTP_TLS == "ssl" else smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20)) as c:
        if SMTP_TLS == "starttls":
            c.starttls(context=ctx)
        if SMTP_USER:
            c.login(SMTP_USER, SMTP_PASSWORD)
        c.send_message(m)


def send(channel, text, subject):
    """-> error text, empty when it was delivered"""
    try:
        if channel == "hermes":
            return "" if _ctx["hermes"](text) else "the webhook did not accept the message"
        _webhook(text) if channel == "webhook" else _email(text, subject)
        return ""
    except Exception as ex:  # noqa: BLE001
        return re.sub(r"https?://\S+", "<url>", f"{type(ex).__name__}: {ex}")[:200]   # a webhook URL is a secret


def send_test(who):
    return [{"channel": c, "ok": not e, "error": e} for c, e in ((c, send(c, f"✅ **Test message** from {_ctx['name']()}, sent by {who}.", f"[{_ctx['name']()}] Test message")) for c in channels())]


# ------------------------------------------------------------------ state
def _dur(s):
    return f"{int(s // 86400)} d {int(s % 86400 // 3600)} h" if s >= 86400 else f"{int(s // 3600)} h {int(s % 3600 // 60)} min" if s >= 3600 else f"{max(1, int(s // 60))} min"


def step(now, found, state):
    """found: {key: alarm} of this check, or None when the metrics did not answer. Changes state, -> (new alarms, ended alarms)"""
    new, ended = [], []
    if found is None:
        return new, ended
    for k, a in found.items():
        o = state["open"].setdefault(k, {"since": now, "hits": 0, "told": 0})
        o.update(a, hits=o["hits"] + 1, misses=0)
        if o["hits"] >= CONFIRM and a["level"] >= MIN_LEVEL and a["level"] > o["told"]:
            o["told"] = a["level"]
            new.append(dict(o, key=k))
    for k in [k for k in state["open"] if k not in found]:
        o = state["open"][k]
        o["misses"] = o.get("misses", 0) + 1
        if o["hits"] < CONFIRM or o["misses"] >= CONFIRM:
            del state["open"][k]
            if o["told"]:
                ended.append(dict(o, key=k))
    return new, ended


def message(now, new, ended):
    def row(a, icon, tail):
        return f"{icon} **{PNAME[a['level']]} {a['name']}**" + (f" ({a['site']})" if a["site"] else "") + f": {tail}"
    rows = [row(a, "🔴" if a["level"] == 3 else "🟠", a["why"]) for a in sorted(new, key=lambda a: -a["level"])]
    rows += [row(a, "🟢", f"OK again after {_dur(now - a['since'])}") for a in ended]
    more = len(rows) - 15
    return "\n".join(rows[:15] + ([f"… and {more} more"] if more > 0 else []) + ([f"{_ctx['url']}/#/alarms"] if _ctx["url"] else []))


def subject(new, ended):
    a = (sorted(new, key=lambda a: -a["level"]) or ended)[0]
    n = len(new) + len(ended) - 1
    return f"[{_ctx['name']()}] " + (f"{PNAME[a['level']]} {a['name']}: {a['why']}" if new else f"OK again: {a['name']}") + (f" (+{n} more)" if n else "")


def _queue(text, subj):
    _state["outbox"] += [{"channel": c, "text": text, "subject": subj, "tries": 0} for c in channels()]
    del _state["outbox"][:-100]


def _deliver():
    for x in list(_state["outbox"]):
        err = send(x["channel"], x["text"], x["subject"])
        x["tries"] += 1
        x["error"] = err
        if err:
            log("alert", x["channel"], "failed:", err)
        if not err or x["tries"] >= MAX_TRIES:
            with _lock:
                _state["outbox"].remove(x)


def _save():
    with os.fdopen(os.open(STATE_FILE + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(_state, f, ensure_ascii=False)
    os.replace(STATE_FILE + ".tmp", STATE_FILE)


def check(inventory):
    now = time.time()
    try:
        found, err = evaluate(inventory(), {k: query(q) for k, q in QUERIES.items()}), ""
    except Exception as ex:  # noqa: BLE001
        found, err = None, f"{type(ex).__name__}: {getattr(ex, 'reason', ex)}"[:200]
    with _lock:
        _state["checkedAt"] = now
        _state["error"] = err
        if found is None:
            _state["okAt"] = _state["okAt"] or now
            if now - _state["okAt"] > BLIND_S and not _state["blind"]:
                _state["blind"] = True
                log("alerts: no metrics:", err)
                _queue(f"⚪ **No metrics for {_dur(now - _state['okAt'])}**: ICC cannot see whether anything is down. {err}", f"[{_ctx['name']()}] No metrics: monitoring is blind")
        else:
            if _state["blind"]:
                _queue(f"🟢 **Metrics are back** after {_dur(now - _state['okAt'])}.", f"[{_ctx['name']()}] Metrics are back")
            _state.update(okAt=now, blind=False)
            new, ended = step(now, found, _state)
            if new or ended:
                _queue(message(now, new, ended), subject(new, ended))
                log("alerts:", len(new), "new,", len(ended), "ended")
        _save()
    _deliver()


def loop(inventory, hermes, name, url):
    _ctx.update(hermes=hermes, name=name, url=url)
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            _state.update(json.load(f))
    except (FileNotFoundError, ValueError):
        pass
    log("alerts: checking every", INTERVAL, "s, channels:", ", ".join(channels()) or "none")
    while True:
        try:
            check(inventory)
        except Exception as ex:  # noqa: BLE001 - alerting must survive anything
            log("alerts", repr(ex))
        time.sleep(INTERVAL)


def view():
    with _lock:
        return {"enabled": ENABLED and bool(METRICS_URL), "channels": channels(), "minPriority": PNAME[MIN_LEVEL], "interval": INTERVAL,
                "checkedAt": _state["checkedAt"], "okAt": _state["okAt"], "error": _state["error"], "blind": _state["blind"],
                "undelivered": sum(1 for x in _state["outbox"] if x["tries"]), "emailTo": len(SMTP_TO) if SMTP_HOST else 0,
                "open": {k: {"since": o["since"], "told": o["told"]} for k, o in _state["open"].items() if o["hits"] >= CONFIRM}}
