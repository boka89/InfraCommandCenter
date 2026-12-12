/* Policy › Network devices (#/netdev): the switches, access points, firewalls and gateways of the inventory
   (type: network), arranged in a free group hierarchy (netgroups.yaml in the config repository, built with the
   shared group tree in groups.js). The RADIUS NAS clients (Policy › NAS clients) reference these devices by id.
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
      N.g = { groups: clone(N.data.groups || []), assign: Object.fromEntries(N.data.devices.map((d) => [d.id, N.data.assign[d.id] || ""])) };
    } catch (e) { N.err = e.message; }
    N.loading = false; rerender();
  }
  async function save() {
    N.busy = "groups"; N.err = ""; N.note = ""; rerender();
    try {
      N.data = await papi("POST", "/netgroups", { groups: N.g.groups, assign: N.g.assign });
      N.g = { groups: clone(N.data.groups || []), assign: Object.fromEntries(N.data.devices.map((d) => [d.id, N.data.assign[d.id] || ""])) };
      N.note = "Groups saved.";
    } catch (e) { N.err = e.message; }
    N.busy = ""; rerender();
  }
  const dirty = () => N.g && N.data && (JSON.stringify(N.g.groups) !== JSON.stringify(N.data.groups || []) ||
    JSON.stringify(N.g.assign) !== JSON.stringify(Object.fromEntries(N.data.devices.map((d) => [d.id, N.data.assign[d.id] || ""]))));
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
    return `<div class="filters"><input type="search" id="nd-q" placeholder="Name, role, address…" value="${esc(N.q)}"><span class="sp"></span>
      <span class="faint">${rows.length} of ${d.devices.length} network devices · from the inventory</span></div>
      <div class="card pad0 scroll"><table class="tbl acc-tbl"><thead><tr><th>Device</th><th>Group</th><th>Site</th><th>Role</th><th>Address</th></tr></thead><tbody>
      ${rows.map((x) => `<tr><td class="acc-who"><a href="#/item?id=${encodeURIComponent(x.id)}"><b>${esc(x.name)}</b></a><div class="sub mono">${esc(x.id)}</div></td>
        <td>${d.canManage ? `<select data-nd-grp="${esc(x.id)}" title="Group"><option value="">(no group)</option>${
          N.g.groups.map((g) => `<option value="${esc(g.id)}" ${(N.g.assign[x.id] || "") === g.id ? "selected" : ""}>${esc(g.name)}</option>`).join("")}</select>`
          : esc((N.g.groups.find((g) => g.id === (N.g.assign[x.id] || "")) || {}).name || "—")}</td>
        <td>${esc(x.site || "—")}</td><td>${esc(x.role || "—")}</td><td class="mono faint">${esc(x.ip || "—")}</td></tr>`).join("")
        || `<tr><td colspan="5" class="faint">${N.sel ? "No devices in this group." : (q ? "No matches." : "No network devices in the inventory.")}</td></tr>`}</tbody></table></div>
      <p class="muted acc-note">The devices come from the inventory (type <span class="mono">network</span>); groups live in <span class="mono">${esc(d.file)}</span> and are used to organise them here and in the RADIUS views.</p>`;
  }

  window.netdevPage = () => {
    if (!N.data) { load(); return hero("Network devices", "", []) + `<div class="card"><div class="empty">${N.err ? esc(N.err) : "Loading…"}</div></div>`; }
    const d = N.data;
    const treeCard = ICCG.tree({ what: "network devices", sel: N.sel, canManage: d.canManage, busy: N.busy, groups: N.g ? N.g.groups : [],
      members: N.g ? N.g.assign : Object.fromEntries(d.devices.map((x) => [x.id, d.assign[x.id] || ""])), file: d.file });
    return hero("Network devices", "Switches, access points, firewalls and gateways from the inventory, grouped any way you like.",
      [[d.devices.length, "devices"], [d.groups.length, "groups"], [Object.values(d.assign).filter(Boolean).length, "in a group"]]) +
      msgs() + `<div class="ep-grid">${treeCard}<div>${table(d)}</div></div>`;
  };

  /* group tree events, same shape as endpoints.js */
  const gFind = (id) => N.g.groups.find((g) => g.id === id);
  const gDesc = (id) => [id, ...N.g.groups.filter((g) => g.parent === id).flatMap((g) => gDesc(g.id))];
  document.addEventListener("click", (e) => {
    if (current !== "netdev") return;
    const sel = e.target.closest("[data-g-sel]");
    if (sel && !e.target.closest("input,select,button")) { N.sel = sel.dataset.gSel; return rerender(); }
    const t = e.target.closest("[data-g-add],[data-g-addroot],[data-g-del],[data-g-save]"); if (!t) return;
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
  });
  document.addEventListener("input", (e) => {
    if (current !== "netdev") return;
    if (e.target.dataset.gName !== undefined && N.g) { const g = gFind(e.target.dataset.gName); if (g) g.name = e.target.value; return; }
    if (e.target.id === "nd-q") { N.q = e.target.value; render(true); const q = $("#nd-q"); if (q && document.activeElement !== q) { q.focus(); q.setSelectionRange(q.value.length, q.value.length); } }
  });
  document.addEventListener("change", (e) => {
    if (current !== "netdev") return;
    if (e.target.dataset.ndGrp !== undefined && N.g) { N.g.assign[e.target.dataset.ndGrp] = e.target.value; return; }
    if (e.target.dataset.gParent !== undefined && N.g) {
      const id = e.target.dataset.gParent, p = e.target.value;
      if (p && gDesc(id).includes(p)) return;
      const g = gFind(id); if (g) g.parent = p;
    }
  });
  window.addEventListener("hashchange", () => { N.err = ""; N.note = ""; N.g = null; N.sel = ""; if (/^#\/netdev/.test(location.hash)) load(); });
  window.ICCNetdev = { load };
})();
