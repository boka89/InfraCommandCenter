/* Shared group views for the Policy menu (Endpoints › Endpoint groups, Network devices › Network device groups):
   a free hierarchy the user shapes at will. A group tree is a flat list [{id, name, parent}] with parent references;
   the roots have no parent. Members belong to at most one group; a parent counts its descendants' members too.
   The owning page keeps the pending state ({groups, assign: {member id: group id}}) and its one Save (ICCEdit);
   ICCG renders the groups view and applies the data-g-* events to that state (ICCG.handle).
   Layout: the tree on the left (names and counts only), the selected group's editor on the right (name, parent,
   subgroups, members, add members); one column on small screens.
   SPDX-License-Identifier: Apache-2.0 */
(() => {
  const genId = (groups) => {
    let i = 1;
    const taken = new Set(groups.map((g) => g.id));
    while (taken.has(`g${i}`)) i++;
    return `g${i}`;
  };
  const kids = (groups, parent) => groups.filter((g) => (g.parent || "") === (parent || ""));
  /* depth-ordered rows with nesting depth; orphans (parent deleted) become roots */
  function rows(groups) {
    const out = [];
    const walk = (parent, depth) => { for (const g of kids(groups, parent)) { out.push({ g, depth }); walk(g.id, depth + 1); } };
    walk("", 0);
    const done = new Set(out.map((r) => r.g.id));
    for (const g of groups) if (!done.has(g.id)) out.push({ g, depth: 0 }); // safety net (cycles, missing parents)
    return out;
  }
  const desc = (groups, id) => [id, ...kids(groups, id).flatMap((g) => desc(groups, g.id))];
  /* group id -> count of members in the subtree (members: {id: groupId}, "" = unassigned) */
  function counts(groups, members) {
    const out = { "": 0 };
    const sub = {};
    for (const g of groups) { out[g.id] = 0; sub[g.id] = new Set(desc(groups, g.id)); }
    for (const gid of Object.values(members || {})) {
      if (!sub[gid]) { out[""]++; continue; }
      for (const g of groups) if (sub[g.id].has(gid)) out[g.id]++;
    }
    return out;
  }
  /* "Parent › Child" */
  function path(groups, id) {
    const out = [], seen = new Set();
    let g = groups.find((x) => x.id === id);
    while (g && !seen.has(g.id)) { seen.add(g.id); out.unshift(g.name || "(unnamed)"); g = groups.find((x) => x.id === g.parent); }
    return out.join(" › ");
  }
  /* <option>s of the tree, indented; skip: ids left out (a group cannot move under itself) */
  const options = (groups, val, none, skip = []) => `<option value="">${esc(none)}</option>${rows(groups).filter((r) => !skip.includes(r.g.id))
    .map((r) => `<option value="${esc(r.g.id)}" ${val === r.g.id ? "selected" : ""}>${"   ".repeat(r.depth)}${esc(r.g.name || "(unnamed)")}</option>`).join("")}`;

  /* the groups view. o: {what: "endpoints", one: "endpoint", groups, assign, members: [{id, name, sub, href}], sel,
     canManage, busy, file, hint, q} */
  function view(o) {
    const gs = o.groups || [], can = o.canManage, c = counts(gs, o.assign);
    const name = (m) => `<a href="${esc(m.href || `#/item?id=${encodeURIComponent(m.id)}`)}"><b>${esc(m.name)}</b></a>${m.sub ? `<div class="sub mono">${esc(m.sub)}</div>` : ""}`;
    const tree = `<div class="card grp-card"><div class="title"><h2>Groups</h2><span class="faint">${gs.length}</span></div>
      <div class="grp-tree" role="tree">
        <div class="grp-item${o.sel === "" ? " grp-on" : ""}" data-g-sel="" role="treeitem" tabindex="0" aria-selected="${o.sel === ""}"><span class="grp-label">All groups</span><span class="faint">${Object.keys(o.assign || {}).length}</span></div>
        ${rows(gs).map((r) => `<div class="grp-item${o.sel === r.g.id ? " grp-on" : ""}" data-g-sel="${esc(r.g.id)}" role="treeitem" tabindex="0" aria-selected="${o.sel === r.g.id}" style="padding-left:${10 + r.depth * 16}px">
          <span class="grp-caret">${kids(gs, r.g.id).length ? "▾" : "·"}</span><span class="grp-label${r.g.name ? "" : " faint"}">${esc(r.g.name || "(unnamed)")}</span><span class="faint">${c[r.g.id] || 0}</span></div>`).join("")
          || '<div class="faint" style="padding:6px 10px">No groups yet.</div>'}
      </div>
      <p class="muted acc-note"><span class="mono">${esc(o.file || "")}</span></p></div>`;

    const g = gs.find((x) => x.id === o.sel);
    let main;
    if (!g) { // overview: every group with its members, and who has no group
      const none = (o.members || []).filter((m) => !(o.assign || {})[m.id] || !gs.some((x) => x.id === o.assign[m.id]));
      main = `<div class="card pad0 scroll"><div class="title" style="padding:12px 14px 0"><h2>All groups</h2></div>
        <table class="tbl acc-tbl"><thead><tr><th>Group</th><th>Parent</th><th class="num">Subgroups</th><th class="num">${esc(o.what)}</th></tr></thead><tbody>
        ${rows(gs).map((r) => `<tr class="grp-link" data-g-sel="${esc(r.g.id)}"><td style="padding-left:${12 + r.depth * 16}px"><a href="#" data-g-sel="${esc(r.g.id)}"><b>${esc(r.g.name || "(unnamed)")}</b></a></td>
          <td class="faint">${esc(r.g.parent ? path(gs, r.g.parent) : "—")}</td><td class="num">${kids(gs, r.g.id).length}</td><td class="num">${c[r.g.id] || 0}</td></tr>`).join("")
          || `<tr><td colspan="4" class="faint">No groups yet.${can ? " Use New group to make the first one." : ""}</td></tr>`}</tbody></table></div>
        ${o.hint ? `<p class="muted acc-note" style="margin:8px 0 0">${esc(o.hint)}</p>` : ""}
        <div class="card pad0 scroll" style="margin-top:14px"><div class="title" style="padding:12px 14px 0"><h2>Without a group</h2><span class="faint">${none.length}</span></div>
        ${none.length ? `<table class="tbl acc-tbl"><tbody>${none.map((m) => `<tr><td class="acc-who">${name(m)}</td>
          <td class="num">${can && gs.length ? `<select data-g-move="${esc(m.id)}" title="Put in a group" aria-label="Put ${esc(m.name)} in a group">${options(gs, "", "Put in a group…")}</select>` : ""}</td></tr>`).join("")}</tbody></table>`
          : `<div class="faint" style="padding:4px 14px 14px">${(o.members || []).length ? `Every ${esc(o.one)} is in a group.` : `There are no ${esc(o.what)} yet.`}</div>`}</div>`;
    } else {
      const own = (o.members || []).filter((m) => (o.assign || {})[m.id] === g.id);
      const inSub = c[g.id] - own.length;
      const others = (o.members || []).filter((m) => (o.assign || {})[m.id] !== g.id);
      const subs = kids(gs, g.id);
      main = `<div class="card"><div class="title"><h2>${esc(g.name || "New group")}</h2><span class="faint">${esc(path(gs, g.id))}</span></div>
        <div class="grp-form">
          <label for="g-name">Name</label>${can ? `<input id="g-name" data-g-name="${esc(g.id)}" value="${esc(g.name)}" placeholder="Group name" autocomplete="off">` : `<b>${esc(g.name)}</b>`}
          <label for="g-parent">Under</label>${can ? `<select id="g-parent" data-g-parent="${esc(g.id)}">${options(gs, g.parent || "", "(top level)", desc(gs, g.id))}</select>` : `<span>${esc(g.parent ? path(gs, g.parent) : "top level")}</span>`}
          <label>Subgroups</label><div class="chips">${subs.map((x) => `<a href="#" class="pill" data-g-sel="${esc(x.id)}">${esc(x.name || "(unnamed)")}</a>`).join("") || '<span class="faint">none</span>'}
            ${can ? `<button class="ghost sm" data-g-add="${esc(g.id)}" ${o.busy ? "disabled" : ""}>${icon("plus", "xs")} Subgroup</button>` : ""}</div>
        </div>
        ${can ? `<div class="acc-add grp-danger">${o.arm === g.id
          ? `<button class="sm acc-confirm" data-g-del="${esc(g.id)}">Delete ${esc(g.name || "the group")}${own.length ? `, ${own.length} ${esc(own.length === 1 ? o.one : o.what)} without a group` : ""}</button> <button class="ghost sm" data-g-arm="">Keep</button>`
          : `<button class="ghost sm" data-g-arm="${esc(g.id)}">${icon("trash", "xs")} Delete group</button>`}
          <span class="faint">Subgroups move up one level. Nothing is saved until you press Save.</span></div>` : ""}</div>
        <div class="card pad0 scroll" style="margin-top:14px"><div class="title" style="padding:12px 14px 0"><h2>Members</h2><span class="faint">${own.length}${inSub ? ` here · ${inSub} in subgroups` : ""}</span></div>
        ${can && others.length ? `<div class="acc-add" style="padding:0 14px"><select data-g-join="${esc(g.id)}" aria-label="Add a member">
            <option value="">Add ${esc(/^[aeiou]/i.test(o.one) ? "an" : "a")} ${esc(o.one)}…</option>${others.map((m) => `<option value="${esc(m.id)}">${esc(m.name)}${(o.assign || {})[m.id] ? ` (now in ${esc(path(gs, o.assign[m.id]))})` : ""}</option>`).join("")}</select></div>` : ""}
        ${own.length ? `<table class="tbl acc-tbl"><tbody>${own.map((m) => `<tr><td class="acc-who">${name(m)}</td>
          <td class="num">${can ? `<button class="ghost sm" data-g-leave="${esc(m.id)}" title="Take out of ${esc(g.name)}" aria-label="Take ${esc(m.name)} out of the group">${icon("stop", "xs")} Remove</button>` : ""}</td></tr>`).join("")}</tbody></table>`
          : `<div class="faint" style="padding:4px 14px 14px">No ${esc(o.what)} directly in this group.</div>`}</div>`;
    }
    return `<div class="grp-view">${tree}<div class="grp-main">${main}</div></div>`;
  }

  /* apply a data-g-* event to the page's pending state. st: {groups, assign}; ui: {sel, arm} (mutated).
     Returns "render" when the page must re-render, "quiet" when the state changed while typing, "" when not ours. */
  function handle(e, st, ui) {
    const t = e.target;
    if (e.type === "input") {
      if (t.dataset.gName === undefined) return "";
      const g = st.groups.find((x) => x.id === t.dataset.gName); if (g) g.name = t.value;
      const lab = document.querySelector(`.grp-item[data-g-sel="${CSS.escape(t.dataset.gName)}"] .grp-label`); // the tree follows while typing
      if (lab) { lab.textContent = t.value || "(unnamed)"; }
      return "quiet";
    }
    if (e.type === "change") {
      if (t.dataset.gName !== undefined) return "render";
      if (t.dataset.gParent !== undefined) {
        const id = t.dataset.gParent, p = t.value;
        if (p && desc(st.groups, id).includes(p)) return "render"; // never under its own subtree
        const g = st.groups.find((x) => x.id === id); if (g) g.parent = p;
        return "render";
      }
      if (t.dataset.gJoin !== undefined && t.value) { st.assign[t.value] = t.dataset.gJoin; return "render"; }
      if (t.dataset.gMove !== undefined && t.value) { st.assign[t.dataset.gMove] = t.value; return "render"; }
      return "";
    }
    if (e.type === "keydown") { // the tree is keyboard friendly: Enter / Space selects
      const it = t.closest(".grp-item[data-g-sel]");
      if (!it || !["Enter", " "].includes(e.key)) return "";
      e.preventDefault(); ui.sel = it.dataset.gSel; ui.arm = ""; return "render";
    }
    const b = t.closest("[data-g-sel],[data-g-add],[data-g-addroot],[data-g-del],[data-g-arm],[data-g-leave]");
    if (!b || t.closest("select,input")) return "";
    e.preventDefault();
    const add = (parent) => { const id = genId(st.groups); st.groups.push({ id, name: "", parent }); ui.sel = id; ui.arm = ""; ui.focus = "g-name"; };
    if (b.dataset.gAdd !== undefined) { add(b.dataset.gAdd || ""); return "render"; }
    if (b.dataset.gAddroot !== undefined) { add(""); return "render"; }
    if (b.dataset.gArm !== undefined) { ui.arm = b.dataset.gArm; return "render"; }
    if (b.dataset.gDel !== undefined) {
      const id = b.dataset.gDel, parent = (st.groups.find((g) => g.id === id) || {}).parent || "";
      st.groups = st.groups.filter((g) => g.id !== id).map((g) => (g.parent === id ? { ...g, parent } : g));
      for (const k of Object.keys(st.assign)) if (st.assign[k] === id) st.assign[k] = "";
      ui.sel = parent; ui.arm = "";
      return "render";
    }
    if (b.dataset.gLeave !== undefined) { st.assign[b.dataset.gLeave] = ""; return "render"; }
    if (b.dataset.gSel !== undefined) { ui.sel = b.dataset.gSel; ui.arm = ""; return "render"; }
    return "";
  }
  /* after a render: put the caret in the new group's name field */
  function focus(ui) {
    if (!ui.focus) return;
    const el = document.getElementById(ui.focus); ui.focus = "";
    if (el) { el.focus(); el.select && el.select(); }
  }
  window.ICCG = { rows, counts, genId, path, options, view, handle, focus, desc };
})();
