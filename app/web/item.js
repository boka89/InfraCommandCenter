/* ICC — one page per device or service (Inventory › item): Details · Metrics · Alarms · Changes · Docs (· RADIUS, policy.js).
   Route #/item?id=<inventory id>&t=<tab>. Inventory and monitoring meet here: what it is, how it is doing, what went wrong, what changed. */
(() => {
  const C = { charts: {}, docs: {}, runs: null, runsAt: 0 };
  const RANGES = [["1h", "1 h", 3600], ["6h", "6 h", 6 * 3600], ["24h", "24 h", 86400], ["7d", "7 d", 7 * 86400]];
  const find = (id) => { const I = S.invAll || S.inv; const n = I.nodes.find((x) => x.id === id); return n ? { it: n, node: true } : { it: I.services.find((x) => x.id === id), node: false }; };
  const itemAlarms = (id) => alerts().filter((a) => a.id === id);
  const itemRuns = (id) => (S.hermes || []).filter((j) => j.kind === "alarm" && j.alarm && j.alarm.id === id);
  /* which changelog entries are about this item: its name, id, short host name (pxmx02), IP, Kubernetes/Windows
     names, Proxmox guest id ("VM 131", "LXC 2002"), host names in a service's description; ranges like "k3sn01–03"
     are expanded; cluster-wide K3s changes of the item's site count for every K3s node there */
  const rxEsc = (x) => x.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const expandRanges = (t) => t.replace(/\b([a-z][a-z0-9]*?)(\d{2})\s*(?:[–—-]|\/|,\s*)\s*(\d{2})\b/g, (m, p, a, b) => {
    const x = +a, y = +b; if (y <= x || y - x > 20) return m;
    return Array.from({ length: y - x + 1 }, (_, i) => p + String(x + i).padStart(2, "0")).join(" ");
  });
  const itemKeys = (it) => {
    const k = new Set([it.name, it.id, it.k8s, it.win, it.ip].filter(Boolean).map((x) => String(x).toLowerCase()));
    for (const x of [it.name, it.id]) { const s = String(x || "").toLowerCase().split("-")[0]; if (s.length >= 4 && /\d/.test(s)) k.add(s); }
    const g = /^(qemu|lxc)\/(\d+)$/.exec(it.pve || "");
    if (g) for (const w of g[1] === "qemu" ? ["vm", "qemu"] : ["lxc", "ct", "container"]) k.add(`${w} ${g[2]}`);
    for (const h of String(it.desc || "").match(/\b[A-Za-z]+\d+-[A-Za-z]+\b/g) || []) k.add(h.toLowerCase());
    for (const x of [it.ns, it.namespace, it.app]) if (x && String(x).length > 3) k.add(String(x).toLowerCase());
    return [...k].filter((x) => x.length > 2);
  };
  const itemChanges = (it) => {
    const rx = new RegExp(`(^|[^a-z0-9.])(${itemKeys(it).map(rxEsc).join("|")})(?![a-z0-9]|\\.\\d)`, "i");
    const site = it.site && (S.invAll || S.inv).sites.find((s) => s.id === it.site);
    const k3sRx = it.k8s && site ? new RegExp(`\\b${rxEsc(site.name)}\\b[^.;]{0,40}\\bk3s\\b|\\bk3s\\b[^.;]{0,40}\\b${rxEsc(site.name)}\\b`, "i") : null;
    return (S.changelog || []).filter((e) => {
      const t = expandRanges((e.summary || "").replace(/<[^>]+>/g, " ").replace(/&[a-z]+;/g, " ").toLowerCase());
      return rx.test(t) || (k3sRx && k3sRx.test(t));
    });
  };
  window.itemLink = (id, label) => `<a href="#/item?id=${encodeURIComponent(id)}">${label}</a>`;

  /* ---------- metric queries per item ---------- */
  function queries(it, node) {
    const q = [];
    if (node) {
      const n = it;
      if (n.win) {
        q.push(["CPU", `1 - avg(rate(windows_cpu_time_seconds_total{mode="idle",hostname="${n.win}"}[5m]))`, "#818cf8", "pct"]);
        q.push(["Memory", `1 - windows_memory_available_bytes{hostname="${n.win}"} / windows_memory_physical_total_bytes{hostname="${n.win}"}`, "#14b8a6", "pct"]);
        q.push(["Disk C:", `1 - windows_logical_disk_free_bytes{volume="C:",hostname="${n.win}"} / windows_logical_disk_size_bytes{volume="C:",hostname="${n.win}"}`, "#e879f9", "pct"]);
      } else if (n.k8s) {
        q.push(["CPU", `1 - avg(rate(node_cpu_seconds_total{mode="idle",node="${n.k8s}"}[5m]))`, "#818cf8", "pct"]);
        q.push(["Memory", `1 - avg(node_memory_MemAvailable_bytes{node="${n.k8s}"} / node_memory_MemTotal_bytes{node="${n.k8s}"})`, "#14b8a6", "pct"]);
        q.push(["Root disk", `1 - avg(node_filesystem_avail_bytes{mountpoint="/",node="${n.k8s}"} / node_filesystem_size_bytes{mountpoint="/",node="${n.k8s}"})`, "#e879f9", "pct"]);
      } else if (n.pve) {
        q.push(["CPU", `max(pve_cpu_usage_ratio{id="${n.pve}"})`, "#818cf8", "pct"]);
        q.push(["Memory", `max(pve_memory_usage_bytes{id="${n.pve}"}) / max(pve_memory_size_bytes{id="${n.pve}"})`, "#14b8a6", "pct"]);
        if (n.pve.startsWith("node/")) q.push(["Root disk", `max(pve_disk_usage_bytes{id="${n.pve}"}) / max(pve_disk_size_bytes{id="${n.pve}"})`, "#e879f9", "pct"]);
        else q.push(["Network in", `max(rate(pve_network_receive_bytes{id="${n.pve}"}[5m]))`, "#38bdf8", "bps"]);
      }
    }
    if (it.probe !== "none" && (node ? it.probe : true)) {
      q.push(["Reachable", `probe_success{probe_id="${it.id}"}`, "#30a46c", "up"]);
      q.push(["Response time", `probe_duration_seconds{probe_id="${it.id}"}`, "#f59e0b", "ms"]);
    }
    return q;
  }
  const fmtV = (v, kind) => (v == null || isNaN(v) ? "—" : kind === "pct" ? pct(v) : kind === "ms" ? ms(v) : kind === "up" ? (v >= 0.999 ? "up" : `${Math.round(v * 100)} %`) : kind === "bps" ? `${(v * 8 / 1e6).toFixed(v * 8 / 1e6 < 10 ? 2 : 0)} Mbit/s` : String(v));
  /* the axis ends now, not at the last sample; gaps stay gaps, and an old last value is not called "now" */
  function chart(series, color, kind, step = 60) {
    if (!series || !series.length || series[0].values.length < 2) return '<div class="faint ic-nodata">no data in this range</div>';
    const W = 640, H = 120, pts = series[0].values.map(([t, v]) => [t, parseFloat(v)]);
    const t0 = pts[0][0], tl0 = pts[pts.length - 1][0], t1 = Math.max(tl0, Date.now() / 1000), old = t1 - tl0 > 2 * step + 300;
    const mx = kind === "pct" || kind === "up" ? 1 : Math.max(...pts.map((p) => p[1])) * 1.15 || 1;
    const xy = pts.map(([t, v]) => [((t - t0) / (t1 - t0 || 1)) * W, H - 2 - (v / mx) * (H - 8)]);
    const parts = []; xy.forEach((p, i) => { if (!i || pts[i][0] - pts[i - 1][0] > 1.5 * step) parts.push([]); parts[parts.length - 1].push(p); });
    const line = (ps) => ps.map((p, i) => `${i ? "L" : "M"}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join("");
    const d = parts.map(line).join(""), area = parts.map((ps) => `${line(ps)}L${ps[ps.length - 1][0].toFixed(1)},${H}L${ps[0][0].toFixed(1)},${H}Z`).join("");
    const vals = pts.map((p) => p[1]), last = vals[vals.length - 1], peak = Math.max(...vals), avg = vals.reduce((a, b) => a + b, 0) / vals.length;
    const tl = (t) => new Date(t * 1000).toLocaleString(undefined, { timeZone: S_TZ, ...(t1 - t0 > 2 * 86400 ? { month: "short", day: "numeric" } : { hour: "2-digit", minute: "2-digit" }) });
    return `<div class="ic-stats">${old ? `<span class="ic-old">no data for ${dur(t1 - tl0)} · last <b>${fmtV(last, kind)}</b></span>` : `<span>now <b>${fmtV(last, kind)}</b></span>`}<span>${kind === "up" ? "availability" : "avg"} <b>${fmtV(avg, kind === "up" ? "pct" : kind)}</b></span>${kind === "up" ? "" : `<span>peak <b>${fmtV(peak, kind)}</b></span>`}</div>
      <svg class="ic-chart" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none"><path d="M0,${H / 2}H${W}" class="g"/><path class="a" d="${area}" fill="${color}"/><path class="l" d="${d}" stroke="${color}"/></svg>
      <div class="ic-axis"><span>${tl(t0)}</span><span>${tl((t0 + t1) / 2)}</span><span>${tl(t1)}</span></div>`;
  }
  async function loadCharts(it, node, rng) {
    const key = `${it.id}|${rng}`, c = C.charts[key];
    if (c && (c.loading || Date.now() - c.at < 60000)) return;
    C.charts[key] = { ...(c || {}), loading: true, at: Date.now() };
    const R = RANGES.find((r) => r[0] === rng) || RANGES[1], step = Math.max(60, Math.round(R[2] / 160));
    const qs = queries(it, node);
    const res = await Promise.all(qs.map((q) => promr(q[1], R[2], step).catch(() => [])));
    C.charts[key] = { at: Date.now(), html: qs.map((q, i) => `<div class="card ic-card"><div class="title"><h2>${esc(q[0])}</h2></div>${chart(res[i], q[2], q[3], step)}</div>`).join("") };
    if (current === "item") render();
  }
  async function loadDocs(it) {
    if (!it.docs || C.docs[it.docs]) return;
    C.docs[it.docs] = { loading: true };
    const [path, anchor] = it.docs.split("#");
    try {
      const pg = await papi("GET", `/docs/page?path=${encodeURIComponent(path.replace(/^\/+/, ""))}`);
      const box = document.createElement("div"); box.innerHTML = pg.html;
      box.querySelectorAll("pre.mermaid").forEach((m) => { m.outerHTML = '<p class="faint">(diagram: open the page in Docs)</p>'; });
      let html = box.innerHTML;
      const h = anchor && box.querySelector(`[id="${CSS.escape(anchor)}"]`);
      if (h && /^H[1-6]$/.test(h.tagName)) { // only the section the inventory points at: the heading up to the next heading of the same or a higher level
        const lv = +h.tagName[1], out = [h.outerHTML];
        for (let el = h.nextElementSibling; el && !(/^H[1-6]$/.test(el.tagName) && +el.tagName[1] <= lv); el = el.nextElementSibling) out.push(el.outerHTML);
        html = out.join("");
      }
      C.docs[it.docs] = { html, title: pg.title || path };
    } catch (e) { C.docs[it.docs] = { error: e.message }; }
    if (current === "item") render();
  }
  async function loadRuns() {
    if (Date.now() - C.runsAt < 20000) return;
    C.runsAt = Date.now();
    try { C.runs = Object.fromEntries((await papi("GET", "/hermes/chats")).chats.filter((c) => c.folder === "alarms").map((c) => [c.id, c])); } catch (_) { C.runs = C.runs || {}; }
    if (current === "item") render();
  }

  /* ---------- tabs ---------- */
  function details(it, node, st) {
    const I = S.invAll || S.inv;
    if (node) {
      const n = it, live = nodeLive(n), parent = I.nodes.find((x) => x.id === n.parent);
      const children = I.nodes.filter((x) => x.parent === n.id), svcs = I.services.filter((x) => x.runs_on === n.id);
      const meter = (l, v, extra = "") => (v == null ? "" : `<div class="meter"><span>${l}</span><span class="muted">${pct(v)}${extra}</span>${bar(v)}</div>`);
      const meters = meter("CPU", live.cpu) + meter("Memory", live.mem, live.memMax ? ` · ${gib(live.memB)} / ${gib(live.memMax)}` : "") + meter("Disk", live.disk);
      return `<div class="grid g2"><div class="card"><dl class="kv">
        <dt>Role</dt><dd>${esc(n.role || "—")}</dd><dt>OS / model</dt><dd>${esc(n.os || "—")}</dd>
        <dt>IP</dt><dd class="mono">${esc(n.ip || "—")}</dd>${n.url ? `<dt>Web UI</dt><dd><a href="${esc(n.url)}" target="_blank" rel="noopener">${esc(n.url)}</a></dd>` : ""}
        <dt>Runs on</dt><dd>${parent ? itemLink(parent.id, esc(parent.name)) : "—"}</dd>
        ${children.length ? `<dt>Hosts</dt><dd>${children.map((c) => itemLink(c.id, esc(c.name))).join(", ")}</dd>` : ""}
        ${svcs.length ? `<dt>Services</dt><dd>${svcs.map((s) => itemLink(s.id, esc(s.name))).join(", ")}</dd>` : ""}
        <dt>Probe</dt><dd>${esc(n.probe || "none")}${byProbe("probeDur", n.id) != null ? ` · ${ms(byProbe("probeDur", n.id))}` : ""}</dd>
        ${n.pve ? `<dt>Proxmox</dt><dd class="mono">${esc(n.pve)}</dd>` : ""}${n.k8s ? `<dt>Kubernetes</dt><dd class="mono">${esc(n.k8s)}</dd>` : ""}
        <dt>Priority</dt><dd>${esc(n.priority || "default")}</dd>
        ${n.notes ? `<dt>Notes</dt><dd>${esc(n.notes)}</dd>` : ""}</dl></div>
        <div class="card"><div class="title"><h2>Now</h2>${live.uptime ? `<span class="faint">up ${dur(live.uptime)}</span>` : ""}</div>${meters || '<div class="faint">No live resource metrics for this item.</div>'}
        ${st.why.length ? `<div class="banner" style="margin-top:12px">${esc(st.why.join(" · "))}</div>` : ""}</div></div>`;
    }
    const x = it, a = x.argocd ? argo(x.argocd) : null, host = x.runs_on && I.nodes.find((n) => n.id === x.runs_on);
    const tls = byProbe("probeTls", x.id), code = byProbe("probeCode", x.id), d = byProbe("probeDur", x.id);
    return `<div class="grid g2"><div class="card"><dl class="kv">
      <dt>Description</dt><dd>${esc(x.desc || "—")}</dd><dt>Category</dt><dd>${esc(x.category || "—")}</dd>
      ${x.url ? `<dt>URL</dt><dd><a href="${esc(x.url)}" target="_blank" rel="noopener">${esc(x.url)}</a></dd>` : ""}
      <dt>Runs on</dt><dd>${host ? itemLink(host.id, esc(host.name)) : "—"}</dd>
      ${a ? `<dt>ArgoCD</dt><dd>${esc(a.name)} · <span class="pill ${a.sync === "Synced" ? "ok" : "warn"}">${esc(a.sync)}</span> <span class="pill ${a.health === "Healthy" ? "ok" : a.health === "Degraded" ? "bad" : "warn"}">${esc(a.health)}</span>${a.ns ? ` <span class="mono sub">${esc(a.ns)}</span>` : ""}</dd>` : ""}
      <dt>Probe</dt><dd>${esc(x.probe || "http")}${code ? ` · HTTP ${code}` : ""}${d != null ? ` · ${ms(d)}` : ""}</dd>
      <dt>TLS</dt><dd>${x.tls === "self-signed" ? "self-signed (expiry not monitored)" : tls != null && tls > 0 ? `${Math.floor(tls / 86400)} days left` : "—"}</dd>
      <dt>Priority</dt><dd>${esc(x.priority || "default")}</dd></dl></div>
      <div class="card"><div class="title"><h2>Now</h2></div>${st.why.length ? `<div class="banner ${st.s === "down" ? "bad" : ""}">${esc(st.why.join(" · "))}</div>` : st.s === "up" ? `<div class="alert-ok">${dot("up")} Healthy</div>` : `<div class="faint">${dot(st.s)} ${st.s === "unknown" ? "No data yet" : esc(st.s)}</div>`}</div></div>`;
  }
  function metrics(it, node, p) {
    const rng = RANGES.some((r) => r[0] === p.r) ? p.r : "6h", c = C.charts[`${it.id}|${rng}`];
    loadCharts(it, node, rng);
    const G = S.inv.grafana || {}, NL = G.nodeLinks || {};
    const tpl = (k) => (node && NL[k] && G.url ? G.url.replace(/\/$/, "") + NL[k].replace(/\{(\w+)\}/g, (_, f) => encodeURIComponent(it[f] || "")) : null);
    const gLink = (it.win && tpl("win")) || (it.k8s && tpl("k8s")) || (it.pve && tpl("pve")) || null;
    return `<div class="filters"><div class="seg">${RANGES.map(([v, l]) => `<a class="btn-seg ${v === rng ? "on" : ""}" href="#/item?id=${encodeURIComponent(it.id)}&t=metrics&r=${v}">${l}</a>`).join("")}</div><span class="sp"></span>${gLink ? `<a href="${esc(gLink)}" target="_blank" rel="noopener">Open in Grafana${icon("external", "xs")}</a>` : ""}</div>
      ${c && c.html != null ? (c.html ? `<div class="grid g2">${c.html}</div>` : '<div class="card"><div class="empty">No time series for this item (no probe and no Proxmox, Kubernetes or Windows metrics).</div></div>') : '<div class="card"><div class="faint">loading…</div></div>'}`;
  }
  function alarmsTab(it) {
    const al = itemAlarms(it.id), runs = itemRuns(it.id);
    loadRuns();
    const res = (j) => { const c = j.chat && C.runs && C.runs[j.chat]; return c && c.result && typeof resultPill === "function" ? resultPill(c.result) : `<span class="faint">${esc(j.status)}</span>`; };
    return `<div class="card"><div class="title"><h2>Open now</h2></div>
      ${al.length ? `<ul class="list">${al.map((a) => `<li>${dot(a.s)}<div style="flex:1"><div class="row"><b>${esc(a.name)}</b><span class="sp"></span>${(alertLevel(a) > 0 && lvlChip(alertLevel(a))) || '<span class="faint" style="font-size:12px">no priority</span>'}${alarmAction(a)}</div><div class="muted">${esc(a.why)}</div></div></li>`).join("")}</ul>` : `<div class="alert-ok">${dot("up")} No open alarm.</div>`}</div>
      <div class="card" style="margin-top:16px"><div class="title"><h2>${esc(AGENT())} fixes</h2><a href="#/hermes?f=alarms">All alarm runs</a></div>
      ${runs.length ? `<table class="tbl"><thead><tr><th>Started</th><th>Alarm</th><th>Result</th></tr></thead><tbody>${runs.map((j) => `<tr><td class="faint">${esc(fmtDT((j.started || j.created) * 1000))}</td><td>${j.chat ? `<a href="#/hermes?c=${esc(j.chat)}">${esc(j.title.replace(/^Alarm: /, ""))}</a>` : esc(j.title)}</td><td>${["running", "queued"].includes(j.status) ? '<span class="sdot busy"></span> working' : res(j)}</td></tr>`).join("")}</tbody></table>` : '<div class="faint">No fix runs for this item yet.</div>'}</div>`;
  }
  function changesTab(it) {
    const ch = itemChanges(it);
    return `<div class="card">${ch.length ? `<ul class="list">${ch.slice(0, 40).map((e) => `<li><span class="when">${chgChip(e)}<br>${esc(e.ts.slice(0, 10))}</span><div>${e.summary} ${e.href ? (e.href.startsWith("#/") ? `<a href="${esc(e.href)}" aria-label="Details">${icon("docs", "xs")}</a>` : `<a href="${esc(e.href)}" target="_blank" rel="noopener" aria-label="Details">${icon("external", "xs")}</a>`) : ""}</div></li>`).join("")}</ul>`
      : `<div class="empty">No changelog entry mentions <b>${esc(it.name)}</b>.</div>`}</div>`;
  }
  function docsTab(it) {
    if (!it.docs) return `<div class="card"><div class="empty">No documentation linked. Add <code>docs: &lt;page&gt;#&lt;section&gt;</code> to this item in inventory.yaml.</div></div>`;
    if (!(ICC().docs || {}).integrated || /^https?:/.test(it.docs)) return `<div class="card">${docLink(it.docs, "Open the documentation")}</div>`;
    loadDocs(it);
    const d = C.docs[it.docs];
    return `<div class="card"><div class="title"><h2>${esc((d && d.title) || "Documentation")}</h2>${docLink(it.docs, "Open in Docs")}</div>
      ${!d || d.loading ? '<div class="faint">loading…</div>' : d.error ? `<div class="empty">${esc(d.error)}</div>` : `<article class="dcontent ic-doc">${d.html}</article>`}</div>`;
  }

  function endpointPage(p, it) {  /* BYOD endpoint (endpoints.js): details + certificates/RADIUS */
    const tab = p.t === "radius" ? "radius" : "details";
    const tabs = [["details", "Details"], ["radius", "Certificates &amp; RADIUS"]];
    return `<div class="crumbs"><a href="#/endpoints">Policy › Endpoints</a></div>
      <div class="ic-head">${dot(it.status === "enrolled" ? "up" : "unknown", it.status)}<h1>${esc(it.name)}</h1>${it.site ? sitePill(it.site) : ""}<span class="pill">endpoint</span>
        <span class="pill ${it.status === "pending" ? "idle" : "ok"}">${it.status === "enrolled" ? "enrolled" : it.status === "mab" ? "MAB" : "waiting"}</span></div>
      <div class="tabs">${tabs.map(([t, l]) => `<a href="#/item?id=${encodeURIComponent(it.id)}${t === "details" ? "" : `&t=${t}`}" class="${t === tab ? "on" : ""}">${l}</a>`).join("")}</div>
      ${tab === "radius" && window.ICCPki ? window.ICCPki.itemTab(it) : window.ICCEndpoints.details(it)}`;
  }

  PAGES.item = (p) => {
    const { it, node } = find(p.id || "");
    if (!it && window.ICCEndpoints && (ICC().features || {}).endpoints) {
      const ep = window.ICCEndpoints.get(p.id || "");
      if (ep === undefined) return '<div class="card"><div class="empty">Loading…</div></div>';
      if (ep) return endpointPage(p, ep);
    }
    if (!it) return `<div class="card"><div class="empty">No inventory item <code>${esc(p.id || "")}</code>. <a href="#/devices">Back to the inventory</a></div></div>`;
    const st = node ? nodeStatus(it) : svcStatus(it), al = itemAlarms(it.id), lv = levelOf(al), ch = itemChanges(it).length;
    const radius = !!(node && window.ICCPki && window.ICCPki.enabled());
    const tab = ["details", "metrics", "alarms", "changes", "docs", ...(radius ? ["radius"] : [])].includes(p.t) ? p.t : "details";
    const tabs = [["details", "Details"], ["metrics", "Metrics"], ["alarms", `Alarms${al.length ? ` <span class="pill ${lv >= 2 ? "bad" : "warn"}">${al.length}</span>` : ""}`], ["changes", `Changes${ch ? ` <span class="faint">${ch}</span>` : ""}`], ["docs", "Docs"], ...(radius ? [["radius", "RADIUS"]] : [])];
    const back = node ? (it.k8s ? ["k8s", "Kubernetes"] : ["devices", "Devices"]) : ["services", "Services"];
    const body = tab === "metrics" ? metrics(it, node, p) : tab === "alarms" ? alarmsTab(it) : tab === "changes" ? changesTab(it) : tab === "docs" ? docsTab(it)
      : tab === "radius" ? window.ICCPki.itemTab(it) : details(it, node, st);
    return `<div class="crumbs"><a href="#/${back[0]}">Inventory › ${back[1]}</a></div>
      <div class="ic-head">${it.logo ? logoImg(it.logo, "lg md", it.name) : ""}${dot(st.s, st.why.join(", ") || st.s)}<h1>${esc(it.name)}</h1>
        ${sitePill(it.site)}<span class="pill">${node ? esc(typeName(it.type)) : esc(it.category || "service")}</span>${it.expect === "stopped" ? '<span class="pill idle">expected stopped</span>' : ""}${lvlChip(lv, lv ? undefined : "")}
        <span class="sp"></span>${it.url ? `<a class="btn ghost sm" href="${esc(it.url)}" target="_blank" rel="noopener">Open${icon("external", "xs")}</a>` : ""}</div>
      <div class="tabs">${tabs.map(([t, l]) => `<a href="#/item?id=${encodeURIComponent(it.id)}${t === "details" ? "" : `&t=${t}`}" class="${t === tab ? "on" : ""}">${l}</a>`).join("")}</div>${body}`;
  };
})();
