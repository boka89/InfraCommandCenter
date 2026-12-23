/* RADIUS views of the Policy menu:
     #/rules            Policy Sets (ordered; conditions, allowed protocols, hits) — open one for its
                        Authentication and Authorization Policy (ordered rules: conditions -> authorization profile)
     #/rules?v=profiles Authorization Profiles (Policy Elements › Results): access type, VLAN, ACL, reauth timer, iPSK
     #/rules?v=servers  RADIUS servers (agents) and the CRL setting
     #/log              RADIUS live log
   and the RADIUS settings on an inventory device / endpoint. Data: /papi/radius (radius.yaml + radius-devices.yaml in
   the config repository; events, agent health and identity PSKs on the data volume). Every save is a commit; the
   RADIUS agents pick it up within one poll. SPDX-License-Identifier: Apache-2.0 */
(() => {
  const R = (S.radius = { data: null, dev: {}, err: "", note: "", busy: "", loading: false, sets: null, profs: null, defs: null, open: "", edit: "", test: { method: "eap-tls" },
    testRes: null, lq: "", ld: "all", devForm: {}, shown: {} });
  const rerender = () => { if (POLICY_ROUTES.includes(current) || current === "item") render(); };
  const clone = (x) => JSON.parse(JSON.stringify(x));
  const list = (s) => String(s || "").split(/[,\n]+/).map((x) => x.trim()).filter(Boolean);
  const when = (iso) => (iso ? fmtDT(Date.parse(iso)) : "—");
  const decPill = (d) => `<span class="pill ${d === "accept" ? "ok" : "bad"}">${d === "accept" ? "accepted" : "rejected"}</span>`;
  const msgs = () => `${R.err ? `<div class="acc-err">${esc(R.err)}</div>` : ""}${R.note ? `<div class="card pki-note">${esc(R.note)}</div>` : ""}`;
  const slug = (s, taken, base) => { let b = String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 34) || base, id = b, n = 2; while (taken.has(id)) id = `${b}-${n++}`; return id; };
  const sub = () => (location.hash.match(/[?&]v=([a-z]+)/) || [])[1] || "sets";
  const METHOD = { "eap-tls": "EAP-TLS", mab: "MAB" };
  const custom = (d) => (d.profiles || []).filter((p) => !p.builtin);

  async function load(device) {
    if (R.loading) return; R.loading = true;
    try {
      if (device) R.dev[device] = await papi("GET", `/radius?device=${encodeURIComponent(device)}`);
      else { R.data = await papi("GET", "/radius"); if (!dirtySets()) R.sets = clone(R.data.policySets); if (!dirtyProfs()) R.profs = clone(custom(R.data)); if (!dirtyDefs()) R.defs = clone(R.data.defaults); }
      R.err = "";
    } catch (e) { R.err = e.message; }
    R.loading = false; rerender();
  }
  const dirtySets = () => !!(R.sets && R.data && JSON.stringify(R.sets) !== JSON.stringify(R.data.policySets));
  const strip = (p) => { const q = { ...p }; delete q.pskSet; delete q.pskValue; return q; };
  const dirtyProfs = () => !!(R.profs && R.data && (JSON.stringify(R.profs.map(strip)) !== JSON.stringify(custom(R.data).map(strip)) || R.profs.some((p) => p.pskValue)));
  const dirtyDefs = () => !!(R.defs && R.data && JSON.stringify(R.defs) !== JSON.stringify(R.data.defaults));
  const dirty = () => dirtySets() || dirtyProfs() || dirtyDefs();
  /* a condition with nothing chosen would vanish on save and the rule would match everyone: refuse it */
  function emptyCond() {
    const hole = (m) => Object.keys(m || {}).find((k) => !(m[k] || []).filter((v) => String(v).trim()).length);
    const say = (where, k, forSet) => `${where}: the condition “${(attrs(R.data, forSet).find(([x]) => x === k) || [k, "", k])[2]}” has no value. Choose one or remove the condition.`;
    for (const s of R.sets || []) {
      const k = hole(s.match); if (k) return say(`Policy set “${s.name || s.id}”`, k, true);
      for (const r of s.rules || []) { const q = hole(r.match); if (q) return say(`Rule “${r.name || r.id || "unnamed"}” in “${s.name || s.id}”`, q, false); }
    }
    return "";
  }
  /* the RADIUS policy page's one Save (bottom right, app.js): policy sets, authorization profiles and the CRL
     setting together, one commit */
  async function saveAll() {
    const empty = emptyCond();
    if (empty) { R.err = empty; rerender(); return R.err; }
    const sections = {};
    if (dirtySets()) sections.policySets = R.sets;
    if (dirtyProfs()) sections.profiles = R.profs;
    if (dirtyDefs()) sections.defaults = R.defs;
    R.busy = "save"; R.err = ""; R.note = ""; rerender();
    try {
      R.data = await papi("POST", "/radius/save", { sections });
      R.sets = clone(R.data.policySets); R.profs = clone(custom(R.data)); R.defs = clone(R.data.defaults); R.edit = "";
      R.note = "Saved. The RADIUS servers apply it within about 15 seconds.";
    } catch (e) { R.err = e.message; }
    R.busy = ""; rerender();
    return R.err;
  }
  function discard() { if (!R.data) return; R.sets = clone(R.data.policySets); R.profs = clone(custom(R.data)); R.defs = clone(R.data.defaults); R.edit = ""; R.err = ""; }
  async function test() {
    R.busy = "test"; rerender();
    try { R.testRes = await papi("POST", "/radius/test", R.test); R.err = ""; } catch (e) { R.err = e.message; R.testRes = null; }
    R.busy = ""; rerender();
  }

  /* ---------- condition dictionary (attributes a condition can test) ---------- */
  function attrs(d, forSet) {
    const names = (gs) => gs.map((g) => [g.id, g.path || g.name]);
    const all = [
      ["identityGroups", "IdentityGroup", "Name", [...names(d.identityGroups || []), ["unknown", "Unknown (MAC not in Endpoints)"]]],
      ["methods", "Network Access", "Authentication method", [["eap-tls", "EAP-TLS (certificate)"], ["mab", "MAB (MAC address, iPSK)"]]],
      ["ssids", "Radius", "SSID (Called-Station-Id)", null],
      ["nasGroups", "DEVICE", "Network Device Group", names(d.groups || [])],
      ["nas", "Network Access", "NAS (network device)", (d.nasClients || []).map((n) => [n.device, (d.devices[n.device] || {}).name || n.device])],
      ["sites", "DEVICE", "Location (site)", (d.sites || []).map((s) => [s, s])],
      ["types", "Endpoint", "Device type", [...new Set([...(d.types || []), "endpoint"])].map((t) => [t, t])],
      ["groups", "Endpoint", "Network device group (device logging in)", names(d.groups || [])],
      ["roles", "Endpoint", "Device role", (d.roles || []).map((r) => [r, r])],
    ];
    return forSet ? all.filter(([k]) => ["methods", "ssids", "nas", "nasGroups", "sites"].includes(k)) : all;
  }
  function condText(m, d) {
    const parts = attrs(d, false).filter(([k]) => (m || {})[k] && m[k].length).map(([k, dict, a, opts]) => {
      const lbl = (v) => ((opts || []).find(([x]) => x === v) || [v, v])[1];
      return `<span class="ise-c"><span class="ise-dict">${esc(dict)}·${esc(a)}</span> ${m[k].length > 1 ? "IN" : "EQUALS"} <b>${esc(m[k].map(lbl).join(", "))}</b></span>`;
    });
    return parts.length ? parts.join('<span class="ise-and">AND</span>') : '<span class="faint">any</span>';
  }
  /* editor for one match object at state path `path` (e.g. sets.1.rules.0.match) */
  function condEditor(m, d, path, forSet) {
    const A = attrs(d, forSet), used = A.filter(([k]) => (m || {})[k] !== undefined);
    const row = ([k, dict, a, opts]) => `<div class="ise-crow"><div class="ise-cattr"><span class="ise-dict">${esc(dict)}</span>${esc(a)}</div>
      <div class="ise-cop">${opts ? "equals any of" : "equals"}</div>
      <div class="ise-cval">${opts ? `<div class="chips">${opts.map(([v, l]) => `<label class="pill${(m[k] || []).includes(v) ? " on" : ""}"><input type="checkbox" data-bl="${path}.${k}" value="${esc(v)}" ${(m[k] || []).includes(v) ? "checked" : ""}> ${esc(l)}</label>`).join("") || '<span class="faint">nothing to pick yet</span>'}</div>`
        : `<input data-bs="${path}.${k}" value="${esc((m[k] || []).join(", "))}" placeholder="values, comma separated">`}</div>
      <button class="ghost sm" type="button" data-rc-del="${path}.${k}" title="Remove this condition">✕</button></div>`;
    const free = A.filter(([k]) => (m || {})[k] === undefined);
    return `<div class="ise-cedit">${used.map(row).join('<div class="ise-and">AND</div>') || '<div class="faint" style="padding:6px 0">No conditions: matches everything.</div>'}
      ${free.length ? `<div class="acc-add" style="margin-top:8px"><select data-rc-add="${path}"><option value="">+ Add attribute…</option>${free.map(([k, dict, a]) => `<option value="${k}">${esc(dict)} · ${esc(a)}</option>`).join("")}</select></div>` : ""}</div>`;
  }
  const profSel = (d, path, val) => `<select data-bv="${path}" ${d.canManage ? "" : "disabled"}>${[...(d.profiles || []).filter((p) => p.builtin), ...(R.profs || [])].map((p) =>
    `<option value="${esc(p.id)}" ${val === p.id ? "selected" : ""}>${esc(p.name || p.id)}</option>`).join("")}</select>`;
  const hits = (d, k) => `<span class="faint">${(d.hits || {})[k] || 0}</span>`;
  const status = (on) => `<span class="dot ${on ? "up" : "stopped"}" title="${on ? "enabled" : "disabled"}"></span>`;
  const protos = (s) => (s.methods || []).map((m) => `<span class="pill">${METHOD[m] || m}</span>`).join(" ");

  /* ---------- Policy Sets ---------- */
  function setsView(d) {
    const sets = R.sets || [], can = d.canManage, last = sets.length - 1;
    const rows = sets.map((s, i) => {
      const isDef = i === last, open = R.edit === `set:${i}`;
      return `<tr class="${s.enabled === false ? "rr-off" : ""}"><td>${status(s.enabled !== false)}</td>
        <td><b>${esc(s.name || s.id)}</b>${s.description ? `<div class="sub">${esc(s.description)}</div>` : ""}</td>
        <td>${isDef ? '<span class="faint">—</span>' : condText(s.match, d)}</td><td>${protos(s)}</td><td>${hits(d, "policySet:" + s.id)}</td>
        <td class="num">${can ? `${isDef ? "" : `<button class="ghost sm" data-rs-up="${i}" ${i ? "" : "disabled"} title="Move up">↑</button><button class="ghost sm" data-rs-down="${i}" ${i < last - 1 ? "" : "disabled"} title="Move down">↓</button>`}
          <button class="ghost sm" data-rs-edit="${i}" title="Edit name, conditions and allowed protocols">${open ? "Close" : "Edit"}</button>${isDef ? "" : `<button class="ghost sm" data-rs-del="${i}" title="Delete the policy set">✕</button>`}` : ""}</td>
        <td class="num"><a class="btn ghost sm" href="#/rules?set=${encodeURIComponent(s.id)}" title="Authentication and authorization policy">View ›</a></td></tr>
        ${open ? `<tr class="ise-edit"><td colspan="7">${setForm(s, i, d, isDef)}</td></tr>` : ""}`;
    }).join("");
    return `<div class="card pad0"><div class="title ise-title"><h2>Policy Sets</h2><span class="faint">first match wins · <span class="mono">${esc(d.file)}</span></span></div>
      <table class="tbl acc-tbl ise-tbl"><thead><tr><th style="width:56px">Status</th><th>Policy Set Name</th><th>Conditions</th><th>Allowed Protocols</th><th>Hits</th><th></th><th style="width:70px">View</th></tr></thead>
      <tbody>${rows}</tbody></table>
      ${can ? `<div class="acc-add ise-foot"><button class="ghost sm" data-rs-add="1">+ Add a policy set</button></div>` : ""}</div>
      ${testCard(d)}`;
  }
  function setForm(s, i, d, isDef) {
    const p = `sets.${i}`;
    return `<div class="ise-form"><div class="acc-add" style="margin-top:0"><input data-bv="${p}.name" value="${esc(s.name || "")}" placeholder="Policy set name">
        <input data-bv="${p}.description" value="${esc(s.description || "")}" placeholder="Description (optional)" style="flex:2">
        <label class="pill"><input type="checkbox" data-bc="${p}.enabled" ${s.enabled !== false ? "checked" : ""}> enabled</label></div>
      ${isDef ? '<p class="muted acc-note">The Default policy set matches every request that no set above takes; it has no conditions and stays last.</p>'
        : `<h3>Conditions</h3>${condEditor(s.match || {}, d, `${p}.match`, true)}`}
      <h3>Allowed protocols</h3><div class="chips">${Object.entries(METHOD).map(([k, l]) => `<label class="pill${(s.methods || []).includes(k) ? " on" : ""}"><input type="checkbox" data-bl="${p}.methods" value="${k}" ${(s.methods || []).includes(k) ? "checked" : ""}> ${l}</label>`).join("")}</div>
      <p class="muted acc-note">EAP-TLS: the device's certificate from this CA. MAB: the client MAC (switch ports, printers, cameras; iPSK Wi-Fi is MAB on a PSK SSID).</p></div>`;
  }

  /* ---------- one policy set: authentication + authorization ---------- */
  function setView(d, id) {
    const i = (R.sets || []).findIndex((s) => s.id === id);
    if (i < 0) return `<div class="card"><div class="empty">No policy set ${esc(id)}. <a href="#/rules">Policy Sets</a></div></div>`;
    const s = R.sets[i], can = d.canManage, p = `sets.${i}`, rules = s.rules || [];
    const rrows = rules.map((r, j) => {
      const open = R.edit === `rule:${i}:${j}`;
      return `<tr class="${r.enabled === false ? "rr-off" : ""}"><td>${status(r.enabled !== false)}</td><td><b>${esc(r.name || r.id)}</b></td>
        <td>${condText(r.match, d)}</td><td>${profSel(d, `${p}.rules.${j}.profile`, r.profile)}</td><td>${hits(d, `rule:${s.id}/${r.id}`)}</td>
        <td class="num">${can ? `<button class="ghost sm" data-rr-up="${j}" ${j ? "" : "disabled"} title="Move up">↑</button><button class="ghost sm" data-rr-down="${j}" ${j < rules.length - 1 ? "" : "disabled"} title="Move down">↓</button>
          <button class="ghost sm" data-rr-edit="${j}">${open ? "Close" : "Edit"}</button><button class="ghost sm" data-rr-dup="${j}" title="Duplicate">⧉</button><button class="ghost sm" data-rr-del="${j}" title="Delete the rule">✕</button>` : ""}</td></tr>
        ${open ? `<tr class="ise-edit"><td colspan="6"><div class="ise-form"><div class="acc-add" style="margin-top:0"><input data-bv="${p}.rules.${j}.name" value="${esc(r.name || "")}" placeholder="Rule name">
          <label class="pill"><input type="checkbox" data-bc="${p}.rules.${j}.enabled" ${r.enabled !== false ? "checked" : ""}> enabled</label></div>
          <h3>Conditions</h3>${condEditor(r.match || {}, d, `${p}.rules.${j}.match`, false)}</div></td></tr>` : ""}`;
    }).join("");
    const mab = (s.methods || []).includes("mab"), tls = (s.methods || []).includes("eap-tls");
    return `<div class="ise-crumb"><a href="#/rules">Policy Sets</a> › <b>${esc(s.name || s.id)}</b> ${s.enabled === false ? '<span class="pill idle">disabled</span>' : ""}
        <span class="sp"></span>${protos(s)}</div>
      <div class="card pad0"><div class="title ise-title"><h2>Authentication Policy</h2><span class="faint">who is it?</span></div>
        <table class="tbl acc-tbl ise-tbl"><thead><tr><th style="width:56px">Status</th><th>Rule Name</th><th>Conditions</th><th>Use</th><th>Options</th></tr></thead><tbody>
          <tr class="${tls ? "" : "rr-off"}"><td>${status(tls)}</td><td><b>Dot1X EAP-TLS</b></td><td><span class="ise-c"><span class="ise-dict">Network Access·</span>Protocol EQUALS <b>EAP-TLS</b></span></td>
            <td>Certificate Authentication Profile (this CA, CRL)</td><td class="faint">reject unknown, revoked or expired certificates</td></tr>
          <tr class="${mab ? "" : "rr-off"}"><td>${status(mab)}</td><td><b>MAB</b></td><td><span class="ise-c"><span class="ise-dict">Network Access·</span>Protocol EQUALS <b>MAB</b></span></td>
            <td>Internal Endpoints (Policy › Endpoints)</td>
            <td>If MAC not found: ${can ? `<select data-bv="${p}.unknownMac" ${mab ? "" : "disabled"}><option value="reject" ${s.unknownMac !== "continue" ? "selected" : ""}>REJECT</option><option value="continue" ${s.unknownMac === "continue" ? "selected" : ""}>CONTINUE (identity group Unknown)</option></select>` : esc(s.unknownMac === "continue" ? "CONTINUE" : "REJECT")}</td></tr>
        </tbody></table>
        <p class="muted acc-note ise-pad">Allowed protocols come from the policy set (Edit on <a href="#/rules">Policy Sets</a>). A MAB request is a MAC address as user name and password (PAP or CHAP) from a NAS client.</p></div>
      <div class="card pad0" style="margin-top:14px"><div class="title ise-title"><h2>Authorization Policy</h2><span class="faint">first match wins; the device's RADIUS tab can pin a profile</span></div>
        <table class="tbl acc-tbl ise-tbl"><thead><tr><th style="width:56px">Status</th><th>Rule Name</th><th>Conditions</th><th>Results · Profiles</th><th>Hits</th><th></th></tr></thead><tbody>
          ${rrows}
          <tr class="ise-default"><td>${status(true)}</td><td><b>Default</b></td><td><span class="faint">—</span></td><td>${profSel(d, `${p}.default`, s.default || "deny")}</td><td>${hits(d, `rule:${s.id}/default`)}</td><td></td></tr>
        </tbody></table>
        ${can ? `<div class="acc-add ise-foot"><button class="ghost sm" data-rr-add="1">+ Add a rule</button><a class="btn ghost sm" href="#/rules?v=profiles">Authorization profiles</a></div>` : ""}</div>
      ${testCard(d)}`;
  }

  /* ---------- Authorization Profiles ---------- */
  const profAttrs = (p) => {
    if (p.action === "reject") return ["Access Type = ACCESS_REJECT"];
    const a = ["Access Type = ACCESS_ACCEPT"];
    if (p.vlan) a.push("Tunnel-Type = VLAN", "Tunnel-Medium-Type = 802", `Tunnel-Private-Group-ID = ${p.vlan}`);
    if (p.filterId) a.push(`Filter-ID = ${p.filterId}`);
    if (p.sessionTimeout) a.push(`Session-Timeout = ${p.sessionTimeout}`);
    if (p.psk) a.push("cisco-av-pair = psk-mode=ascii", "cisco-av-pair = psk=••••••", "Aruba-MPSK-Passphrase = ••••••", "Tunnel-Password = ••••••");
    return a;
  };
  function usedBy(id) {
    const out = [];
    for (const s of R.sets || []) { for (const r of s.rules || []) if (r.profile === id) out.push(`${s.name} › ${r.name}`); if (s.default === id) out.push(`${s.name} › Default`); }
    return out;
  }
  function profilesView(d) {
    const can = d.canManage, profs = R.profs || [];
    const row = (p, i) => {
      const open = R.edit === `prof:${i}`, u = usedBy(p.id);
      return `<tr><td><b>${esc(p.name || p.id)}</b><div class="sub mono">${esc(p.id)}${p.description ? ` · ${esc(p.description)}` : ""}</div></td>
        <td><span class="pill ${p.action === "reject" ? "bad" : "ok"}">${p.action === "reject" ? "ACCESS_REJECT" : "ACCESS_ACCEPT"}</span></td>
        <td>${esc(p.vlan || "—")}</td><td class="mono">${esc(p.filterId || "—")}</td><td>${p.sessionTimeout ? `${esc(p.sessionTimeout)} s` : "—"}</td>
        <td>${p.psk ? (p.pskSet || p.pskValue ? '<span class="pill ok">PSK set</span>' : '<span class="pill warn">PSK missing</span>') : "—"}</td>
        <td class="faint" title="${esc(u.join("\n"))}">${u.length ? `${u.length} rule${u.length > 1 ? "s" : ""}` : "unused"}</td>
        <td class="num">${p.builtin || !can ? "" : `<button class="ghost sm" data-rp-edit="${i}">${open ? "Close" : "Edit"}</button><button class="ghost sm" data-rp-dup="${i}" title="Duplicate">⧉</button><button class="ghost sm" data-rp-del="${i}" title="Delete">✕</button>`}</td></tr>
        ${open ? `<tr class="ise-edit"><td colspan="8">${profForm(p, i, d)}</td></tr>` : ""}`;
    };
    const builtin = (d.profiles || []).filter((p) => p.builtin).map((p) => row(p, -1)).join("");
    return `<div class="card pad0"><div class="title ise-title"><h2>Authorization Profiles</h2><span class="faint">Policy Elements › Results · <span class="mono">${esc(d.file)}</span></span></div>
      <table class="tbl acc-tbl ise-tbl"><thead><tr><th>Name</th><th>Access Type</th><th>VLAN</th><th>ACL (Filter-ID)</th><th>Reauth</th><th>iPSK</th><th>Used by</th><th></th></tr></thead>
      <tbody>${builtin}${profs.map(row).join("")}</tbody></table>
      ${can ? `<div class="acc-add ise-foot"><button class="ghost sm" data-rp-add="1">+ Add a profile</button></div>` : ""}</div>
      <p class="muted acc-note" style="margin-top:10px">Identity PSKs are secrets: they are kept on ICC's data volume (not in Git) and reach the RADIUS servers only inside their token-protected policy bundle.</p>`;
  }
  function profForm(p, i, d) {
    const q = `profs.${i}`, acc = p.action !== "reject";
    return `<div class="ise-form ise-prof"><div>
      <div class="ise-frow"><label>Name</label><input data-bv="${q}.name" value="${esc(p.name || "")}" placeholder="e.g. Staff VLAN"></div>
      <div class="ise-frow"><label>Description</label><input data-bv="${q}.description" value="${esc(p.description || "")}" placeholder="optional"></div>
      <div class="ise-frow"><label>Access Type</label><select data-bv="${q}.action"><option value="accept" ${acc ? "selected" : ""}>ACCESS_ACCEPT</option><option value="reject" ${acc ? "" : "selected"}>ACCESS_REJECT</option></select></div>
      ${acc ? `<h3>Common Tasks</h3>
      <div class="ise-frow"><label>VLAN</label><input data-bn="${q}.vlan" inputmode="numeric" value="${esc(p.vlan || "")}" placeholder="ID 1–4094 (empty: the port's own)" style="max-width:240px"></div>
      <div class="ise-frow"><label>ACL (Filter-ID)</label><input data-bv="${q}.filterId" value="${esc(p.filterId || "")}" placeholder="ACL name on the switch / WLC"></div>
      <div class="ise-frow"><label>Reauthentication</label><input data-bn="${q}.sessionTimeout" inputmode="numeric" value="${esc(p.sessionTimeout || "")}" placeholder="Session-Timeout in seconds (60–604800)" style="max-width:280px"></div>
      <div class="ise-frow"><label>Identity PSK</label><div><label class="pill${p.psk ? " on" : ""}"><input type="checkbox" data-bc="${q}.psk" ${p.psk ? "checked" : ""}> iPSK: send this PSK for the SSID</label>
        ${p.psk ? `<div class="acc-add">${ICCSecret.input({ key: (p.pskValue ? "psknew:" : "psk:") + p.id, attrs: `data-bv="${q}.pskValue" style="max-width:320px"`, value: p.pskValue || "",
            fetch: p.pskSet && !p.pskValue ? "psk" : "", placeholder: p.pskSet ? "set, type a new one to change it" : "the Wi-Fi passphrase, 8–63 characters" })}</div>
          <div class="faint acc-hint">For an SSID in iPSK / MPSK mode with MAC filtering: the controller asks RADIUS with the client MAC (MAB) and uses this passphrase for that client.</div>` : ""}</div></div>` : ""}
      </div><div class="ise-attrs"><h3>Attributes Details</h3><pre class="mono">${esc(profAttrs(p).join("\n"))}</pre></div></div>`;
  }

  /* ---------- tester ---------- */
  function testCard(d) {
    const t = R.test, r = R.testRes;
    return `<div class="card" style="margin-top:14px"><div class="title"><h2>Which rule matches?</h2><span class="faint">uses the saved policy</span></div>
      <form class="acc-add" data-rr-test="1" style="margin-top:0"><select id="rr-t-method">${Object.entries(METHOD).map(([k, l]) => `<option value="${k}" ${t.method === k ? "selected" : ""}>${l}</option>`).join("")}</select>
        ${t.method === "mab" ? `<input id="rr-t-mac" placeholder="Client MAC, e.g. 3c:22:fb:12:34:56" value="${esc(t.mac || "")}" class="mono">`
          : `<input list="rr-devs" id="rr-t-dev" placeholder="Device or endpoint id" value="${esc(t.device || "")}"><datalist id="rr-devs">${Object.entries(d.devices || {}).map(([id, v]) => `<option value="${esc(id)}">${esc(v.name)}</option>`).join("")}</datalist>`}
        <select id="rr-t-nas"><option value="">any NAS</option>${(d.nasClients || []).map((n) => `<option ${t.nas === n.device ? "selected" : ""}>${esc(n.device)}</option>`).join("")}</select>
        <input id="rr-t-ssid" placeholder="SSID (Wi-Fi)" value="${esc(t.ssid || "")}" style="max-width:160px"><button class="sm" type="submit">${R.busy === "test" ? "…" : "Test"}</button></form>
      ${r ? `<div style="margin-top:10px">${decPill(r.decision)} ${esc(r.reason)}${r.device ? ` <span class="faint">device <a href="#/item?id=${encodeURIComponent(r.device)}&t=radius">${esc(r.device)}</a></span>` : ""}${r.validCert === false ? ' <span class="bad-text">This device has no valid certificate now, so its real login is refused.</span>' : ""}
        ${Object.keys(r.reply || {}).length ? `<pre class="mono sub ise-reply">${esc(Object.entries(r.reply).flatMap(([k, v]) => (Array.isArray(v) ? v : [v]).map((x) => `${k} = ${x}`)).join("\n"))}</pre>` : ""}</div>`
        : `<p class="muted acc-note">EAP-TLS: as if the device showed a valid certificate. MAB: as if a switch or controller asked for this MAC.</p>`}</div>`;
  }

  /* ---------- servers + settings ---------- */
  function agentsCard(d) {
    const rows = d.agents || [];
    const body = rows.length ? `<table class="tbl acc-tbl"><thead><tr><th>Server</th><th>Status</th><th>Policy</th><th>CRL valid until</th><th>Server certificate</th><th>NAS clients</th><th>Logins</th></tr></thead><tbody>
      ${rows.map((a) => `<tr><td class="mono">${esc(a.name)}</td>
        <td>${a.online ? '<span class="pill ok">online</span>' : `<span class="pill bad">last seen ${esc(when(a.seenAt))}</span>`}${a.bundleError ? `<div class="sub acc-hint">${esc(a.bundleError)}</div>` : ""}</td>
        <td>${a.current ? '<span class="pill ok">current</span>' : '<span class="pill warn">updating</span>'}</td>
        <td>${esc(when(a.crlNextUpdate))}</td><td>${esc(when(a.serverCertNotAfter))}${d.canManage ? ` <button class="ghost sm" data-rad-renew="${esc(a.name)}" ${R.busy ? "disabled" : ""} title="Have this RADIUS pod re-key itself and get a new certificate">${R.busy === "renew" ? "Renewing…" : "Renew"}</button>` : ""}</td>
        <td>${a.nasClients ?? "—"}${(a.missingNas || []).length ? ` <span class="pill warn">${a.missingNas.length} without a shared secret</span>` : ""}</td>
        <td class="faint">${a.accepts || 0} accepted · ${a.rejects || 0} rejected</td></tr>`).join("")}</tbody></table>`
      : `<div class="empty">${d.enabled ? "No RADIUS server has reported yet." : "The RADIUS servers are not deployed (radius.enabled in the Helm values). You can prepare the policy and NAS clients now."}</div>`;
    /* the NAS clients a RADIUS server has no shared secret for, by name (they cannot send requests to it) */
    const miss = new Map();
    for (const a of rows) for (const m of a.missingNas || []) { const k = m.device || m.name; if (!miss.has(k)) miss.set(k, { ...m, servers: [] }); miss.get(k).servers.push(a.name); }
    const warn = miss.size ? `<div class="card nas-miss" role="alert"><div class="title"><h2>${miss.size} NAS device${miss.size === 1 ? " has" : "s have"} no shared secret</h2></div>
      <p class="muted acc-note" style="margin-top:0">The RADIUS servers ignore requests from ${miss.size === 1 ? "this device" : "these devices"} until a shared secret is set. Set it on Network devices (Edit, Shared secret); it is kept out of Git.</p>
      <table class="tbl acc-tbl"><thead><tr><th>NAS device</th><th>Missing on</th><th></th></tr></thead><tbody>${[...miss.values()].map((m) => `<tr>
        <td class="acc-who">${m.device ? `<a href="#/item?id=${encodeURIComponent(m.device)}&t=radius"><b>${esc(m.name)}</b></a><div class="sub mono">${esc(m.device)}</div>` : esc(m.name)}</td>
        <td class="mono">${m.servers.length === rows.length && rows.length > 1 ? "all servers" : esc(m.servers.join(", "))}</td>
        <td class="num">${m.device && d.canManage ? `<a class="btn-link" href="#/netdev?edit=${encodeURIComponent(m.device)}">Set the shared secret</a>` : ""}</td></tr>`).join("")}</tbody></table></div>` : "";
    return `${warn}<div class="card"><div class="title"><h2>RADIUS servers</h2><span class="faint">certificate name <span class="mono">${esc(d.serverName || "—")}</span></span></div>${body}</div>`;
  }
  function serversView(d) {
    const df = R.defs || (R.defs = clone(d.defaults));
    return `${agentsCard(d)}<div class="acc-cols" style="margin-top:14px">
      <div class="card"><div class="title"><h2>Certificate revocation</h2></div>
        <dl class="kv"><dt>CRL expired</dt><dd><select id="rr-stale" ${d.canManage ? "" : "disabled"}>${["reject", "accept"].map((v) => `<option ${df.staleCrl === v ? "selected" : ""}>${v}</option>`).join("")}</select></dd></dl>
        <p class="muted acc-note">The CRL is valid for 7 days. If the CA and ICC are both down longer than that, "reject" stops all EAP-TLS logins (safe), "accept" keeps them working but ignores new revocations.</p>
</div>
      <div class="card"><div class="title"><h2>Accounting and NAS clients</h2></div>
        <dl class="kv"><dt>Accounting</dt><dd>on, every login is in the <a href="#/log">RADIUS live log</a></dd><dt>NAS clients</dt><dd>${(d.nasClients || []).length} · set the RADIUS secret on <a href="#/netdev">Network devices</a></dd></dl></div></div>`;
  }

  /* ---------- live log ---------- */
  // the log stores ids; show the names of the saved policy (the id when the set, rule or profile is gone)
  const polPath = (e) => {
    const d = R.data || {}, nm = (l, id) => { const x = (l || []).find((y) => y.id === id); return (x && x.name) || id; };
    const s = (d.policySets || []).find((x) => x.id === e.policySet);
    return [e.policySet && nm(d.policySets, e.policySet), (e.rule || e.policy) && nm(s && s.rules, e.rule || e.policy), e.profile && nm(d.profiles, e.profile)].filter(Boolean).join(" › ");
  };
  // a refused device tries again every minute: one row with a count (newest first, so the row shows the last try)
  const grouped = (rows) => {
    const seen = new Map(), out = [];
    for (const e of rows) {
      const k = e.decision === "accept" ? "" : [e.reason, e.mac, e.device, e.cn, e.nas, e.ssid].join("|");
      if (k && seen.has(k)) { const g = seen.get(k); g.n++; g.first = e.at; continue; }
      const g = { ...e, n: 1 };
      if (k) seen.set(k, g);
      out.push(g);
    }
    return out;
  };
  const evTable = (rows, cols) => `<table class="tbl acc-tbl"><thead><tr><th>Time</th><th>Result</th>${cols.includes("device") ? "<th>Identity</th>" : ""}<th>Method</th><th>Policy</th><th>Reason</th><th>NAS · SSID</th><th>Client MAC</th><th>VLAN</th>${cols.includes("agent") ? "<th>Server</th>" : ""}</tr></thead><tbody>
    ${grouped(rows).map((e) => `<tr><td class="faint nowrap">${esc(when(e.at))}</td><td class="nowrap">${decPill(e.decision)}${e.n > 1 ? ` <span class="faint" title="Same request ${e.n} times since ${esc(when(e.first))}">×${e.n}</span>` : ""}</td>
      ${cols.includes("device") ? `<td>${e.device ? `<a href="#/item?id=${encodeURIComponent(e.device)}&t=radius">${esc(e.device)}</a>` : `<span class="faint">${esc(e.cn || e.mac || (e.method === "nas" ? "—" : "unknown"))}</span>`}</td>` : ""}
      <td>${esc(METHOD[e.method] || (e.method === "nas" ? "—" : e.method) || "EAP-TLS")}</td><td class="faint">${esc(polPath(e))}</td>
      <td style="min-width:200px">${esc(e.reason || "")}</td><td class="faint">${esc([e.nas, e.ssid].filter(Boolean).join(" · "))}</td><td class="mono faint">${esc(e.mac || "")}</td><td>${esc(e.vlan || "")}</td>
      ${cols.includes("agent") ? `<td class="mono faint nowrap">${esc(e.agent || "")}</td>` : ""}</tr>`).join("") || `<tr><td colspan="10" class="faint">No logins yet.</td></tr>`}</tbody></table>`;
  function logView(d) {
    const q = R.lq.toLowerCase();
    const rows = (d.events || []).filter((e) => (R.ld === "all" || e.decision === R.ld) && (!q || [e.device, e.reason, e.nas, e.ssid, e.mac, e.cn, e.policy, e.rule, e.profile, e.method].join(" ").toLowerCase().includes(q)));
    return `<div class="filters"><input type="search" id="rr-lq" placeholder="Device, reason, MAC, rule…" value="${esc(R.lq)}">
      <select id="rr-ld">${[["all", "All"], ["accept", "Accepted"], ["reject", "Rejected"]].map(([v, l]) => `<option value="${v}" ${R.ld === v ? "selected" : ""}>${l}</option>`).join("")}</select>
      <span class="sp"></span><span class="faint">${(d.events || []).length ? `last ${plural(d.events.length, "login")}` : "no logins yet"}</span></div><div class="card pad0 scroll">${evTable(rows, ["device", "agent"])}</div>`;
  }

  function view(v) {
    if (!R.data) { load(); return `<div class="card"><div class="empty">${R.err ? esc(R.err) : "Loading…"}</div></div>`; }
    if (v === "log") return msgs() + logView(R.data);
    const d = R.data, t = sub(), set = (location.hash.match(/[?&]set=([^&]+)/) || [])[1];
    const tabs = `<div class="seg ise-seg">${[["sets", "Policy Sets"], ["profiles", "Authorization Profiles"], ["servers", "RADIUS servers"]].map(([k, l]) =>
      `<button data-rs-tab="${k}" class="${(set ? "sets" : t) === k ? "on" : ""}">${l}</button>`).join("")}</div>`;
    const body = set ? setView(d, decodeURIComponent(set)) : t === "profiles" ? profilesView(d) : t === "servers" ? serversView(d) : setsView(d);
    return tabs + msgs() + body;
  }

  /* ---------- RADIUS tab on a device ---------- */
  function itemCards(it) {
    R.cur = it.id; // the device whose RADIUS settings this page edits (the page's Save)
    const d = R.dev[it.id];
    if (!d) { load(it.id); return `<div class="card" style="margin-top:14px"><div class="empty">Loading RADIUS settings…</div></div>`; }
    const s = R.devForm[it.id] || (R.devForm[it.id] = clone(d.device.settings));
    const eff = R.test.device === it.id && R.testRes ? R.testRes : null;
    if (!eff && R.busy !== "test" && R.test.device !== it.id) {
      R.test = d.device.mac ? { method: "mab", device: it.id, mac: d.device.mac } : { method: "eap-tls", device: it.id };
      setTimeout(test, 0);
    }
    return `<div style="margin-top:14px">${msgs()}</div><div class="card"><div class="title"><h2>RADIUS settings</h2>${eff ? decPill(eff.validCert === false ? "reject" : eff.decision) : ""}</div>
        <form class="acc-add" data-rd-form="${esc(it.id)}">
          <label class="pill"><input type="checkbox" id="rd-en" ${s.enabled ? "checked" : ""} ${d.canManage ? "" : "disabled"}> RADIUS logins allowed</label>
          <select id="rd-pol" ${d.canManage ? "" : "disabled"}><option value="">Follow the policy sets</option>${d.profiles.map((p) => `<option value="${esc(p.id)}" ${s.profile === p.id ? "selected" : ""}>Always: ${esc(p.name || p.id)}</option>`).join("")}</select>
          <input id="rd-vlan" inputmode="numeric" placeholder="VLAN override" value="${esc(s.vlan || "")}" style="max-width:150px" ${d.canManage ? "" : "disabled"}></form>
        <p class="muted acc-note">${d.device.mac ? `MAC <span class="mono">${esc(d.device.mac)}</span> (MAB). ` : ""}${eff ? `${eff.validCert === false ? "No valid certificate: every EAP-TLS login is refused. With a certificate" : "Today"} (${esc(METHOD[eff.method] || "")}): ${esc(eff.reason)}${eff.reply && eff.reply["Tunnel-Private-Group-Id"] ? ` VLAN ${esc(eff.reply["Tunnel-Private-Group-Id"])}.` : ""}` : "Checking which rule applies…"} <a href="#/rules">Policy Sets</a></p></div>
      ${d.agent ? `<div class="card" style="margin-top:14px"><div class="title"><h2>Server certificate</h2>
          <button class="ghost sm" data-rad-renew="${esc(d.agent.name)}" ${R.busy ? "disabled" : ""} title="Have this RADIUS pod re-key itself and get a new certificate">${R.busy === "renew" ? "Renewing…" : "Renew now"}</button></div>
          <dl class="kv"><dt>Valid until</dt><dd>${esc((d.agent.serverCertNotAfter || "").slice(0, 10) || "—")}</dd><dt>Server</dt><dd class="mono">${esc(d.agent.name)}</dd><dt>Online</dt><dd>${d.agent.online ? "yes" : "no"}</dd></dl></div>` : ""}
      ${d.nas ? `<div class="card" style="margin-top:14px"><div class="title"><h2>NAS client</h2><a href="#/netdev">Network devices</a></div>
        <dl class="kv"><dt>Source</dt><dd class="mono">${esc(d.nas.ip)}</dd><dt>Shared secret</dt><dd>${d.nas.secretSet ? ICCSecret.text({ key: "nas:" + d.nas.device, fetch: d.canManage ? "nas" : "" })
          : `<span class="faint">not stored in ICC (read from the RADIUS pods' NAS Secret, if there)</span> · <a href="#/netdev?edit=${encodeURIComponent(d.nas.device)}">set it</a>`}</dd></dl>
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
    try { R.dev[id] = await papi("POST", "/radius/device", { device: id, ...R.devForm[id] }); R.devForm[id] = clone(R.dev[id].device.settings); R.test = {}; R.testRes = null; R.note = "Saved. The RADIUS servers apply it within about 15 seconds."; }
    catch (e) { R.err = e.message; }
    R.busy = ""; rerender();
    return R.err;
  }
  ICCSecret.fetchers.psk = async (key) => (await papi("POST", "/radius/psk", { profile: key.replace(/^psk:/, "") })).psk;

  /* ---------- state binding: data-bv (value), data-bn (number), data-bc (checkbox), data-bl (checkbox in a list), data-bs (comma list) ---------- */
  const root = () => ({ sets: R.sets, profs: R.profs });
  function at(path) {
    const ks = path.split("."), last = ks.pop();
    let o = root(); for (const k of ks) { if (o[k] === undefined) o[k] = {}; o = o[k]; }
    return [o, last];
  }
  function bind(t) {
    const ds = t.dataset;
    if (ds.bv !== undefined) { const [o, k] = at(ds.bv); if (t.value === "" && k !== "name") delete o[k]; else o[k] = t.value; return true; }
    if (ds.bn !== undefined) { const [o, k] = at(ds.bn); const n = parseInt(t.value, 10); if (n) o[k] = n; else delete o[k]; return true; }
    if (ds.bc !== undefined) { const [o, k] = at(ds.bc); o[k] = t.checked; if (k === "psk" && !t.checked) { delete o.psk; delete o.pskValue; } return true; }
    if (ds.bl !== undefined) { const [o, k] = at(ds.bl); const a = new Set(o[k] || []); if (t.checked) a.add(t.value); else a.delete(t.value); o[k] = [...a]; return true; }
    if (ds.bs !== undefined) { const [o, k] = at(ds.bs); o[k] = list(t.value); return true; }
    return false;
  }
  const curSet = () => { const id = decodeURIComponent((location.hash.match(/[?&]set=([^&]+)/) || [])[1] || ""); return R.sets.findIndex((s) => s.id === id); };
  const swap = (a, i, j) => { [a[i], a[j]] = [a[j], a[i]]; };
  const toggle = (k) => { R.edit = R.edit === k ? "" : k; };

  document.addEventListener("click", (e) => {
    if (!POLICY_ROUTES.includes(current) && current !== "item") return;
    const t = e.target.closest("[data-rs-tab],[data-rs-add],[data-rs-edit],[data-rs-up],[data-rs-down],[data-rs-del],[data-rr-add],[data-rr-edit],[data-rr-up],[data-rr-down],[data-rr-del],[data-rr-dup],[data-rc-del],[data-rp-add],[data-rp-edit],[data-rp-dup],[data-rp-del],[data-rp-show],[data-rad-renew]");
    if (!t) return;
    e.preventDefault(); const ds = t.dataset; R.note = ""; R.err = "";
    if (ds.rsTab) { location.hash = ds.rsTab === "sets" ? "#/rules" : `#/rules?v=${ds.rsTab}`; return; }
    if (ds.radRenew) return renew(ds.radRenew);
    if (ds.rsAdd) { const n = R.sets.length; R.sets.splice(n - 1, 0, { id: slug(`set-${n}`, new Set(R.sets.map((s) => s.id)), "set"), name: `New policy set ${n}`, enabled: true, match: {}, methods: ["eap-tls", "mab"], unknownMac: "reject", rules: [], default: "deny" }); R.edit = `set:${n - 1}`; }
    else if (ds.rsEdit) toggle(`set:${ds.rsEdit}`);
    else if (ds.rsUp || ds.rsDown) { const i = +(ds.rsUp || ds.rsDown); swap(R.sets, i, ds.rsUp ? i - 1 : i + 1); R.edit = ""; }
    else if (ds.rsDel) { R.sets.splice(+ds.rsDel, 1); R.edit = ""; }
    else if (ds.rcDel) { const [o, k] = at(ds.rcDel); delete o[k]; }
    else if (ds.rrAdd || ds.rrEdit || ds.rrUp || ds.rrDown || ds.rrDel || ds.rrDup) {
      const i = curSet(); if (i < 0) return; const s = R.sets[i]; s.rules = s.rules || [];
      const taken = new Set(R.sets.flatMap((x) => (x.rules || []).map((r) => r.id)));
      if (ds.rrAdd) { s.rules.push({ id: slug(`rule-${taken.size + 1}`, taken, "rule"), name: `Rule ${s.rules.length + 1}`, enabled: true, match: {}, profile: "permit" }); R.edit = `rule:${i}:${s.rules.length - 1}`; }
      else if (ds.rrEdit) toggle(`rule:${i}:${ds.rrEdit}`);
      else if (ds.rrDup) { const j = +ds.rrDup, r = clone(s.rules[j]); r.id = slug(r.id + "-copy", taken, "rule"); r.name = `${r.name} (copy)`; s.rules.splice(j + 1, 0, r); R.edit = `rule:${i}:${j + 1}`; }
      else if (ds.rrDel) { s.rules.splice(+ds.rrDel, 1); R.edit = ""; }
      else { const j = +(ds.rrUp || ds.rrDown); swap(s.rules, j, ds.rrUp ? j - 1 : j + 1); R.edit = ""; }
    }
    else if (ds.rpAdd) { const taken = new Set([...R.profs.map((p) => p.id), "permit", "deny"]); R.profs.push({ id: slug(`profile-${R.profs.length + 1}`, taken, "profile"), name: `New profile ${R.profs.length + 1}`, action: "accept" }); R.edit = `prof:${R.profs.length - 1}`; }
    else if (ds.rpEdit) toggle(`prof:${ds.rpEdit}`);
    else if (ds.rpDup) { const j = +ds.rpDup, p = clone(R.profs[j]); const taken = new Set([...R.profs.map((x) => x.id), "permit", "deny"]); p.id = slug(p.id + "-copy", taken, "profile"); p.name = `${p.name} (copy)`; delete p.pskSet; R.profs.splice(j + 1, 0, p); R.edit = `prof:${j + 1}`; }
    else if (ds.rpDel) { R.profs.splice(+ds.rpDel, 1); R.edit = ""; }
    rerender();
  });
  document.addEventListener("submit", (e) => {
    if (e.target.closest("[data-rr-test]")) {
      e.preventDefault(); const v = (id) => ($(id) ? $(id).value.trim() : "");
      R.test = { method: v("#rr-t-method") || "eap-tls", device: v("#rr-t-dev"), mac: v("#rr-t-mac"), nas: v("#rr-t-nas"), ssid: v("#rr-t-ssid") }; return test();
    }
    const df = e.target.closest("[data-rd-form]"); if (df) { e.preventDefault(); if (!R.busy) saveDevice(df.dataset.rdForm); } // Enter = the page's Save
  });
  document.addEventListener("change", (e) => {
    const t = e.target, id = (location.hash.match(/[?&]id=([^&]+)/) || [])[1];
    if (!POLICY_ROUTES.includes(current) && current !== "item") return;
    if (t.dataset.rcAdd !== undefined) { if (t.value) { const [o] = at(`${t.dataset.rcAdd}.x`); o[t.value] = []; } return rerender(); }
    if (bind(t)) return rerender();
    if (t.id === "rr-ld") { R.ld = t.value; return rerender(); }
    if (t.id === "rr-stale" && R.defs) { R.defs.staleCrl = t.value; return; }
    if (t.id === "rr-t-method") { R.test = { ...R.test, method: t.value }; R.testRes = null; return rerender(); }
    if (id && ["rd-en", "rd-pol"].includes(t.id)) { const s = R.devForm[decodeURIComponent(id)]; if (s) { if (t.id === "rd-en") s.enabled = t.checked; else s.profile = t.value; rerender(); } }
  });
  document.addEventListener("input", (e) => {
    const t = e.target, id = (location.hash.match(/[?&]id=([^&]+)/) || [])[1];
    if (!POLICY_ROUTES.includes(current) && current !== "item") return;
    if (t.matches("input[data-bv],input[data-bn],input[data-bs]")) { bind(t); return; } // re-rendered on change (blur), so typing keeps focus
    if (t.id === "rd-vlan" && id) { const s = R.devForm[decodeURIComponent(id)]; if (s) s.vlan = +t.value || 0; }
    if (t.id === "rr-lq") { R.lq = t.value; render(true); const q = $("#rr-lq"); if (q && document.activeElement !== q) { q.focus(); q.setSelectionRange(q.value.length, q.value.length); } }
  });
  window.addEventListener("hashchange", () => {
    R.err = ""; R.note = ""; R.edit = "";
    if (/^#\/(policy|endpoints|netdev|rules|nas|log|ca|certs)/.test(location.hash)) load();
    if (/^#\/item/.test(location.hash)) { R.dev = {}; R.devForm = {}; R.test = { method: "eap-tls" }; R.testRes = null; }
  });
  /* one Save per page, bottom right (app.js). RADIUS policy: the sub-views (policy sets, one set, profiles,
     servers) are one page, so moving between them keeps the pending changes. Device RADIUS tab: its settings. */
  const devNorm = (x) => JSON.stringify({ enabled: !!(x || {}).enabled, profile: (x || {}).profile || "", vlan: +(x || {}).vlan || 0 });
  const devDirty = (id) => !!(id && R.dev[id] && R.devForm[id] && devNorm(R.devForm[id]) !== devNorm(R.dev[id].device.settings));
  ICCEdit.register({ on: (name) => name === "rules", keeps: (name) => name === "rules", editable: () => !!(R.data && R.data.canManage),
    dirty, save: saveAll, discard, busy: () => R.busy === "save" });
  ICCEdit.register({ on: (name, hash) => name === "item" && /[?&]t=radius/.test(hash), editable: () => !!(R.dev[R.cur] || {}).canManage,
    dirty: () => devDirty(R.cur), save: () => saveDevice(R.cur), busy: () => R.busy === "device",
    discard: () => { if (R.dev[R.cur]) R.devForm[R.cur] = clone(R.dev[R.cur].device.settings); } });
  window.ICCRadius = { view, itemCards, load };
})();
