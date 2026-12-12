/* Policy › Endpoints (#/endpoints): BYOD phones, tablets and laptops onboarded without an MDM. An administrator adds
   an endpoint and gets a one-time link (QR code); the owner opens it on the device (/onboard/) and installs a profile,
   script or certificate file. Endpoints live in endpoints.yaml (config repository) with a free group hierarchy
   (endpoints.yaml › groups, built with the shared group tree in groups.js); certificates in pki/certs like every
   device; the item page (#/item?id=) shows an endpoint with its certificates and RADIUS settings.
   Data: /papi/endpoints. SPDX-License-Identifier: Apache-2.0 */
(() => {
  const X = (S.endpoints = { data: null, err: "", note: "", busy: "", loading: false, link: null, arm: "", form: { name: "", owner: "", platform: "ios", site: "" }, set: null, q: "",
    sel: "", g: null });
  const rerender = () => { if (POLICY_ROUTES.includes(current) || current === "item") render(); };
  const day = (iso) => (iso ? String(iso).slice(0, 10) : "—");
  const clone = (x) => JSON.parse(JSON.stringify(x));
  const msgs = () => `${X.err ? `<div class="acc-err">${esc(X.err)}</div>` : ""}${X.note ? `<div class="card pki-note">${esc(X.note)}</div>` : ""}`;

  async function load() {
    if (X.loading || !(ICC().features || {}).endpoints) return; X.loading = true;
    try {
      X.data = await papi("GET", "/endpoints"); X.err = "";
      if (!X.set) X.set = clone(X.data.settings);
      if (!X.g) X.g = { groups: clone(X.data.groups || []), assign: Object.fromEntries(X.data.endpoints.map((e) => [e.id, e.group || ""])) };
    } catch (e) { X.err = e.message; }
    X.loading = false; rerender();
  }
  async function saveGroups() {
    X.busy = "groups"; X.err = ""; X.note = ""; rerender();
    try { X.data = await papi("POST", "/endpoints/groups", { groups: X.g.groups, assign: X.g.assign }); X.g = { groups: clone(X.data.groups || []), assign: Object.fromEntries(X.data.endpoints.map((e) => [e.id, e.group || ""])) }; X.note = "Groups saved."; }
    catch (e) { X.err = e.message; }
    X.busy = ""; rerender();
  }
  const gDirty = () => X.g && X.data && (JSON.stringify(X.g.groups) !== JSON.stringify(X.data.groups || []) ||
    JSON.stringify(X.g.assign) !== JSON.stringify(Object.fromEntries(X.data.endpoints.map((e) => [e.id, e.group || ""]))));
  /* the endpoints visible in the selected group ("" = all), following the pending assignment edits */
  const inSel = (e) => {
    if (X.sel === "") return true;
    const gid = (X.g && X.g.assign[e.id]) || "";
    if (gid === X.sel) return true;
    const desc = (id) => [id, ...(X.g.groups.filter((g) => g.parent === id).flatMap((g) => desc(g.id)))];
    return desc(X.sel).includes(gid) && !!gid;
  };
  async function act(path, body, busy, after) {
    X.busy = busy; X.err = ""; X.note = ""; rerender();
    try { const r = await papi("POST", path, body); if (r.view || r.endpoints) X.data = r.view || r; after && after(r); }
    catch (e) { X.err = e.message; }
    X.busy = ""; rerender();
  }
  const create = () => act("/endpoints/create", X.form, "create", (r) => {
    X.link = { id: r.endpoint.id, name: r.endpoint.name, url: absolute(r.link), days: r.expiresDays };
    X.form = { name: "", owner: "", platform: X.form.platform, site: X.form.site };
  });
  const newLink = (id) => act("/endpoints/link", { id }, "link:" + id, (r) => {
    const e = X.data.endpoints.find((x) => x.id === id) || { name: id };
    X.link = { id, name: e.name, url: absolute(r.link), days: r.expiresDays };
  });
  const dropLink = (id) => act("/endpoints/link", { id, revoke: true }, "link:" + id, () => { if (X.link && X.link.id === id) X.link = null; X.note = "The link no longer works."; });
  const remove = (id) => act("/endpoints/delete", { id, confirm: true }, "delete", () => { X.arm = ""; X.note = `Removed ${id}; its certificates are revoked.`; if (location.hash.includes("item?")) location.hash = "#/endpoints"; });
  const saveSettings = () => act("/endpoints/settings", { value: X.set }, "settings", (r) => { X.set = clone(r.settings); X.note = "Onboarding settings saved. New links and profiles use them."; });
  const absolute = (u) => (/^https?:/.test(u) ? u : location.origin + u);

  function qr(text) {
    if (typeof qrcode !== "function") return "";
    const q = qrcode(0, "M"); q.addData(text); q.make();
    return q.createSvgTag({ cellSize: 4, margin: 2, scalable: true });
  }
  function linkCard() {
    const l = X.link; if (!l) return "";
    return `<div class="card" style="margin-bottom:14px"><div class="title"><h2>Onboarding link for ${esc(l.name)}</h2><button class="ghost sm" data-ep-close="1">Close</button></div>
      <div class="ep-link"><div class="qr">${qr(l.url)}</div><div>
        <input readonly id="ep-url" value="${esc(l.url)}"><div class="acc-add"><button class="primary sm" data-ep-copy="1">Copy link</button></div>
        <p class="muted acc-note">Send the link to the owner, or let them scan the code with the device itself. It works once, for ${esc(l.days)} days. ICC keeps no copy: if it gets lost, make a new one. Anyone with the link can enroll a device as <span class="mono">${esc(l.id)}</span> until it is used.</p></div></div></div>`;
  }
  const LS = { active: ["ok", "link open"], used: ["idle", "link used"], expired: ["warn", "link expired"], none: ["idle", "no link"] };
  const linkCell = (e) => { const [k, l] = LS[e.link.state] || ["idle", e.link.state]; return `<span class="pill ${k}" title="${e.link.state === "active" ? "until " + esc(day(e.link.expires)) : ""}">${l}</span>${e.link.state === "active" ? ` <span class="faint">until ${esc(day(e.link.expires))}</span>` : ""}`; };
  function actions(e, d) {
    if (!d.canManage) return "";
    if (X.arm === e.id) return `<button class="sm acc-confirm" data-ep-del="${esc(e.id)}" ${X.busy ? "disabled" : ""}>${X.busy === "delete" ? "Removing…" : `Remove, revoke ${e.activeCerts} cert(s)`}</button> <button class="ghost sm" data-ep-arm="">Keep</button>`;
    return `<button class="ghost sm" data-ep-link="${esc(e.id)}" ${X.busy ? "disabled" : ""}>${X.busy === "link:" + e.id ? "…" : "New link"}</button>${e.link.state === "active" ? ` <button class="ghost sm" data-ep-unlink="${esc(e.id)}" ${X.busy ? "disabled" : ""}>Cancel link</button>` : ""} <button class="ghost sm" data-ep-arm="${esc(e.id)}" ${X.busy ? "disabled" : ""}>Remove</button>`;
  }
  function table(d) {
    const q = X.q.toLowerCase();
    const rows = d.endpoints.filter((e) => inSel(e) && (!q || [e.id, e.name, e.owner, e.platform].join(" ").toLowerCase().includes(q)));
    const soon = (e) => e.notAfter && Date.parse(e.notAfter) - Date.now() < 30 * 864e5;
    const gsel = (e) => {
      if (!d.canManage) return esc(((X.g.groups.find((g) => g.id === (X.g.assign[e.id] || "")) || {}).name) || "—");
      return `<select data-ep-grp="${esc(e.id)}" title="Group"><option value="">(no group)</option>${
        X.g.groups.map((g) => `<option value="${esc(g.id)}" ${(X.g.assign[e.id] || "") === g.id ? "selected" : ""}>${esc(g.name)}</option>`).join("")}</select>`;
    };
    return `<div class="filters"><input type="search" id="ep-q" placeholder="Name, owner, system…" value="${esc(X.q)}"><span class="sp"></span><span class="faint">${rows.length} of ${d.endpoints.length} · <span class="mono">${esc(d.file)}</span></span></div>
      <div class="card pad0 scroll"><table class="tbl acc-tbl"><thead><tr><th>Endpoint</th><th>Owner</th><th>Group</th><th>System</th><th>Status</th><th>Certificate</th><th>Onboarding</th><th></th></tr></thead><tbody>
      ${rows.map((e) => `<tr><td class="acc-who"><a href="#/item?id=${encodeURIComponent(e.id)}"><b>${esc(e.name)}</b></a><div class="sub mono">${esc(e.id)}</div></td>
        <td>${esc(e.owner || "—")}</td><td>${gsel(e)}</td><td>${esc(d.platforms[e.platform] || e.platform)}</td>
        <td><span class="pill ${e.status === "enrolled" ? "ok" : "idle"}">${e.status === "enrolled" ? "enrolled" : "waiting"}</span>${e.enrolledAt ? `<div class="sub">${esc(day(e.enrolledAt))} · ${esc(e.enrolledVia || "")}</div>` : ""}</td>
        <td>${e.activeCerts ? `until ${esc(day(e.notAfter))}${soon(e) ? ' <span class="pill warn">soon</span>' : ""}` : '<span class="faint">none</span>'}</td>
        <td>${linkCell(e)}</td><td class="num">${actions(e, d)}</td></tr>`).join("") || `<tr><td colspan="8" class="faint">${d.endpoints.length ? (X.sel ? "No endpoints in this group." : "No matches.") : "No endpoints yet. Add one above and send its owner the link."}</td></tr>`}
      </tbody></table></div>`;
  }
  function addCard(d) {
    if (!d.canManage) return "";
    const f = X.form;
    if (!d.configured) return `<div class="acc-err">The CA has no provisioner key configured, endpoints cannot get certificates.</div>`;
    return `<div class="card" style="margin-bottom:14px"><div class="title"><h2>Add an endpoint</h2></div>
      <form class="acc-add" data-ep-form="1" style="margin-top:0">
        <input id="ep-name" placeholder="Name, e.g. Anna's iPhone" value="${esc(f.name)}" required>
        <input id="ep-owner" placeholder="Owner (optional)" value="${esc(f.owner)}">
        <select id="ep-plat">${Object.entries(d.platforms).map(([k, v]) => `<option value="${k}" ${f.platform === k ? "selected" : ""}>${esc(v)}</option>`).join("")}</select>
        ${d.sites.length ? `<select id="ep-site"><option value="">Any site</option>${d.sites.map((s) => `<option ${f.site === s ? "selected" : ""}>${esc(s)}</option>`).join("")}</select>` : ""}
        <button class="primary sm" type="submit" ${X.busy ? "disabled" : ""}>${X.busy === "create" ? "Adding…" : "Add and make a link"}</button></form>
      <p class="muted acc-note">The owner opens the link on the device and gets what that system installs on its own: a profile on iPhone, iPad and Mac${d.scep ? " (the device makes its key itself, through SCEP)" : ""}, a PowerShell script on Windows, a certificate file on Android and Linux. The device gets a machine certificate and logs in to ${d.settings.ssid ? `<b>${esc(d.settings.ssid)}</b>` : "the network"} with EAP-TLS; the RADIUS rules see it as type <span class="mono">endpoint</span>.</p></div>`;
  }
  function settingsCard(d) {
    const s = X.set || d.settings, dis = d.canManage ? "" : "disabled";
    return `<div class="card" style="margin-top:14px"><div class="title"><h2>Onboarding settings</h2><span class="faint">radius.yaml › onboarding</span></div>
      <form class="acc-add" data-ep-set="1" style="margin-top:0">
        <input id="eps-ssid" placeholder="Wi-Fi network (SSID)" value="${esc(s.ssid)}" ${dis}>
        <label class="pill"><input type="checkbox" id="eps-hidden" ${s.hidden ? "checked" : ""} ${dis}> hidden network</label>
        <label class="pill"><input type="checkbox" id="eps-wired" ${s.wired ? "checked" : ""} ${dis}> wired 802.1X too (Mac, Windows)</label>
        <input id="eps-link" inputmode="numeric" placeholder="Link valid (days)" value="${esc(s.linkDays)}" style="max-width:150px" title="days a link works" ${dis}>
        <input id="eps-cert" inputmode="numeric" placeholder="Certificate (days)" value="${esc(s.certDays)}" style="max-width:150px" title="validity of endpoint certificates" ${dis}>
        <input id="eps-help" placeholder="Note on the onboarding page, e.g. who to call" value="${esc(s.help)}" style="flex-basis:100%" ${dis}>
        ${d.canManage ? `<button class="primary sm" type="submit" ${X.busy ? "disabled" : ""}>${X.busy === "settings" ? "Saving…" : "Save"}</button>` : ""}</form>
      <p class="muted acc-note">Apple devices: ${d.scep ? "SCEP, the key never leaves the device." : "the profile carries a key made by ICC (PKCS#12). Set up SCEP for keys made on the device (docs/radius-pki.md, Onboarding)."} RADIUS server name pinned on the devices: <span class="mono">${esc(d.serverName || "not set (ICC_RADIUS_SERVER_NAME)")}</span>.</p></div>`;
  }

  window.endpointsPage = () => {
    if (!(ICC().features || {}).endpoints) return hero("Endpoints", "Phones, tablets and laptops (BYOD) with a machine certificate for the network.", []) +
      `<div class="card"><div class="empty">Endpoints need the certificate authority (<span class="mono">pki.enabled</span>, docs/radius-pki.md).</div></div>`;
    if (!X.data) { load(); return hero("Endpoints", "", []) + `<div class="card"><div class="empty">${X.err ? esc(X.err) : "Loading…"}</div></div>`; }
    const d = X.data, n = (f) => d.endpoints.filter(f).length;
    const treeCard = ICCG.tree({ what: "endpoints", sel: X.sel, canManage: d.canManage, busy: X.busy, groups: X.g ? X.g.groups : [],
      members: X.g ? X.g.assign : Object.fromEntries(d.endpoints.map((e) => [e.id, e.group || ""])), file: "endpoints.yaml › groups" });
    return hero("Endpoints", "Phones, tablets and laptops (BYOD) that onboard themselves with a one-time link: no MDM, a machine certificate each.",
      [[d.endpoints.length, "endpoints"], [n((e) => e.status === "enrolled"), "enrolled"], [n((e) => e.status !== "enrolled"), "waiting"], [n((e) => e.link.state === "active"), "open links"]]) +
      msgs() + `<div class="ep-grid">${treeCard}<div>${linkCard() + addCard(d) + table(d) + settingsCard(d)}</div></div>` +
      (gDirty() ? `<div class="grp-savebar"><span>Unsaved group changes</span><button class="ghost sm" data-g-discard="1" ${X.busy ? "disabled" : ""}>Discard</button>
        <button class="primary sm" data-g-save="1" ${X.busy ? "disabled" : ""}>${X.busy === "groups" ? "Saving…" : "Save changes"}</button></div>` : "");
  };

  /* the item page for an endpoint (item.js asks here when an id is not in the inventory) */
  function get(id) {
    if (!X.data) { load(); return undefined; }
    const e = X.data.endpoints.find((x) => x.id === id);
    return e ? { ...e, type: "endpoint", endpoint: true } : null;
  }
  function details(it) {
    const d = X.data;
    return msgs() + (X.link && X.link.id === it.id ? linkCard() : "") + `<div class="card"><div class="title"><h2>Endpoint</h2><a href="#/endpoints">All endpoints</a></div>
      <dl class="kv"><dt>Id</dt><dd class="mono">${esc(it.id)}</dd><dt>Owner</dt><dd>${esc(it.owner || "—")}</dd><dt>System</dt><dd>${esc(d.platforms[it.platform] || it.platform)}</dd>
      <dt>Site</dt><dd>${esc(it.site || "any")}</dd><dt>Status</dt><dd>${it.status === "enrolled" ? `enrolled ${esc(day(it.enrolledAt))} (${esc(it.enrolledVia || "")})` : "waiting for the owner to use the link"}</dd>
      <dt>Certificate</dt><dd>${it.activeCerts ? `${it.activeCerts} active, until ${esc(day(it.notAfter))}` : "none active"}</dd><dt>Onboarding</dt><dd>${linkCell(it)}</dd>
      <dt>Added</dt><dd>${esc(day(it.createdAt))} by ${esc(it.createdBy || "")}</dd></dl>
      <div class="acc-add">${actions(it, d)}</div>
      <p class="muted acc-note">A new link re-enrolls the device (new phone, expiring certificate): the older certificate is revoked once the new one is issued.</p></div>`;
  }

  /* group tree events (shared component, groups.js): the pending state lives in X.g until Save commits it */
  const gFind = (id) => X.g.groups.find((g) => g.id === id);
  const gDesc = (id) => [id, ...X.g.groups.filter((g) => g.parent === id).flatMap((g) => gDesc(g.id))];
  document.addEventListener("click", (e) => {
    if (current !== "endpoints" && current !== "item") return;
    const t = e.target.closest("[data-ep-link],[data-ep-unlink],[data-ep-arm],[data-ep-del],[data-ep-close],[data-ep-copy],[data-g-add],[data-g-addroot],[data-g-del],[data-g-save]"); if (!t) return;
    e.preventDefault();
    if (t.dataset.gAdd !== undefined) { X.g.groups.push({ id: ICCG.genId(X.g.groups), name: "", parent: t.dataset.gAdd || "" }); return rerender(); }
    if (t.dataset.gAddroot !== undefined) { X.g.groups.push({ id: ICCG.genId(X.g.groups), name: "", parent: "" }); return rerender(); }
    if (t.dataset.gDel !== undefined) {
      const id = t.dataset.gDel, parent = (gFind(id) || {}).parent || "";
      X.g.groups = X.g.groups.filter((g) => g.id !== id).map((g) => (g.parent === id ? { ...g, parent } : g));
      X.g.assign = Object.fromEntries(Object.entries(X.g.assign).map(([k, v]) => [k, v === id ? "" : v]));
      if (X.sel === id) X.sel = parent;
      return rerender();
    }
    if (t.dataset.gSave !== undefined) return saveGroups();
    if (t.dataset.gDiscard !== undefined) { X.g = { groups: clone(X.data.groups || []), assign: Object.fromEntries(X.data.endpoints.map((e) => [e.id, e.group || ""])) }; return rerender(); }
    if (t.dataset.epLink) return newLink(t.dataset.epLink);
    if (t.dataset.epUnlink) return dropLink(t.dataset.epUnlink);
    if (t.dataset.epDel) return remove(t.dataset.epDel);
    if (t.dataset.epArm !== undefined) { X.arm = t.dataset.epArm; return rerender(); }
    if (t.dataset.epClose) { X.link = null; return rerender(); }
    if (t.dataset.epCopy) { const i = $("#ep-url"); i.select(); (navigator.clipboard ? navigator.clipboard.writeText(i.value) : Promise.reject()).then(() => { t.textContent = "Copied"; }, () => document.execCommand("copy")); }
  });
  document.addEventListener("click", (e) => {
    if (current !== "endpoints") return;
    const sel = e.target.closest("[data-g-sel]");
    if (sel && !e.target.closest("input,select,button")) { X.sel = sel.dataset.gSel; return rerender(); }
  });
  document.addEventListener("input", (e) => {
    const f = { "ep-name": "name", "ep-owner": "owner" }[e.target.id]; if (f) X.form[f] = e.target.value;
    if (e.target.dataset.gName !== undefined && X.g) { const g = gFind(e.target.dataset.gName); if (g) g.name = e.target.value; return; }
    const s = { "eps-ssid": "ssid", "eps-link": "linkDays", "eps-cert": "certDays", "eps-help": "help" }[e.target.id]; if (s && X.set) X.set[s] = e.target.value;
    if (e.target.id === "ep-q") { X.q = e.target.value; render(true); const q = $("#ep-q"); if (q && document.activeElement !== q) { q.focus(); q.setSelectionRange(q.value.length, q.value.length); } }
  });
  document.addEventListener("change", (e) => {
    if (e.target.id === "ep-plat") X.form.platform = e.target.value;
    if (e.target.id === "ep-site") X.form.site = e.target.value;
    if (e.target.dataset.epGrp !== undefined && X.g) { X.g.assign[e.target.dataset.epGrp] = e.target.value; return; }
    if (e.target.dataset.gParent !== undefined && X.g) {
      const id = e.target.dataset.gParent, p = e.target.value;
      if (p && gDesc(id).includes(p)) return; // never move a group under its own subtree
      const g = gFind(id); if (g) g.parent = p;
      return;
    }
    if (e.target.id === "eps-hidden" && X.set) X.set.hidden = e.target.checked;
    if (e.target.id === "eps-wired" && X.set) X.set.wired = e.target.checked;
  });
  document.addEventListener("submit", (e) => {
    if (e.target.closest("[data-ep-form]")) { e.preventDefault(); return create(); }
    if (e.target.closest("[data-ep-set]")) { e.preventDefault(); return saveSettings(); }
  });
  window.addEventListener("hashchange", () => { X.err = ""; X.note = ""; X.arm = ""; X.g = null; X.sel = ""; if (/^#\/(endpoints|item)/.test(location.hash)) load(); });
  window.ICCEndpoints = { load, get, details };
})();
