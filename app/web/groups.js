/* Shared group-tree component for the Policy menu (Endpoints, Network devices): a free hierarchy the user shapes at
   will. A group tree is a flat list [{id, name, parent}] with parent references; the roots have no parent. Members
   belong to exactly one group; a parent counts its descendants' members too (ICCG.counts).
   The page owning the tree keeps the state in S and handles the data-g-* events; ICCG renders and mutates.
   Layout: the group name gets its own full-width line (nothing squeezed beside it), the parent selector sits below.
   SPDX-License-Identifier: Apache-2.0 */
(() => {
  const genId = (groups) => {
    let i = 1, taken = new Set(groups.map((g) => g.id));
    while (taken.has(`g${i}`)) i++;
    return `g${i}`;
  };
  const kids = (groups, parent) => groups.filter((g) => (g.parent || "") === (parent || ""));
  /* depth-ordered rows with nesting depth; orphans (parent deleted) become roots */
  function rows(groups) {
    const ids = new Set(groups.map((g) => g.id)), out = [];
    const walk = (parent, depth) => {
      for (const g of kids(groups, parent)) { out.push({ g, depth }); walk(g.id, depth + 1); }
    };
    walk("", 0);
    const done = new Set(out.map((r) => r.g.id));
    for (const g of groups) if (!done.has(g.id) && !ids.has(g.parent)) out.push({ g, depth: 0 }); // safety net
    return out;
  }
  /* group id -> count of members in the subtree (members: {id: groupId}, "" = unassigned) */
  function counts(groups, members) {
    const ch = {}; for (const g of groups) (ch[g.parent || ""] = ch[g.parent || ""] || []).push(g.id);
    const desc = (id) => { const out = [id]; for (const k of ch[id] || []) out.push(...desc(k)); return out; };
    const set = {}; for (const g of groups) set[g.id] = new Set(desc(g.id));
    const out = { "": 0 }; for (const g of groups) out[g.id] = 0;
    for (const [, gid] of Object.entries(members || {})) { if (set[gid]) out[gid]++; else out[""]++; }
    return out;
  }
  /* the tree card. opts: {what, sel, canManage, busy, groups, members, file} — mutates state via data-g-* events
     the owning page wires: click data-g-add / data-g-addroot / data-g-del / data-g-sel, input data-g-name,
     change data-g-parent, and its own Save button. */
  function tree(opts) {
    const gs = opts.groups || [], can = opts.canManage;
    const c = counts(gs, opts.members);
    const psel = (g) => `<div class="grp-parentrow"><label>under</label><select data-g-parent="${esc(g.id)}" title="Parent group">
        <option value="">(top level)</option>${gs.filter((x) => x.id !== g.id).map((x) => `<option value="${esc(x.id)}" ${g.parent === x.id ? "selected" : ""}>${esc(x.name)}</option>`).join("")}</select></div>`;
    const item = (r) => {
      const g = r.g, sel = opts.sel === g.id;
      return `<div class="grp-block${sel ? " grp-on" : ""}" data-g-sel="${esc(g.id)}" style="margin-left:${r.depth * 18}px">
        <div class="grp-row"><span class="grp-caret">${kids(gs, g.id).length ? "▸" : "·"}</span>
          ${can ? `<input class="grp-name" data-g-name="${esc(g.id)}" placeholder="Group name" value="${esc(g.name)}" title="Group name">`
                : `<b>${esc(g.name)}</b>`}
          <span class="faint">${c[g.id] || 0}</span>
          ${can ? `<button class="ghost sm" data-g-add="${esc(g.id)}" title="Add a subgroup">＋</button>
                   <button class="ghost sm" data-g-del="${esc(g.id)}" title="Delete the group (its members become unassigned)">✕</button>` : ""}
        </div>
        ${can ? psel(g) : ""}
      </div>`;
    };
    return `<div class="card grp-card"><div class="title"><h2>${esc(opts.title || "Groups")}</h2><span class="faint">${esc(opts.file || "")}</span></div>
      <div class="grp-tree">
        <div class="grp-block${opts.sel === "" ? " grp-on" : ""}" data-g-sel=""><div class="grp-row"><span class="grp-caret"></span><b>All ${esc(opts.what)}</b><span class="sp"></span><span class="faint">${Object.keys(opts.members || {}).length}</span></div></div>
        ${rows(gs).map(item).join("") || '<div class="faint" style="padding:6px 10px">No groups yet.</div>'}
      </div>
      ${can ? `<div class="acc-add" style="margin-top:10px"><button class="ghost sm" data-g-addroot="1" ${opts.busy ? "disabled" : ""}>Add a top-level group</button>
        <span class="sp"></span><button class="primary sm" data-g-save="1" ${opts.busy ? "disabled" : ""}>${opts.busy === "groups" ? "Saving…" : "Save groups"}</button></div>
      <p class="muted acc-note">Type the name, pick a parent to build any hierarchy, then save. Members keep their group when it is renamed; deleting it unassigns them.</p>` : ""}
      ${opts.hint ? `<p class="muted acc-note">${esc(opts.hint)}</p>` : ""}</div>`;
  }
  window.ICCG = { rows, counts, genId, tree };
})();
