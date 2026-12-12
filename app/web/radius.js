/* RADIUS views of the Policy page (rules, NAS clients, login log, RADIUS servers) and the RADIUS settings on an
   inventory device. Data: /papi/radius (radius.yaml + radius-devices.yaml in the config repository, events and agent
   health from the data volume). Every save is a commit; the RADIUS agents pick it up within one poll.
   SPDX-License-Identifier: Apache-2.0 */
(() => {
  const R = (S.radius = { data: null, dev: {}, err: "", note: "", busy: "", loading: false, rules: null, edit: -1, nas: null, test: {}, testRes: null,
    lq: "", ld: "all", devForm: {} });
  const rerender = () => { if (POLICY_ROUTES.includes(current) || current === "item") render(); };
  const clone = (x) => JSON.parse(JSON.stringify(x));
  const list = (s) => String(s || "").split(/[\s,]+/).map((x) => x.trim()).filter(Boolean);
  const when = (iso) => (iso ? fmtDT(Date.parse(iso)) : "—");
  const decPill = (d) => `<span class="pill ${d === "accept" ? "ok" : "bad"}">${d === "accept" ? "accepted" : "rejected"}</span>`;
  const msgs = () => `${R.err ? `<div class="acc-err">${esc(R.err)}</div>` : ""}${R.note ? `<div class="card pki-note">${esc(R.note)}</div>` : ""}`;

  async function load(device) {
    if (R.loading) return; R.loading = true;
    try {
      if (device) R.dev[device] = await papi("GET", `/radius?device=${encodeURIComponent(device)}`);
      else { R.data = await papi("GET", "/radius"); if (R.edit < 0) { R.rules = clone(R.data.policies); R.nas = clone(R.data.nasClients); } }
      R.err = "";
    } catch (e) { R.err = e.message; }
    R.loading = false; rerender();
  }
  async function save(section, value, what) {
    R.busy = section; R.err = ""; R.note = ""; rerender();
    try { R.data = await papi("POST", "/radius/save", { section, value }); R.rules = clone(R.data.policies); R.nas = clone(R.data.nasClients); R.edit = -1; R.note = `${what} saved. The RADIUS servers apply it within a few seconds.`; }
    catch (e) { R.err = e.message; }
    R.busy = ""; rerender();
  }
  async function test() {
    R.busy = "test"; rerender();
    try { R.testRes = await papi("POST", "/radius/test", R.test); R.err = ""; } catch (e) { R.err = e.message; R.testRes = null; }
    R.busy = ""; rerender();
  }

  /* ---------- servers (agents) ---------- */
  function agentsCard(d) {
    const rows = d.agents || [];
    const body = rows.length ? `<table class="tbl acc-tbl"><thead><tr><th>Server</th><th>Status</th><th>Policy</th><th>CRL valid until</th><th>Server certificate</th><th>NAS clients</th><th>Logins</th></tr></thead><tbody>
      ${rows.map((a) => `<tr><td class="mono">${esc(a.name)}</td>
        <td>${a.online ? '<span class="pill ok">online</span>' : `<span class="pill bad">last seen ${esc(when(a.seenAt))}</span>`}${a.bundleError ? `<div class="sub acc-hint">${esc(a.bundleError)}</div>` : ""}</td>
        <td>${a.current ? '<span class="pill ok">current</span>' : '<span class="pill warn">updating</span>'}</td>
        <td>${esc(when(a.crlNextUpdate))}</td><td>${esc(when(a.serverCertNotAfter))}${d.canManage ? ` <button class="ghost sm" data-rad-renew="${esc(a.name)}" ${R.busy ? "disabled" : ""} title="Have this RADIUS pod re-key itself and get a new certificate">${R.busy === "renew" ? "Renewing…" : "Renew"}</button>` : ""}</td>
        <td>${a.nasClients ?? "—"}${(a.missingSecrets || []).length ? ` <span class="pill warn" title="Secret keys missing in the NAS secret: ${esc(a.missingSecrets.join(", "))}">${a.missingSecrets.length} without secret</span>` : ""}</td>
        <td class="faint">${a.accepts || 0} accepted · ${a.rejects || 0} rejected</td></tr>`).join("")}</tbody></table>`
      : `<div class="empty">${d.enabled ? "No RADIUS server has reported yet." : "The RADIUS servers are not deployed (radius.enabled in the Helm values). You can prepare rules and NAS clients now."}</div>`;
    return `<div class="card"><div class="title"><h2>RADIUS servers</h2><span class="faint">certificate name <span class="mono">${esc(d.serverName || "—")}</span></span></div>${body}</div>`;
  }

  /* ---------- rules ---------- */
  const condText = (m) => {
    const parts = [["types", "device type"], ["sites", "site"], ["groups", "device group"], ["roles", "device role"], ["nas", "NAS"], ["ssids", "SSID"]].filter(([k]) => (m || {})[k] && m[k].length).map(([k, l]) => `${l} ${m[k].join(" / ")}`);
    return parts.length ? parts.join(" and ") : "any device";
  };
  const actText = (p) => (p.action === "reject" ? "reject" : `accept${p.vlan ? `, VLAN ${p.vlan}` : ""}${p.filterId ? `, Filter-Id ${p.filterId}` : ""}${p.sessionTimeout ? `, session ${p.sessionTimeout}s` : ""}`);
  function ruleForm(p, i, d) {
    const chips = (key, opts) => `<div class="chips">${opts.map((o) => `<label class="pill"><input type="checkbox" data-rr-chk="${key}" value="${esc(o)}" ${((p.match || {})[key] || []).includes(o) ? "checked" : ""}> ${esc(o)}</label>`).join("") || '<span class="faint">none</span>'}</div>`;
    return `<form class="pki-form rr-form" data-rr-form="${i}">
      <div class="acc-add"><input data-rr="id" placeholder="rule-id" value="${esc(p.id || "")}" style="max-width:180px"><input data-rr="name" placeholder="Name" value="${esc(p.name || "")}">
        <select data-rr="action"><option value="accept" ${p.action !== "reject" ? "selected" : ""}>Accept</option><option value="reject" ${p.action === "reject" ? "selected" : ""}>Reject</option></select>
        <label class="pill"><input type="checkbox" data-rr="enabled" ${p.enabled !== false ? "checked" : ""}> enabled</label></div>
      <div class="card pad0" style="margin:10px 0"><div class="title"><h3>Conditions</h3><span class="faint">every condition must hold; a condition without a value is ignored</span></div>
        <div class="ise-cond">
          <div class="ise-condrow"><label>Device type</label><div>${chips("types", [...new Set([...(d.types || []), "endpoint"])])}</div></div>
          <div class="ise-condrow"><label>Site</label><div>${chips("sites", d.sites || [])}</div></div>
          <div class="ise-condrow"><label>Device group</label><div>${chips("groups", d.groups || [])}</div></div>
          <div class="ise-condrow"><label>Device role</label><div>${chips("roles", d.roles || [])}</div></div>
          <div class="ise-condrow"><label>NAS (switch / access point)</label><div>${chips("nas", (d.nasClients || []).map((n) => n.device))}</div></div>
          <div class="ise-condrow"><label>SSID (Wi-Fi)</label><div class="acc-add" style="margin:0"><input data-rr="ssids" placeholder="SSIDs, comma separated" value="${esc(((p.match || {}).ssids || []).join(", "))}"></div></div>
        </div></div>
      ${p.action === "reject" ? "" : `<div class="card pad0" style="margin:10px 0"><div class="title"><h3>Authorization profile</h3><span class="faint">the RADIUS reply for a login that matches</span></div>
        <div class="ise-cond">
          <div class="ise-condrow"><label>VLAN ID</label><div class="acc-add" style="margin:0"><input data-rr="vlan" inputmode="numeric" placeholder="(leave empty for the switch port's own VLAN)" value="${esc(p.vlan || "")}" style="max-width:150px"><span class="faint acc-hint" style="align-self:center">e.g. 101 to push clients into VLAN 101</span></div></div>
          <div class="ise-condrow"><label>Filter-Id (ACL)</label><div class="acc-add" style="margin:0"><input data-rr="filterId" placeholder="ACL name on the switch, optional" value="${esc(p.filterId || "")}"></div></div>
          <div class="ise-condrow"><label>Session timeout</label><div class="acc-add" style="margin:0"><input data-rr="sessionTimeout" inputmode="numeric" placeholder="seconds, optional" value="${esc(p.sessionTimeout || "")}" style="max-width:170px"></div></div>
        </div></div>`}
      <div class="acc-add"><button class="primary sm" type="submit">Done</button><button class="ghost sm" type="button" data-rr-del="${i}">Delete rule</button></div></form>`;
  }
  function rulesView(d) {
    const rules = R.rules || [], dirty = JSON.stringify(rules) !== JSON.stringify(d.policies);
    const rows = rules.map((p, i) => R.edit === i ? `<li class="rr-item">${ruleForm(p, i, d)}</li>` : `<li class="rr-item${p.enabled === false ? " rr-off" : ""}">
        <span class="rr-n">${i + 1}</span><div style="flex:1;min-width:0"><b>${esc(p.name || p.id)}</b> <span class="mono faint">${esc(p.id)}</span>${p.enabled === false ? ' <span class="pill idle">off</span>' : ""}
        <div class="ise-block">
          <div class="ise-row"><span class="ise-h">Conditions</span><span class="ise-v">${esc(condText(p.match))}</span></div>
          <div class="ise-row"><span class="ise-h">Permissions</span><span class="ise-v">${esc(actText(p))}</span></div>
        </div></div>
        ${d.canManage ? `<button class="ghost sm" data-rr-up="${i}" ${i ? "" : "disabled"} title="Move up">↑</button><button class="ghost sm" data-rr-down="${i}" ${i < rules.length - 1 ? "" : "disabled"} title="Move down">↓</button><button class="ghost sm" data-rr-edit="${i}">Edit</button>` : ""}</li>`).join("");
    const df = d.defaults;
    return `${agentsCard(d)}
      <div class="acc-cols" style="margin-top:14px">
        <div class="card"><div class="title"><h2>Authentication</h2></div>
          <dl class="kv"><dt>Protocols</dt><dd>EAP-TLS only — the login certificate must chain to our CA</dd>
          <dt>CRL expired</dt><dd><select id="rr-stale" ${d.canManage ? "" : "disabled"}>${["reject", "accept"].map((v) => `<option ${df.staleCrl === v ? "selected" : ""}>${v}</option>`).join("")}</select></dd></dl>
          <p class="muted acc-note">The CRL is valid for 7 days. If the CA and ICC are both down longer than that, "reject" stops all logins (safe), "accept" keeps them working but ignores new revocations.</p>
          ${d.canManage ? `<button class="ghost sm" data-rr-defaults="1" ${R.busy ? "disabled" : ""}>Save</button>` : ""}</div>
        <div class="card"><div class="title"><h2>Accounting</h2></div>
          <dl class="kv"><dt>Accounting</dt><dd>on — every login is stored in the <a href="#/log">RADIUS Logs</a></dd></dl>
          <p class="muted acc-note">Time, device, NAS, SSID, MAC and VLAN are stored with every login; nothing else needs configuring.</p></div>
        <div class="card"><div class="title"><h2>When nothing matches</h2></div>
          <dl class="kv"><dt>No rule matches</dt><dd><select id="rr-unmatched" ${d.canManage ? "" : "disabled"}>${["reject", "accept"].map((v) => `<option ${df.unmatched === v ? "selected" : ""}>${v}</option>`).join("")}</select></dd></dl>
          <p class="muted acc-note">The fallback for a valid certificate that no authorization rule matches.</p>
          ${d.canManage ? `<button class="ghost sm" data-rr-defaults="1" ${R.busy ? "disabled" : ""}>Save</button>` : ""}</div>
      </div>
      <div class="card" style="margin-top:14px"><div class="title"><h2>Authorization rules</h2><span class="faint">first match wins · in <span class="mono">${esc(d.file)}</span></span></div>
        <p class="muted acc-note">Every login needs a valid, unrevoked certificate issued here. The device's RADIUS tab can pin a rule or a VLAN for that device.</p>
        <ul class="list rr-list">${rows || '<li class="faint">No rules yet.</li>'}</ul>
        ${d.canManage ? `<div class="acc-add"><button class="ghost sm" data-rr-add="1">Add rule</button><span class="sp"></span>
          ${dirty ? `<button class="ghost sm" data-rr-reset="1">Discard changes</button>` : ""}<button class="primary sm" data-rr-save="1" ${dirty && R.edit < 0 && !R.busy ? "" : "disabled"}>${R.busy === "policies" ? "Saving…" : "Save rules"}</button></div>` : ""}</div>
      <div class="card" style="margin-top:14px"><div class="title"><h2>Which rule matches?</h2></div>
          <form class="acc-add" data-rr-test="1"><input list="rr-devs" id="rr-t-dev" placeholder="Device id" value="${esc(R.test.device || "")}">
            <datalist id="rr-devs">${Object.entries(d.devices || {}).map(([id, v]) => `<option value="${esc(id)}">${esc(v.name)}</option>`).join("")}</datalist>
            <select id="rr-t-nas"><option value="">any NAS</option>${(d.nasClients || []).map((n) => `<option ${R.test.nas === n.device ? "selected" : ""}>${esc(n.device)}</option>`).join("")}</select>
            <input id="rr-t-ssid" placeholder="SSID" value="${esc(R.test.ssid || "")}" style="max-width:140px"><button class="sm" type="submit">${R.busy === "test" ? "…" : "Test"}</button></form>
          ${R.testRes ? `<div style="margin-top:10px">${decPill(R.testRes.decision)} ${esc(R.testRes.reason)}${Object.keys(R.testRes.reply || {}).length ? `<div class="mono sub">${esc(Object.entries(R.testRes.reply).map(([k, v]) => `${k} = ${v}`).join(", "))}</div>` : ""}</div>` : '<p class="muted acc-note">Uses the saved rules, for a valid certificate of that device.</p>'}</div></div>`;
  }

  /* ---------- NAS clients ---------- */
  /* ---------- login log ---------- */
  const evTable = (rows, cols) => `<table class="tbl acc-tbl"><thead><tr><th>Time</th><th>Result</th>${cols.includes("device") ? "<th>Device</th>" : ""}<th>Reason</th><th>NAS · SSID</th><th>Client MAC</th><th>VLAN</th>${cols.includes("agent") ? "<th>Server</th>" : ""}</tr></thead><tbody>
    ${rows.map((e) => `<tr><td class="faint">${esc(when(e.at))}</td><td>${decPill(e.decision)}</td>
      ${cols.includes("device") ? `<td>${e.device ? `<a href="#/item?id=${encodeURIComponent(e.device)}&t=radius">${esc(e.device)}</a>` : `<span class="faint">${esc(e.cn || "unknown")}</span>`}</td>` : ""}
      <td>${esc(e.reason || "")}</td><td class="faint">${esc([e.nas, e.ssid].filter(Boolean).join(" · "))}</td><td class="mono faint">${esc(e.mac || "")}</td><td>${esc(e.vlan || "")}</td>
      ${cols.includes("agent") ? `<td class="mono faint">${esc(e.agent || "")}</td>` : ""}</tr>`).join("") || `<tr><td colspan="8" class="faint">No logins yet.</td></tr>`}</tbody></table>`;
  function logView(d) {
    const q = R.lq.toLowerCase();
    const rows = (d.events || []).filter((e) => (R.ld === "all" || e.decision === R.ld) && (!q || [e.device, e.reason, e.nas, e.ssid, e.mac, e.cn, e.policy].join(" ").toLowerCase().includes(q)));
    return `<div class="filters"><input type="search" id="rr-lq" placeholder="Device, reason, MAC…" value="${esc(R.lq)}">
      <select id="rr-ld">${[["all", "All"], ["accept", "Accepted"], ["reject", "Rejected"]].map(([v, l]) => `<option value="${v}" ${R.ld === v ? "selected" : ""}>${l}</option>`).join("")}</select>
      <span class="sp"></span><span class="faint">last ${(d.events || []).length} logins</span></div><div class="card">${evTable(rows, ["device", "agent"])}</div>`;
  }

  function view(v) {
    if (!R.data) { load(); return `<div class="card"><div class="empty">${R.err ? esc(R.err) : "Loading…"}</div></div>`; }
    return msgs() + (v === "log" ? logView(R.data) : rulesView(R.data));
  }

  /* ---------- RADIUS tab on a device ---------- */
  function itemCards(it) {
    const d = R.dev[it.id];
    if (!d) { load(it.id); return `<div class="card" style="margin-top:14px"><div class="empty">Loading RADIUS settings…</div></div>`; }
    const s = R.devForm[it.id] || (R.devForm[it.id] = clone(d.device.settings));
    const eff = R.test.device === it.id && R.testRes ? R.testRes : null;
    if (!eff && R.busy !== "test" && R.test.device !== it.id) { R.test = { device: it.id }; setTimeout(test, 0); }
    return `<div style="margin-top:14px">${msgs()}</div><div class="card"><div class="title"><h2>RADIUS settings</h2>${eff ? `${decPill(eff.decision)}` : ""}</div>
        <form class="acc-add" data-rd-form="${esc(it.id)}">
          <label class="pill"><input type="checkbox" id="rd-en" ${s.enabled ? "checked" : ""} ${d.canManage ? "" : "disabled"}> RADIUS logins allowed</label>
          <select id="rd-pol" ${d.canManage ? "" : "disabled"}><option value="">Ordered rules (first match)</option>${d.policies.map((p) => `<option value="${esc(p.id)}" ${s.policy === p.id ? "selected" : ""}>Always: ${esc(p.name || p.id)}</option>`).join("")}</select>
          <input id="rd-vlan" inputmode="numeric" placeholder="VLAN override" value="${esc(s.vlan || "")}" style="max-width:150px" ${d.canManage ? "" : "disabled"}>
          ${d.canManage ? `<button class="primary sm" type="submit" ${R.busy ? "disabled" : ""}>${R.busy === "device" ? "Saving…" : "Save"}</button>` : ""}</form>
        <p class="muted acc-note">${eff ? `Today: ${esc(eff.reason)}${Object.keys(eff.reply || {}).length ? ` (${esc(Object.entries(eff.reply).filter(([k]) => !k.startsWith("Tunnel-Type") && !k.startsWith("Tunnel-Medium")).map(([k, v]) => `${k.replace("Tunnel-Private-Group-Id", "VLAN")} ${v}`).join(", "))})` : ""}` : "Checking which rule applies…"} <a href="#/rules">Rules</a></p></div>
      ${d.agent ? `<div class="card" style="margin-top:14px"><div class="title"><h2>Server certificate</h2>
          <button class="ghost sm" data-rad-renew="${esc(d.agent.name)}" ${R.busy ? "disabled" : ""} title="Have this RADIUS pod re-key itself and get a new certificate">${R.busy === "renew" ? "Renewing…" : "Renew now"}</button></div>
          <dl class="kv"><dt>Valid until</dt><dd>${esc((d.agent.serverCertNotAfter || "").slice(0, 10) || "—")}</dd><dt>Server</dt><dd class="mono">${esc(d.agent.name)}</dd><dt>Online</dt><dd>${d.agent.online ? "yes" : "no"}</dd></dl>
          <p class="muted acc-note">The pod renews automatically at two thirds of the lifetime — use this to renew early or after an expiry. It re-keys itself on its next bundle poll.</p></div>` : ""}
      ${d.nas ? `<div class="card" style="margin-top:14px"><div class="title"><h2>NAS client</h2><a href="#/netdev">Network devices</a></div>
        <dl class="kv"><dt>Source</dt><dd class="mono">${esc(d.nas.ip)}</dd><dt>Secret name</dt><dd class="mono">${esc(d.nas.secret)}</dd></dl>
        <h3>Last requests through this device</h3>${evTable(d.nasEvents || [], ["device"])}</div>` : ""}
      <div class="card" style="margin-top:14px"><div class="title"><h2>Last logins</h2><a href="#/log">All logins</a></div>${evTable(d.events || [], [])}</div>`;
  }
  async function renew(agent) {
    R.busy = "renew"; R.err = ""; rerender();
    try { const r = await papi("POST", "/radius/server-renew", { agent }); R.note = r.note; }
    catch (e) { R.err = e.message; }
    R.busy = ""; rerender();
  }
  async function saveDevice(id) {
    R.busy = "device"; R.err = ""; rerender();
    try { R.dev[id] = await papi("POST", "/radius/device", { device: id, ...R.devForm[id] }); R.devForm[id] = clone(R.dev[id].device.settings); R.test = {}; R.testRes = null; R.note = "Saved. The RADIUS servers apply it within a few seconds."; }
    catch (e) { R.err = e.message; }
    R.busy = ""; rerender();
  }

  /* ---------- events ---------- */
  const readForm = (f, i) => {
    const p = R.rules[i], g = (k) => f.querySelector(`[data-rr="${k}"]`);
    const m = {}; f.querySelectorAll("[data-rr-chk]").forEach((c) => { if (c.checked) (m[c.dataset.rrChk] = m[c.dataset.rrChk] || []).push(c.value); });
    const ss = list(g("ssids").value); if (ss.length) m.ssids = ss;
    const q = { id: g("id").value.trim().toLowerCase(), name: g("name").value.trim(), enabled: g("enabled").checked, match: m, action: g("action").value };
    if (q.action === "accept") ["vlan", "sessionTimeout"].forEach((k) => { const el = g(k); const v = el ? +el.value : +(p[k] || 0); if (v) q[k] = v; });
    if (q.action === "accept") { const el = g("filterId"); const v = el ? el.value.trim() : p.filterId; if (v) q.filterId = v; }
    return q;
  };
  document.addEventListener("click", (e) => {
    if (!POLICY_ROUTES.includes(current) && current !== "item") return;
    const t = e.target.closest("[data-rr-add],[data-rr-edit],[data-rr-up],[data-rr-down],[data-rr-del],[data-rr-save],[data-rr-reset],[data-rr-defaults],[data-nas-del],[data-nas-save]");
    if (!t) return;
    e.preventDefault(); const ds = t.dataset; R.note = "";
    if (ds.rrAdd) { R.rules.push({ id: `rule-${R.rules.length + 1}`, name: "", enabled: true, match: {}, action: "accept" }); R.edit = R.rules.length - 1; }
    else if (ds.rrEdit) R.edit = +ds.rrEdit;
    else if (ds.rrUp || ds.rrDown) { const i = +(ds.rrUp || ds.rrDown), j = ds.rrUp ? i - 1 : i + 1; [R.rules[i], R.rules[j]] = [R.rules[j], R.rules[i]]; }
    else if (ds.rrDel) { R.rules.splice(+ds.rrDel, 1); R.edit = -1; }
    else if (ds.rrSave) return save("policies", R.rules, "Rules");
    else if (ds.rrReset) { R.rules = clone(R.data.policies); R.edit = -1; }
    else if (ds.rrDefaults) return save("defaults", { unmatched: $("#rr-unmatched").value, staleCrl: $("#rr-stale").value }, "Defaults");
    else if (ds.nasDel) R.nas.splice(+ds.nasDel, 1);
    else if (ds.nasSave) return save("nasClients", R.nas, "NAS clients");
    rerender();
  });
  document.addEventListener("submit", (e) => {
    const rf = e.target.closest("[data-rr-form]");
    if (rf) { e.preventDefault(); R.rules[+rf.dataset.rrForm] = readForm(rf, +rf.dataset.rrForm); R.edit = -1; return rerender(); }
    if (e.target.closest("[data-rr-test]")) { e.preventDefault(); R.test = { device: $("#rr-t-dev").value.trim(), nas: $("#rr-t-nas").value, ssid: $("#rr-t-ssid").value.trim() }; return test(); }
    if (e.target.closest("[data-nas-add]")) {
      e.preventDefault(); const id = $("#nas-new").value; if (!id) return;
      const ip = ((S.invAll.nodes || []).find((n) => n.id === id) || {}).ip || "";
      R.nas.push({ device: id, ip, secret: id }); return rerender();
    }
    const df = e.target.closest("[data-rd-form]"); if (df) { e.preventDefault(); return saveDevice(df.dataset.rdForm); }
  });
  document.addEventListener("change", (e) => {
    const t = e.target, id = (location.hash.match(/[?&]id=([^&]+)/) || [])[1];
    if (t.id === "rr-ld") { R.ld = t.value; return rerender(); }
    if (t.dataset.rr === "action") { const f = t.closest("[data-rr-form]"); R.rules[+f.dataset.rrForm] = readForm(f, +f.dataset.rrForm); return rerender(); }
    if (id && ["rd-en", "rd-pol"].includes(t.id)) { const s = R.devForm[decodeURIComponent(id)]; if (s) { if (t.id === "rd-en") s.enabled = t.checked; else s.policy = t.value; rerender(); } }
  });
  document.addEventListener("input", (e) => {
    const t = e.target, id = (location.hash.match(/[?&]id=([^&]+)/) || [])[1];
    if (t.dataset.nasIp !== undefined) R.nas[+t.dataset.nasIp].ip = t.value.trim();
    if (t.dataset.nasSecret !== undefined) R.nas[+t.dataset.nasSecret].secret = t.value.trim();
    if (t.id === "rd-vlan" && id) { const s = R.devForm[decodeURIComponent(id)]; if (s) s.vlan = +t.value || 0; }
    if (t.id === "rr-lq") { R.lq = t.value; render(true); const q = $("#rr-lq"); if (q && document.activeElement !== q) { q.focus(); q.setSelectionRange(q.value.length, q.value.length); } }
  });
  document.addEventListener("click", (e) => {
    const rn = e.target.closest("[data-rad-renew]");
    if (rn) { e.preventDefault(); return renew(rn.dataset.radRenew); }
  });
  window.addEventListener("hashchange", () => {
    R.err = ""; R.note = "";
    if (/^#\/(policy|endpoints|netdev|rules|nas|log|ca|certs)/.test(location.hash)) load();
    if (/^#\/item/.test(location.hash)) { R.dev = {}; R.devForm = {}; R.test = {}; R.testRes = null; }
  });
  window.ICCRadius = { view, itemCards, load };
})();
