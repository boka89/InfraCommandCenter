/* Policy › Endpoints (#/endpoints): BYOD phones, tablets and laptops onboarded without an MDM. An administrator adds
   an endpoint and gets a one-time link (QR code); the owner opens it on the device (/onboard/) and installs a profile,
   script or certificate file. Endpoints live in endpoints.yaml (config repository) with a free group hierarchy
   (endpoints.yaml › groups, built with the shared group tree in groups.js); certificates in pki/certs like every
   device; the item page (#/item?id=) shows an endpoint with its certificates and RADIUS settings.
   Data: /papi/endpoints. SPDX-License-Identifier: Apache-2.0 */
(() => {
  const X = (S.endpoints = { data: null, err: "", note: "", busy: "", loading: false, link: null, arm: "", form: { name: "", owner: "", platform: "ios", site: "" }, set: null, q: "",
    sel: "", g: null, mode: "link", mab: { mac: "", name: "", owner: "", platform: "iot", group: "" }, ed: "", eds: {} });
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
  const freshG = () => ({ groups: clone(X.data.groups || []), assign: Object.fromEntries(X.data.endpoints.map((e) => [e.id, e.group || ""])) });
  const groupsDirty = () => !!(X.g && X.data && JSON.stringify(X.g.groups) !== JSON.stringify(X.data.groups || []));
  const assignDirty = () => (X.g && X.data ? X.data.endpoints.filter((e) => (X.g.assign[e.id] || "") !== (e.group || "")).map((e) => e.id) : []);
  const gDirty = () => groupsDirty() || assignDirty().length > 0;
  /* pending endpoint edits (the Edit rows): {id: {name, owner, mac, platform}}; the group is X.g.assign */
  const EDF = ["name", "owner", "mac", "platform"];
  const edOf = (e) => ({ name: e.name, owner: e.owner || "", mac: e.mac || "", platform: e.platform });
  const editsDirty = () => (X.data ? Object.entries(X.eds).filter(([id, f]) => { const e = X.data.endpoints.find((x) => x.id === id); return e && EDF.some((k) => (f[k] || "") !== (edOf(e)[k] || "")); }) : []);
  const setDirty = () => !!(X.set && X.data && JSON.stringify(X.set) !== JSON.stringify(X.data.settings));
  const dirty = () => gDirty() || editsDirty().length > 0 || setDirty();
  function discard() { if (!X.data) return; X.g = freshG(); X.eds = {}; X.ed = ""; X.set = clone(X.data.settings); X.err = ""; }
  /* the page's one Save: groups, assignments, endpoint edits and onboarding settings in one commit */
  async function saveAll() {
    const body = {};
    if (groupsDirty()) body.groups = X.g.groups;
    const moved = assignDirty(); if (moved.length || groupsDirty()) body.assign = Object.fromEntries(moved.map((id) => [id, X.g.assign[id] || ""]));
    const eds = editsDirty(); if (eds.length) body.edits = Object.fromEntries(eds.map(([id, f]) => [id, Object.fromEntries(EDF.map((k) => [k, f[k] || ""]))]));
    if (setDirty()) body.settings = X.set;
    X.busy = "save"; X.err = ""; X.note = ""; rerender();
    try {
      X.data = await papi("POST", "/endpoints/save", body);
      X.g = freshG(); X.eds = {}; X.ed = ""; X.set = clone(X.data.settings);
      X.note = "Saved. The changes are one commit in the config repository.";
    } catch (e) { X.err = e.message; }
    X.busy = ""; rerender();
    return X.err;
  }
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
    try {
      const r = await papi("POST", path, body), keep = gDirty();
      if (r.view || r.endpoints) { X.data = r.view || r; if (!keep) X.g = freshG(); } // pending group edits survive other actions
      after && after(r);
    }
    catch (e) { X.err = e.message; }
    X.busy = ""; rerender();
  }
  const createMab = () => act("/endpoints/create", { mode: "mab", ...X.mab, group: X.mab.group || (X.sel || "") }, "create", (r) => {
    X.note = `Added ${r.endpoint.name} (${r.endpoint.mac}). It logs in with MAB as soon as a policy set allows MAB and a rule matches it.`;
    X.mab = { mac: "", name: "", owner: "", platform: X.mab.platform, group: X.mab.group };
  });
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
    return `<button class="ghost sm" data-ep-edit="${esc(e.id)}" ${X.busy ? "disabled" : ""}>${X.ed === e.id ? "Close" : "Edit"}</button> <button class="ghost sm" data-ep-link="${esc(e.id)}" ${X.busy ? "disabled" : ""} title="A one-time onboarding link for a certificate (EAP-TLS)">${X.busy === "link:" + e.id ? "…" : "New link"}</button>${e.link.state === "active" ? ` <button class="ghost sm" data-ep-unlink="${esc(e.id)}" ${X.busy ? "disabled" : ""}>Cancel link</button>` : ""} <button class="ghost sm" data-ep-arm="${esc(e.id)}" ${X.busy ? "disabled" : ""}>Remove</button>`;
  }
  function table(d) {
    const q = X.q.toLowerCase();
    const rows = d.endpoints.filter((e) => inSel(e) && (!q || [e.id, e.name, e.owner, e.platform, e.mac].join(" ").toLowerCase().includes(q)));
    const soon = (e) => e.notAfter && Date.parse(e.notAfter) - Date.now() < 30 * 864e5;
    const gsel = (e) => {
      if (!d.canManage) return esc(((X.g.groups.find((g) => g.id === (X.g.assign[e.id] || "")) || {}).name) || "—");
      return `<select data-ep-grp="${esc(e.id)}" title="Group"><option value="">(no group)</option>${
        X.g.groups.map((g) => `<option value="${esc(g.id)}" ${(X.g.assign[e.id] || "") === g.id ? "selected" : ""}>${esc(g.name)}</option>`).join("")}</select>`;
    };
    return `<div class="filters"><input type="search" id="ep-q" placeholder="Name, owner, system…" value="${esc(X.q)}"><span class="sp"></span><span class="faint">${rows.length} of ${d.endpoints.length} · <span class="mono">${esc(d.file)}</span></span></div>
      <div class="card pad0 scroll"><table class="tbl acc-tbl"><thead><tr><th>Endpoint</th><th>MAC address</th><th>Owner</th><th>Identity group</th><th>System</th><th>Status</th><th>Certificate</th><th>Onboarding</th><th></th></tr></thead><tbody>
      ${rows.map((e) => `<tr><td class="acc-who"><a href="#/item?id=${encodeURIComponent(e.id)}"><b>${esc(e.name)}</b></a><div class="sub mono">${esc(e.id)}</div></td>
        <td class="mono">${esc(e.mac || "—")}</td><td>${esc(e.owner || "—")}</td><td>${gsel(e)}</td><td>${esc(d.platforms[e.platform] || e.platform)}</td>
        <td>${statusCell(e)}</td>
        <td>${e.activeCerts ? `until ${esc(day(e.notAfter))}${soon(e) ? ' <span class="pill warn">soon</span>' : ""}` : '<span class="faint">none</span>'}</td>
        <td>${e.status === "mab" && e.link.state === "none" ? '<span class="faint">MAC only</span>' : linkCell(e)}</td><td class="num">${actions(e, d)}</td></tr>
        ${X.ed === e.id ? `<tr class="ise-edit"><td colspan="9">${editForm(e, d)}</td></tr>` : ""}`).join("") || `<tr><td colspan="9" class="faint">${d.endpoints.length ? (X.sel ? "No endpoints in this group." : "No matches.") : "No endpoints yet. Add one above and send its owner the link."}</td></tr>`}
      </tbody></table></div>`;
  }
  const statusCell = (e) => e.status === "enrolled"
    ? `<span class="pill ok">enrolled</span>${e.enrolledAt ? `<div class="sub">${esc(day(e.enrolledAt))} · ${esc(e.enrolledVia || "")}</div>` : ""}`
    : e.status === "mab" ? '<span class="pill ok" title="Logs in with its MAC address (MAB / iPSK)">MAB</span>' : '<span class="pill idle">waiting</span>';
  const groupOpts = (val, none) => `<option value="">${none}</option>${ICCG.rows((X.g || {}).groups || []).map((r) => `<option value="${esc(r.g.id)}" ${val === r.g.id ? "selected" : ""}>${"\u00a0\u00a0".repeat(r.depth)}${esc(r.g.name)}</option>`).join("")}`;
  function editForm(e, d) {
    const f = X.eds[e.id] || (X.eds[e.id] = edOf(e));
    if (!X.g) X.g = freshG();
    return `<form class="acc-add" data-ep-editform="${esc(e.id)}" style="margin:4px 0">
      <input id="epe-name" value="${esc(f.name)}" placeholder="Name" required><input id="epe-owner" value="${esc(f.owner)}" placeholder="Owner">
      <input id="epe-mac" class="mono" value="${esc(f.mac)}" placeholder="MAC address (for MAB / iPSK)" style="max-width:220px">
      <select data-ep-grp="${esc(e.id)}" title="Identity group">${groupOpts(X.g.assign[e.id] || "", "(no identity group)")}</select>
      <select id="epe-plat">${Object.entries(d.platforms).map(([k, v]) => `<option value="${k}" ${f.platform === k ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></form>
      <div class="faint acc-hint">Saved with the page's Save button, together with every other change.</div>`;
  }
  function addCard(d) {
    if (!d.canManage) return "";
    const f = X.form, m = X.mab;
    const seg = `<div class="seg ep-mode"><button data-ep-mode="link" class="${X.mode === "link" ? "on" : ""}">Onboarding link (certificate, EAP-TLS)</button><button data-ep-mode="mab" class="${X.mode === "mab" ? "on" : ""}">MAC address only (MAB, iPSK)</button></div>`;
    if (X.mode === "mab") return `<div class="card" style="margin-bottom:14px"><div class="title"><h2>Add an endpoint</h2></div>${seg}
      <form class="acc-add" data-ep-mabform="1" style="margin-top:0">
        <input id="epm-mac" class="mono" placeholder="MAC address, e.g. 3c:22:fb:12:34:56" value="${esc(m.mac)}" required style="max-width:250px">
        <input id="epm-name" placeholder="Name (optional), e.g. Printer 2nd floor" value="${esc(m.name)}">
        <input id="epm-owner" placeholder="Owner (optional)" value="${esc(m.owner)}">
        <select id="epm-plat">${Object.entries(d.platforms).map(([k, v]) => `<option value="${k}" ${m.platform === k ? "selected" : ""}>${esc(v)}</option>`).join("")}</select>
        <select id="epm-group" title="Identity group">${groupOpts(m.group || X.sel, "(no identity group)")}</select>
        <button class="primary sm" type="submit" ${X.busy ? "disabled" : ""}>${X.busy === "create" ? "Adding…" : "Add endpoint"}</button></form>
      <p class="muted acc-note">No onboarding: the switch or Wi-Fi controller sends the MAC address (MAB) and the RADIUS policy decides by the endpoint's identity group. For iPSK Wi-Fi, give the matching rule an authorization profile with a PSK (Policy › RADIUS policy › Authorization Profiles).</p></div>`;
    if (!d.configured) return `<div class="card" style="margin-bottom:14px">${seg}<div class="acc-err">The CA has no provisioner key configured, endpoints cannot get certificates. MAC-only endpoints work.</div></div>`;
    return `<div class="card" style="margin-bottom:14px"><div class="title"><h2>Add an endpoint</h2></div>${seg}
      <form class="acc-add" data-ep-form="1" style="margin-top:0">
        <input id="ep-name" placeholder="Name, e.g. Anna's iPhone" value="${esc(f.name)}" required>
        <input id="ep-owner" placeholder="Owner (optional)" value="${esc(f.owner)}">
        <select id="ep-plat">${Object.entries(d.platforms).map(([k, v]) => `<option value="${k}" ${f.platform === k ? "selected" : ""}>${esc(v)}</option>`).join("")}</select>
        ${d.sites.length ? `<select id="ep-site"><option value="">Any site</option>${d.sites.map((s) => `<option ${f.site === s ? "selected" : ""}>${esc(s)}</option>`).join("")}</select>` : ""}
        <button class="primary sm" type="submit" ${X.busy ? "disabled" : ""}>${X.busy === "create" ? "Adding…" : "Add and make a link"}</button></form>
      <p class="muted acc-note">The owner opens the link on the device and gets what that system installs on its own: a profile on iPhone, iPad and Mac${d.scep ? " (the device makes its key itself, through SCEP)" : ""}, a PowerShell script on Windows, a certificate file on Android and Linux. The device gets a machine certificate and logs in to ${d.settings.ssid ? `<b>${esc(d.settings.ssid)}</b>` : "the network"} with EAP-TLS; the RADIUS rules see it as type <span class="mono">endpoint</span>.</p></div>`;
  }
  function settingsCard(d) {
    const s = X.set || (X.set = clone(d.settings)), dis = d.canManage ? "" : "disabled";
    return `<div class="card" style="margin-top:14px"><div class="title"><h2>Onboarding settings</h2><span class="faint">radius.yaml › onboarding</span></div>
      <form class="acc-add" data-ep-set="1" style="margin-top:0">
        <input id="eps-ssid" placeholder="Wi-Fi network (SSID)" value="${esc(s.ssid)}" ${dis}>
        <label class="pill"><input type="checkbox" id="eps-hidden" ${s.hidden ? "checked" : ""} ${dis}> hidden network</label>
        <label class="pill"><input type="checkbox" id="eps-wired" ${s.wired ? "checked" : ""} ${dis}> wired 802.1X too (Mac, Windows)</label>
        <input id="eps-link" inputmode="numeric" placeholder="Link valid (days)" value="${esc(s.linkDays)}" style="max-width:150px" title="days a link works" ${dis}>
        <input id="eps-cert" inputmode="numeric" placeholder="Certificate (days)" value="${esc(s.certDays)}" style="max-width:150px" title="validity of endpoint certificates" ${dis}>
        <input id="eps-help" placeholder="Note on the onboarding page, e.g. who to call" value="${esc(s.help)}" style="flex-basis:100%" ${dis}></form>
      <p class="muted acc-note">Apple devices: ${d.scep ? "SCEP, the key never leaves the device." : "the profile carries a key made by ICC (PKCS#12). Set up SCEP for keys made on the device (docs/radius-pki.md, Onboarding)."} RADIUS server name pinned on the devices: <span class="mono">${esc(d.serverName || "not set (ICC_RADIUS_SERVER_NAME)")}</span>.</p></div>`;
  }

  window.endpointsPage = () => {
    if (!(ICC().features || {}).endpoints) return hero("Endpoints", "Phones, tablets and laptops (BYOD) with a machine certificate for the network.", []) +
      `<div class="card"><div class="empty">Endpoints need the certificate authority (<span class="mono">pki.enabled</span>, docs/radius-pki.md).</div></div>`;
    if (!X.data) { load(); return hero("Endpoints", "", []) + `<div class="card"><div class="empty">${X.err ? esc(X.err) : "Loading…"}</div></div>`; }
    if (!X.g) X.g = freshG();
    const d = X.data, n = (f) => d.endpoints.filter(f).length;
    const treeCard = ICCG.tree({ title: "Identity Groups", what: "endpoints", sel: X.sel, canManage: d.canManage, busy: X.busy, groups: X.g ? X.g.groups : [],
      members: X.g ? X.g.assign : Object.fromEntries(d.endpoints.map((e) => [e.id, e.group || ""])), file: "endpoints.yaml › groups",
      hint: "RADIUS rules match on these groups (IdentityGroup · Name); a rule on a parent group also matches its subgroups." });
    return hero("Endpoints", "Phones, tablets and laptops (BYOD) that onboard themselves with a one-time link for a machine certificate, and devices known by their MAC address (MAB, iPSK), in identity groups the RADIUS policy matches on.",
      [[d.endpoints.length, "endpoints"], [n((e) => e.status === "enrolled"), "enrolled"], [n((e) => !!e.mac), "with MAC"], [n((e) => e.status === "pending"), "waiting"], [n((e) => e.link.state === "active"), "open links"]]) +
      msgs() + `<div class="ep-grid">${treeCard}<div>${linkCard() + addCard(d) + table(d) + settingsCard(d)}</div></div>`;
  };

  /* the item page for an endpoint (item.js asks here when an id is not in the inventory) */
  function get(id) {
    if (!X.data) { load(); return undefined; }
    const e = X.data.endpoints.find((x) => x.id === id);
    return e ? { ...e, type: "endpoint", endpoint: true } : null;
  }
  function details(it) {
    const d = X.data;
    if (!X.g) X.g = freshG();
    const gname = ((X.g.groups.find((g) => g.id === it.group) || {}).name) || "—";
    return msgs() + (X.link && X.link.id === it.id ? linkCard() : "") + `<div class="card"><div class="title"><h2>Endpoint</h2><a href="#/endpoints">All endpoints</a></div>
      <dl class="kv"><dt>Id</dt><dd class="mono">${esc(it.id)}</dd><dt>Owner</dt><dd>${esc(it.owner || "—")}</dd><dt>System</dt><dd>${esc(d.platforms[it.platform] || it.platform)}</dd>
      <dt>MAC address</dt><dd class="mono">${esc(it.mac || "—")}</dd><dt>Identity group</dt><dd>${esc(gname)}</dd>
      <dt>Site</dt><dd>${esc(it.site || "any")}</dd><dt>Status</dt><dd>${it.status === "enrolled" ? `enrolled ${esc(day(it.enrolledAt))} (${esc(it.enrolledVia || "")})` : it.status === "mab" ? "MAC address only (MAB / iPSK)" : "waiting for the owner to use the link"}</dd>
      <dt>Certificate</dt><dd>${it.activeCerts ? `${it.activeCerts} active, until ${esc(day(it.notAfter))}` : "none active"}</dd><dt>Onboarding</dt><dd>${linkCell(it)}</dd>
      <dt>Added</dt><dd>${esc(day(it.createdAt))} by ${esc(it.createdBy || "")}</dd></dl>
      <div class="acc-add">${actions(it, d)}</div>${X.ed === it.id ? editForm(it, d) : ""}
      <p class="muted acc-note">A new link re-enrolls the device (new phone, expiring certificate): the older certificate is revoked once the new one is issued.</p></div>`;
  }

  /* group tree events (shared component, groups.js): the pending state lives in X.g until Save commits it */
  const gFind = (id) => X.g.groups.find((g) => g.id === id);
  const gDesc = (id) => [id, ...X.g.groups.filter((g) => g.parent === id).flatMap((g) => gDesc(g.id))];
  document.addEventListener("click", (e) => {
    if (current !== "endpoints" && current !== "item") return;
    const t = e.target.closest("[data-ep-link],[data-ep-unlink],[data-ep-arm],[data-ep-del],[data-ep-close],[data-ep-copy],[data-ep-mode],[data-ep-edit],[data-g-add],[data-g-addroot],[data-g-del]"); if (!t) return;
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
    if (t.dataset.epMode) { X.mode = t.dataset.epMode; return rerender(); }
    if (t.dataset.epEdit) { X.ed = X.ed === t.dataset.epEdit ? "" : t.dataset.epEdit; return rerender(); } // closing keeps the pending edit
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
    const fm = { "epm-mac": "mac", "epm-name": "name", "epm-owner": "owner" }[e.target.id]; if (fm) X.mab[fm] = e.target.value;
    const fe = { "epe-name": "name", "epe-owner": "owner", "epe-mac": "mac" }[e.target.id], ef = e.target.closest("[data-ep-editform]");
    if (fe && ef && X.eds[ef.dataset.epEditform]) X.eds[ef.dataset.epEditform][fe] = e.target.value;
    if (e.target.dataset.gName !== undefined && X.g) { const g = gFind(e.target.dataset.gName); if (g) g.name = e.target.value; return; }
    const s = { "eps-ssid": "ssid", "eps-link": "linkDays", "eps-cert": "certDays", "eps-help": "help" }[e.target.id]; if (s && X.set) X.set[s] = e.target.value;
    if (e.target.id === "ep-q") { X.q = e.target.value; render(true); const q = $("#ep-q"); if (q && document.activeElement !== q) { q.focus(); q.setSelectionRange(q.value.length, q.value.length); } }
  });
  document.addEventListener("change", (e) => {
    if (e.target.id === "ep-plat") X.form.platform = e.target.value;
    if (e.target.id === "ep-site") X.form.site = e.target.value;
    if (e.target.id === "epm-plat") X.mab.platform = e.target.value;
    if (e.target.id === "epm-group") X.mab.group = e.target.value;
    const ef = e.target.closest("[data-ep-editform]");
    if (e.target.id === "epe-plat" && ef && X.eds[ef.dataset.epEditform]) X.eds[ef.dataset.epEditform].platform = e.target.value;
    if (e.target.dataset.gName !== undefined && X.g && current === "endpoints") return rerender(); // the save bar appears
    if (e.target.dataset.epGrp !== undefined && X.g) { X.g.assign[e.target.dataset.epGrp] = e.target.value; return rerender(); }
    if (e.target.dataset.gParent !== undefined && X.g) {
      const id = e.target.dataset.gParent, p = e.target.value;
      if (p && gDesc(id).includes(p)) return; // never move a group under its own subtree
      const g = gFind(id); if (g) g.parent = p;
      return rerender();
    }
    if (e.target.id === "eps-hidden" && X.set) X.set.hidden = e.target.checked;
    if (e.target.id === "eps-wired" && X.set) X.set.wired = e.target.checked;
  });
  document.addEventListener("submit", (e) => {
    if (e.target.closest("[data-ep-form]")) { e.preventDefault(); return create(); }
    if (e.target.closest("[data-ep-mabform]")) { e.preventDefault(); return createMab(); }
    if (e.target.closest("[data-ep-editform],[data-ep-set]")) { e.preventDefault(); if (!X.busy) saveAll(); } // Enter in a field = the page's Save
  });
  window.addEventListener("hashchange", () => { X.err = ""; X.note = ""; X.arm = ""; X.g = null; X.sel = ""; X.ed = ""; X.eds = {}; X.set = null; if (/^#\/(endpoints|item)/.test(location.hash)) load(); });
  /* one Save for the page (app.js puts it in the bottom-right corner and asks before leaving with unsaved changes).
     On an endpoint's item page the Details tab edits the same endpoint. */
  const itemId = (hash) => decodeURIComponent((String(hash).match(/[?&]id=([^&]+)/) || [])[1] || "");
  ICCEdit.register({
    on: (name, hash) => (ICC().features || {}).endpoints && (name === "endpoints" || (name === "item" && !/[?&]t=radius/.test(hash) && !!(X.data && X.data.endpoints.some((e) => e.id === itemId(hash))))),
    editable: () => !!(X.data && X.data.canManage), dirty, save: saveAll, discard, busy: () => X.busy === "save",
    label: () => { const n = (groupsDirty() ? 1 : 0) + assignDirty().length + editsDirty().length + (setDirty() ? 1 : 0); return `${n} unsaved change${n === 1 ? "" : "s"}`; },
  });
  window.ICCEndpoints = { load, get, details };
})();
