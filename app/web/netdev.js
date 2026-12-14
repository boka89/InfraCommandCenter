/* Policy › Network devices (#/netdev, and #/netdev?v=groups for the groups): the switches, access points, firewalls and
   gateways of the inventory (type: network), arranged in a free group hierarchy, with editable name / IP / role
   overrides and the RADIUS NAS clients folded in (they used to have their own menu). Everything persists to
   netgroups.yaml (groups, assignment, overrides) and radius.yaml (NAS clients, no secrets) — one commit per save. NAS
   shared secrets typed here go to ICC's data volume (radius-nas-secrets.json), are masked and shown only on the eye. RADIUS policies can match on the
   group and the role of a device (the bundle carries both).
   Data: /papi/netgroups. SPDX-License-Identifier: Apache-2.0 */
(() => {
  const N = (S.netdev = { data: null, err: "", note: "", busy: "", loading: false, q: "", fg: "", ui: { sel: "", arm: "", focus: "" }, g: null, ed: "" });
  const clone = (x) => JSON.parse(JSON.stringify(x));
  const rerender = () => { if (POLICY_ROUTES.includes(current)) render(); };
  const msgs = () => `${N.err ? `<div class="acc-err">${esc(N.err)}</div>` : ""}${N.note ? `<div class="card pki-note">${esc(N.note)}</div>` : ""}`;

  /* pending state: groups, assignment, overrides and the NAS clients ({device, ip, secret: key name, secretSet,
     sharedSecret: a new shared secret typed here, sent once with Save and then only kept on ICC's data volume}) */
  const fresh = () => { N.g = { groups: clone(N.data.groups || []), assign: {}, ov: clone(N.data.overrides || {}), nas: clone(N.data.nas || []) }; for (const d of N.data.devices) N.g.assign[d.id] = N.data.assign[d.id] || ""; };
  async function load() {
    if (N.loading) return; N.loading = true;
    try {
      N.data = await papi("GET", "/netgroups"); N.err = ""; fresh();
    } catch (e) { N.err = e.message; }
    N.loading = false; rerender();
  }
  ICCSecret.fetchers.nas = async (key) => (await papi("POST", "/netgroups/secret", { device: key.replace(/^nas:/, "") })).secret;
  async function save() {
    N.busy = "save"; N.err = ""; N.note = ""; rerender();
    try {
      N.data = await papi("POST", "/netgroups", { groups: N.g.groups, assign: N.g.assign, overrides: N.g.ov,
        nas: N.g.nas.map((n) => ({ device: n.device, ip: n.ip, secret: n.secret || "", ...(n.sharedSecret ? { sharedSecret: n.sharedSecret } : {}) })) });
      fresh(); N.ed = ""; N.note = "Saved. Shared secrets stay on ICC's data volume, never in Git.";
      for (const k of [...ICCSecret.shown.keys()]) if (k.startsWith("nas")) ICCSecret.hide(k);
    } catch (e) { N.err = e.message; }
    N.busy = ""; rerender();
    return N.err;
  }
  const nasCmp = (l) => JSON.stringify((l || []).map((n) => [n.device, n.ip, n.secret || "", n.sharedSecret || ""]));
  const dirty = () => N.g && N.data && (JSON.stringify(N.g.groups) !== JSON.stringify(N.data.groups || [])
    || JSON.stringify(N.g.assign) !== JSON.stringify(Object.fromEntries(N.data.devices.map((d) => [d.id, N.data.assign[d.id] || ""])))
    || JSON.stringify(N.g.ov) !== JSON.stringify(N.data.overrides || {})
    || nasCmp(N.g.nas) !== nasCmp(N.data.nas));
  const inSel = (d) => {
    const gid = N.g.assign[d.id] || "";
    if (N.fg === "") return true;
    if (N.fg === "-") return !gid || !N.g.groups.some((g) => g.id === gid);
    return !!gid && ICCG.desc(N.g.groups, N.fg).includes(gid);
  };
  const nasOf = (id) => N.g.nas.find((n) => n.device === id);
  const val = (x, key) => (N.g.ov[x.id] || {})[key] || x[key] || "";

  /* what the RADIUS column says about a device */
  function nasCell(x) {
    const n = nasOf(x.id);
    if (!n) return '<span class="faint">not a NAS client</span>';
    const src = `<div class="sub mono">${esc(n.ip)}</div>`;
    if (n.sharedSecret) return `${ICCSecret.text({ key: "nasnew:" + x.id, value: n.sharedSecret })} <span class="pill warn">not saved</span>${src}`;
    if (n.secretSet) return ICCSecret.text({ key: "nas:" + x.id, fetch: N.data.canManage ? "nas" : "" }) + src;
    if (n.secret && n.secret !== x.id) return `<span class="faint">RADIUS Secret key</span> ${ICCSecret.text({ key: "ndk:" + x.id, value: n.secret })}${src}`;
    return `<span class="pill warn" title="No shared secret stored in ICC. The RADIUS pods read the key ${esc(n.secret || x.id)} of their NAS Secret, if it is there.">no secret in ICC</span>${src}`;
  }
  function editForm(x, d) {
    const n = nasOf(x.id), ov = N.g.ov[x.id] || {};
    const inp = (key, label, mono) => `<label for="nde-${key}">${label}</label><input id="nde-${key}" data-nd-ov="${esc(x.id)}" data-nd-key="${key}" value="${esc(ov[key] || "")}" placeholder="${esc(x[key] || "—")} (inventory)" ${mono ? 'class="mono"' : ""} autocomplete="off">`;
    return `<div class="nd-form" data-nd-form="${esc(x.id)}">
      ${inp("name", "Name")}${inp("role", "Role")}${inp("ip", "IP / subnet", true)}
      <label for="nde-grp">Group</label><select id="nde-grp" data-nd-grp="${esc(x.id)}">${ICCG.options(N.g.groups, N.g.assign[x.id] || "", "(no group)")}</select>
      <label>RADIUS</label><label class="pill nd-nas"><input type="checkbox" data-nd-nas="${esc(x.id)}" ${n ? "checked" : ""}> NAS client: may send RADIUS requests</label>
      ${n ? `<label for="nde-src">Requests from</label><input id="nde-src" class="mono" data-nd-src="${esc(x.id)}" value="${esc(n.ip)}" placeholder="${esc(val(x, "ip"))}" autocomplete="off">
      <label for="nde-sec">Shared secret</label><div>${ICCSecret.input({ key: n.sharedSecret ? "nasnew:" + x.id : "nas:" + x.id, attrs: `id="nde-sec" data-nd-secret="${esc(x.id)}"`, value: n.sharedSecret || "",
          fetch: n.secretSet && !n.sharedSecret ? "nas" : "", placeholder: n.secretSet ? "stored, type a new one to change it" : "the RADIUS shared secret of this device" })}
        <div class="faint acc-hint">Kept on ICC's data volume (never in Git) and sent to the RADIUS pods in their token-protected policy bundle.${n.secretSet || n.sharedSecret ? "" : ` Without one, the pods read the key <span class="mono">${esc(n.secret || x.id)}</span> of their NAS Secret.`}</div></div>` : ""}
    </div><div class="faint acc-hint">Empty fields keep the inventory value. Everything is saved with the page's Save button.</div>`;
  }
  function table(d) {
    const q = N.q.toLowerCase(), gs = N.g.groups;
    const rows = d.devices.filter((x) => inSel(x) && (!q || [x.id, val(x, "name"), x.site, val(x, "role"), x.os, val(x, "ip")].join(" ").toLowerCase().includes(q)));
    const gcell = (x) => { const gid = N.g.assign[x.id] || ""; return gid && gs.some((g) => g.id === gid) ? esc(ICCG.path(gs, gid)) : '<span class="faint">—</span>'; };
    return `<div class="filters"><input type="search" id="nd-q" placeholder="Name, role, address…" value="${esc(N.q)}" aria-label="Search network devices">
      <select id="nd-fg" aria-label="Network device group">${ICCG.options(gs, N.fg, "All groups").replace("</option>", '</option><option value="-"' + (N.fg === "-" ? " selected" : "") + ">Without a group</option>")}</select>
      <span class="sp"></span><span class="faint">${rows.length} of ${d.devices.length} · from the inventory</span></div>
      <div class="card pad0 scroll"><table class="tbl acc-tbl nd-tbl"><thead><tr><th>Device</th><th>Group</th><th>Role</th><th>IP / subnet</th><th>RADIUS shared secret</th><th></th></tr></thead><tbody>
      ${rows.map((x) => { const ch = !!N.g.ov[x.id];
        return `<tr><td class="acc-who"><a href="#/item?id=${encodeURIComponent(x.id)}"><b>${esc(val(x, "name"))}</b></a><div class="sub mono">${esc(x.id)}${x.site ? ` · ${esc(x.site)}` : ""}</div></td>
        <td>${gcell(x)}</td><td>${esc(val(x, "role") || "—")}</td><td class="mono">${esc(val(x, "ip") || "—")}${ch ? ' <span class="faint" title="Changed here, the inventory keeps the original">*</span>' : ""}</td>
        <td>${nasCell(x)}</td>
        <td class="num">${d.canManage ? `<button class="ghost sm" data-nd-edit="${esc(x.id)}">${N.ed === x.id ? "Close" : "Edit"}</button>` : ""}</td></tr>
        ${N.ed === x.id && d.canManage ? `<tr class="ise-edit"><td colspan="6">${editForm(x, d)}</td></tr>` : ""}`; }).join("")
        || `<tr><td colspan="6" class="faint">${N.fg ? "No devices in this group." : (q ? "No matches." : "No network devices in the inventory.")}</td></tr>`}</tbody></table></div>
      <p class="muted acc-note">Name, role, address and group are overrides: the inventory keeps the original values, <span class="mono">${esc(d.file)}</span> only stores what you change here.
        A NAS client may send RADIUS requests to the RADIUS servers; its shared secret is never shown until you press the eye, and never written to Git.</p>`;
  }

  const members = (d) => d.devices.map((x) => ({ id: x.id, name: val(x, "name"), sub: [val(x, "role"), val(x, "ip")].filter(Boolean).join(" · ") }));
  function bar(d, v) {
    const btn = (key, label, n) => `<a href="#/netdev${key === "list" ? "" : "?v=" + key}" class="btn-seg ${v === key ? "on" : ""}" ${v === key ? 'aria-current="page"' : ""}>${label} <span class="faint">${n}</span></a>`;
    return `<div class="pg-bar"><div class="seg" role="tablist">${btn("list", "Network devices", d.devices.length)}${btn("groups", "Network device groups", N.g.groups.length)}</div><span class="sp"></span>
      ${v === "groups" && d.canManage ? `<button class="ghost sm" data-g-addroot="1" ${N.busy ? "disabled" : ""}>${icon("plus", "xs")} New group</button>` : ""}</div>`;
  }
  window.netdevPage = (params = {}) => {
    if (!N.data) { load(); return hero("Network devices", "", []) + `<div class="card"><div class="empty">${N.err ? esc(N.err) : "Loading…"}</div></div>`; }
    const d = N.data;
    if (!N.g) fresh(); // back on the page: the last loaded data until the reload lands
    if (params.edit && d.devices.some((x) => x.id === params.edit) && N.opened !== params.edit) { N.opened = N.ed = params.edit; N.q = ""; N.fg = ""; } // from the RADIUS servers list
    const v = params.v === "groups" ? "groups" : "list";
    if (v === "groups") {
      setTimeout(() => ICCG.focus(N.ui), 0);
      return hero("Network device groups", "Groups for the switches, access points, firewalls and gateways. RADIUS policy sets and rules match on the group of the NAS a request comes through (DEVICE · Network Device Group), parents included.",
        [[N.g.groups.length, "groups"], [Object.values(N.g.assign).filter(Boolean).length, "devices in a group"], [d.devices.length, "devices"]]) +
        msgs() + bar(d, v) + ICCG.view({ what: "network devices", one: "network device", groups: N.g.groups, assign: N.g.assign, members: members(d), sel: N.ui.sel, arm: N.ui.arm,
          canManage: d.canManage, busy: N.busy, file: d.file, hint: "Put a device in a group here, or with Edit on the Network devices list." });
    }
    if (N.ed) setTimeout(() => { const r = document.querySelector(`[data-nd-form="${CSS.escape(N.ed)}"]`); if (r && params.edit) r.scrollIntoView({ block: "center" }); }, 0);
    return hero("Network devices", "Switches, access points, firewalls and gateways from the inventory, and the NAS clients of the RADIUS servers.",
      [[d.devices.length, "devices"], [N.g.groups.length, "groups"], [Object.values(N.g.assign).filter(Boolean).length, "in a group"], [N.g.nas.length, "NAS clients"],
        [N.g.nas.filter((n) => !n.secretSet && !n.sharedSecret).length, "NAS without a secret in ICC"]]) +
      msgs() + bar(d, v) + table(d);
  };

  /* events: the group views (groups.js) and the device editor */
  document.addEventListener("click", (e) => {
    if (current !== "netdev" || !N.g) return;
    if (ICCG.handle(e, N.g, N.ui) === "render") return rerender();
    const t = e.target.closest("[data-nd-edit]"); if (!t) return;
    e.preventDefault();
    N.ed = N.ed === t.dataset.ndEdit ? "" : t.dataset.ndEdit; // closing keeps the pending edit
    rerender();
  });
  document.addEventListener("keydown", (e) => { if (current === "netdev" && N.g && ICCG.handle(e, N.g, N.ui) === "render") rerender(); });
  document.addEventListener("input", (e) => {
    if (current !== "netdev" || !N.g) return;
    if (ICCG.handle(e, N.g, N.ui)) return;
    const t = e.target, ds = t.dataset;
    if (ds.ndOv !== undefined) {
      const id = ds.ndOv, key = ds.ndKey;
      N.g.ov[id] = N.g.ov[id] || {}; N.g.ov[id][key] = t.value.trim() ? t.value : "";
      if (!N.g.ov[id][key]) { delete N.g.ov[id][key]; if (!Object.keys(N.g.ov[id]).length) delete N.g.ov[id]; }
      return;
    }
    if (ds.ndSrc !== undefined) { const n = nasOf(ds.ndSrc); if (n) n.ip = t.value.trim(); return; }
    if (ds.ndSecret !== undefined) {
      const n = nasOf(ds.ndSecret); if (!n) return;
      const was = !!n.sharedSecret; n.sharedSecret = t.value;
      if (!t.value) delete n.sharedSecret;
      if (was !== !!t.value && ICCSecret.isShown((was ? "nasnew:" : "nas:") + n.device)) ICCSecret.shown.set((was ? "nas:" : "nasnew:") + n.device, "");
      return;
    }
    if (t.id === "nd-q") { N.q = t.value; render(true); const q = $("#nd-q"); if (q && document.activeElement !== q) { q.focus(); q.setSelectionRange(q.value.length, q.value.length); } }
  });
  document.addEventListener("change", (e) => {
    if (current !== "netdev" || !N.g) return;
    if (ICCG.handle(e, N.g, N.ui) === "render") return rerender();
    const t = e.target, ds = t.dataset;
    if (t.id === "nd-fg") { N.fg = t.value; return rerender(); }
    if (ds.ndGrp !== undefined) { N.g.assign[ds.ndGrp] = t.value; return rerender(); }
    if (ds.ndNas !== undefined) {
      const id = ds.ndNas, x = N.data.devices.find((d) => d.id === id) || {};
      if (t.checked && !nasOf(id)) {
        const old = (N.data.nas || []).find((n) => n.device === id); // unticked and ticked again: as it was
        N.g.nas.push(old ? clone(old) : { device: id, ip: val(x, "ip"), secret: "", secretSet: false });
      } else if (!t.checked) N.g.nas = N.g.nas.filter((n) => n.device !== id);
      return rerender();
    }
    // text fields update the state while typing; leaving the field re-renders, so the table and the save bar follow
    if (ds.ndOv !== undefined || ds.ndSrc !== undefined || ds.ndSecret !== undefined) return rerender();
  });
  let lastHash = location.hash;
  window.addEventListener("hashchange", () => {
    const was = lastHash; lastHash = location.hash;
    N.err = ""; N.note = ""; N.ui.arm = "";
    if (/^#\/netdev/.test(was) && /^#\/netdev/.test(location.hash)) return; // Network devices <-> groups: keep everything
    N.g = null; N.ui.sel = ""; N.fg = ""; N.ed = ""; N.opened = "";
    if (/^#\/netdev/.test(location.hash)) load();
  });
  /* the page's one Save, bottom right (app.js): groups, overrides and NAS clients in one commit */
  ICCEdit.register({ on: (name) => name === "netdev", editable: () => !!(N.data && N.data.canManage), dirty: () => !!dirty(), save, busy: () => N.busy === "save",
    keeps: (name) => name === "netdev", discard: () => { if (N.data) fresh(); N.err = ""; } });
  window.ICCNetdev = { load };
})();
