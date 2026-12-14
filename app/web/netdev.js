/* Policy › Network devices (#/netdev): the switches, access points, firewalls and gateways of the inventory
   (type: network), arranged in a free group hierarchy, with editable name / IP / role overrides and the RADIUS
   NAS clients folded in (they used to have their own menu). Everything persists to netgroups.yaml (groups,
   assignment, overrides) and radius.yaml (NAS clients) — one commit per save. RADIUS policies can match on the
   group and the role of a device (the bundle carries both).
   Data: /papi/netgroups. SPDX-License-Identifier: Apache-2.0 */
(() => {
  const N = (S.netdev = { data: null, err: "", note: "", busy: "", loading: false, q: "", sel: "", g: null });
  const clone = (x) => JSON.parse(JSON.stringify(x));
  const rerender = () => { if (POLICY_ROUTES.includes(current)) render(); };
  const msgs = () => `${N.err ? `<div class="acc-err">${esc(N.err)}</div>` : ""}${N.note ? `<div class="card pki-note">${esc(N.note)}</div>` : ""}`;

  async function load() {
    if (N.loading) return; N.loading = true;
    try {
      N.data = await papi("GET", "/netgroups"); N.err = "";
      N.g = { groups: clone(N.data.groups || []), assign: {}, ov: clone(N.data.overrides || {}), nas: clone(N.data.nas || []) };
      for (const d of N.data.devices) N.g.assign[d.id] = N.data.assign[d.id] || "";
    } catch (e) { N.err = e.message; }
    N.loading = false; rerender();
  }
  async function save() {
    N.busy = "groups"; N.err = ""; N.note = ""; rerender();
    try {
      N.data = await papi("POST", "/netgroups", { groups: N.g.groups, assign: N.g.assign, overrides: N.g.ov, nas: N.g.nas });
      N.g = { groups: clone(N.data.groups || []), assign: {}, ov: clone(N.data.overrides || {}), nas: clone(N.data.nas || []) };
      for (const d of N.data.devices) N.g.assign[d.id] = N.data.assign[d.id] || "";
      N.note = "Saved.";
    } catch (e) { N.err = e.message; }
    N.busy = ""; rerender();
  }
  const dirty = () => N.g && N.data && (JSON.stringify(N.g.groups) !== JSON.stringify(N.data.groups || [])
    || JSON.stringify(N.g.assign) !== JSON.stringify(Object.fromEntries(N.data.devices.map((d) => [d.id, N.data.assign[d.id] || ""])))
    || JSON.stringify(N.g.ov) !== JSON.stringify(N.data.overrides || {})
    || JSON.stringify(N.g.nas) !== JSON.stringify(N.data.nas || []));
  const inSel = (d) => {
    if (N.sel === "") return true;
    const gid = N.g.assign[d.id] || "";
    if (gid === N.sel) return true;
    const desc = (id) => [id, ...(N.g.groups.filter((g) => g.parent === id).flatMap((g) => desc(g.id)))];
    return !!gid && desc(N.sel).includes(gid);
  };

  function table(d) {
    const q = N.q.toLowerCase();
    const rows = d.devices.filter((x) => inSel(x) && (!q || [x.id, x.name, x.site, x.role, x.os, x.ip].join(" ").toLowerCase().includes(q)));
    const gsel = (x) => {
      if (!d.canManage) return esc((N.g.groups.find((g) => g.id === (N.g.assign[x.id] || "")) || {}).name || "—");
      return `<select data-nd-grp="${esc(x.id)}" title="Group"><option value="">(no group)</option>${
        N.g.groups.map((g) => `<option value="${esc(g.id)}" ${(N.g.assign[x.id] || "") === g.id ? "selected" : ""}>${esc(g.name)}</option>`).join("")}</select>`;
    };
    const nas = (x) => N.g.nas.find((n) => n.device === x.id);
    const edit = (x, key, mono) => {
      const ov = (N.g.ov[x.id] || {})[key] || "";
      if (!d.canManage) return esc(ov || (key === "name" ? x.name : key === "ip" ? x.ip : x.role) || "—");
      return `<input data-nd-ov="${esc(x.id)}" data-nd-key="${key}" value="${esc(ov)}" placeholder="${esc(x[key] || "—")}" ${mono ? 'class="mono"' : ""}>`;
    };
    return `<div class="filters"><input type="search" id="nd-q" placeholder="Name, role, address…" value="${esc(N.q)}"><span class="sp"></span>
      <span class="faint">${rows.length} of ${d.devices.length} network devices · from the inventory</span></div>
      <div class="card pad0 scroll"><table class="tbl acc-tbl"><thead><tr><th>Device</th><th>Name</th><th>Group</th><th>Role</th><th>IP / subnet</th><th>RADIUS secret</th><th></th></tr></thead><tbody>
      ${rows.map((x) => { const n = nas(x) || {};
        return `<tr><td class="acc-who"><a href="#/item?id=${encodeURIComponent(x.id)}"><b>${esc(x.name)}</b></a><div class="sub mono">${esc(x.id)}</div></td>
        <td>${edit(x, "name")}</td>
        <td>${gsel(x)}</td>
        <td>${edit(x, "role")}</td>
        <td class="mono">${edit(x, "ip", true)}</td>
        <td>${d.canManage ? `<input class="mono" data-nd-secret="${esc(x.id)}" placeholder="(not a NAS client)" value="${esc(n.secret || "")}">` : `<span class="mono">${esc(n.secret || "—")}</span>`}</td>
        <td class="num">${d.canManage && nas(x) ? `<button class="ghost sm" data-nd-nasdel="${esc(x.id)}" title="Remove the NAS client">✕</button>` : ""}</td></tr>`; }).join("")
        || `<tr><td colspan="7" class="faint">${N.sel ? "No devices in this group." : (q ? "No matches." : "No network devices in the inventory.")}</td></tr>`}</tbody></table></div>
      <p class="muted acc-note">Name, role, address and group are overrides — the inventory keeps the original values, <span class="mono">${esc(d.file)}</span> only stores what you change here.
        A RADIUS secret turns the device into a NAS client (it may send RADIUS requests); the secret itself stays in the <span class="mono">icc-radius-nas</span> secret under that name.</p>`;
  }

  window.netdevPage = () => {
    if (!N.data) { load(); return hero("Network devices", "", []) + `<div class="card"><div class="empty">${N.err ? esc(N.err) : "Loading…"}</div></div>`; }
    const d = N.data;
    const treeCard = ICCG.tree({ title: "Network Device Groups", hint: "RADIUS policy sets and rules match on the group of the NAS a request comes through (DEVICE · Network Device Group), parents included.", what: "network devices", sel: N.sel, canManage: d.canManage, busy: N.busy, groups: N.g ? N.g.groups : [],
      members: N.g ? N.g.assign : Object.fromEntries(d.devices.map((x) => [x.id, d.assign[x.id] || ""])), file: d.file });
    return hero("Network devices", "Switches, access points, firewalls and gateways from the inventory, grouped any way you like — and every NAS client of the RADIUS servers.",
      [[d.devices.length, "devices"], [d.groups.length, "groups"], [Object.values(d.assign).filter(Boolean).length, "in a group"], [(d.nas || []).length, "NAS clients"]]) +
      msgs() + `<div class="ep-grid">${treeCard}<div>${table(d)}</div></div>` +
      (dirty() ? `<div class="grp-savebar"><span>Unsaved changes</span><button class="ghost sm" data-g-discard="1" ${N.busy ? "disabled" : ""}>Discard</button>
        <button class="primary sm" data-g-save="1" ${N.busy ? "disabled" : ""}>${N.busy === "groups" ? "Saving…" : "Save changes"}</button></div>` : "");
  };

  /* group tree + device editor events (shared component, groups.js) */
  const gFind = (id) => N.g.groups.find((g) => g.id === id);
  const gDesc = (id) => [id, ...N.g.groups.filter((g) => g.parent === id).flatMap((g) => gDesc(g.id))];
  document.addEventListener("click", (e) => {
    if (current !== "netdev") return;
    const sel = e.target.closest("[data-g-sel]");
    if (sel && !e.target.closest("input,select,button")) { N.sel = sel.dataset.gSel; return rerender(); }
    const t = e.target.closest("[data-g-add],[data-g-addroot],[data-g-del],[data-g-save],[data-g-discard],[data-nd-nasdel]"); if (!t) return;
    e.preventDefault();
    if (t.dataset.gAdd !== undefined) { N.g.groups.push({ id: ICCG.genId(N.g.groups), name: "", parent: t.dataset.gAdd || "" }); return rerender(); }
    if (t.dataset.gAddroot !== undefined) { N.g.groups.push({ id: ICCG.genId(N.g.groups), name: "", parent: "" }); return rerender(); }
    if (t.dataset.gDel !== undefined) {
      const id = t.dataset.gDel, parent = (gFind(id) || {}).parent || "";
      N.g.groups = N.g.groups.filter((g) => g.id !== id).map((g) => (g.parent === id ? { ...g, parent } : g));
      N.g.assign = Object.fromEntries(Object.entries(N.g.assign).map(([k, v]) => [k, v === id ? "" : v]));
      if (N.sel === id) N.sel = parent;
      return rerender();
    }
    if (t.dataset.gSave !== undefined) return save();
    if (t.dataset.gDiscard !== undefined) return load();
    if (t.dataset.ndNasdel !== undefined) {
      N.g.nas = N.g.nas.filter((n) => n.device !== t.dataset.ndNasdel);
      return rerender();
    }
  });
  document.addEventListener("input", (e) => {
    if (current !== "netdev") return;
    if (e.target.dataset.gName !== undefined && N.g) { const g = gFind(e.target.dataset.gName); if (g) g.name = e.target.value; return; }
    if (e.target.dataset.ndOv !== undefined && N.g) {
      const id = e.target.dataset.ndOv, key = e.target.dataset.ndKey;
      N.g.ov[id] = N.g.ov[id] || {}; N.g.ov[id][key] = e.target.value;
      if (!e.target.value) { delete N.g.ov[id][key]; if (!Object.keys(N.g.ov[id]).length) delete N.g.ov[id]; }
      return;
    }
    if (e.target.dataset.ndSecret !== undefined && N.g) {
      const id = e.target.dataset.ndSecret, dev = N.data.devices.find((d) => d.id === id) || {}, cur = N.g.nas.find((n) => n.device === id);
      if (e.target.value.trim()) {
        const ip = (N.g.ov[id] || {}).ip || dev.ip || "";
        if (cur) cur.secret = e.target.value; else N.g.nas.push({ device: id, ip, secret: e.target.value });
      } else if (cur) N.g.nas = N.g.nas.filter((n) => n.device !== id);
      return;
    }
    if (e.target.id === "nd-q") { N.q = e.target.value; render(true); const q = $("#nd-q"); if (q && document.activeElement !== q) { q.focus(); q.setSelectionRange(q.value.length, q.value.length); } }
  });
  document.addEventListener("change", (e) => {
    if (current !== "netdev") return;
    if (e.target.dataset.ndGrp !== undefined && N.g) { N.g.assign[e.target.dataset.ndGrp] = e.target.value; return rerender(); }
    if (e.target.dataset.gParent !== undefined && N.g) {
      const id = e.target.dataset.gParent, p = e.target.value;
      if (p && gDesc(id).includes(p)) return rerender();
      const g = gFind(id); if (g) g.parent = p;
      return rerender();
    }
    // text fields update the state while typing; leaving the field re-renders, so the save bar appears
    if (e.target.dataset.gName !== undefined || e.target.dataset.ndOv !== undefined || e.target.dataset.ndSecret !== undefined) return rerender();
  });
  window.addEventListener("hashchange", () => { N.err = ""; N.note = ""; N.g = null; N.sel = ""; if (/^#\/netdev/.test(location.hash)) load(); });
  window.ICCNetdev = { load };
})();
