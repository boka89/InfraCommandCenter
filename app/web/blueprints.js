/* Infra Command Center — Design › Blueprints. SPDX-License-Identifier: Apache-2.0
 * The standards and templates new sites, servers and apps are built from: text files in one folder of the config
 * repository (/papi/blueprints). Readable view, file view, history; administrators edit, saving commits to Git. */
"use strict";
(() => {
  const B = { list: null, err: null, f: {}, loading: {}, edit: null, raw: false, last: "" };
  const enc = encodeURIComponent;
  const href = (p) => `#/blueprints?f=${enc(p).replace(/%2F/g, "/")}`;
  const again = () => { if (current === "blueprints") render(); };
  const canEdit = () => !!(S.me && S.me.role === "admin");

  async function loadList() {
    if (B.loading.list) return;
    B.loading.list = true;
    try { B.list = await papi("GET", "/blueprints"); B.err = null; } catch (e) { B.err = e.message; }
    B.loading.list = false; again();
  }
  async function loadFile(p) {
    if (B.loading[p]) return;
    B.loading[p] = true;
    try { B.f[p] = await papi("GET", `/blueprints/file?path=${enc(p)}`); } catch (e) { B.f[p] = { err: e.message }; }
    B.loading[p] = false; again();
  }

  /* ---------- YAML as a page ---------- */
  const isObj = (v) => v && typeof v === "object" && !Array.isArray(v);
  const flat = (v) => (v === null || v === undefined || v === "" ? '<span class="faint">—</span>'
    : Array.isArray(v) ? (v.length ? v.map(flat).join(", ") : '<span class="faint">none</span>')
    : isObj(v) ? Object.entries(v).map(([k, x]) => `<span class="faint">${esc(k)}</span> ${flat(x)}`).join(" · ")
    : v === true ? "yes" : v === false ? "no" : esc(String(v)));
  const table = (rows) => {
    const cols = [...new Set(rows.flatMap((r) => Object.keys(r)))];
    return `<div class="scroll"><table class="tbl bp-t"><thead><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${cols.map((c) => `<td>${c in r ? flat(r[c]) : ""}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  };
  function readable(v, depth = 0) {
    if (Array.isArray(v)) return v.length && v.every(isObj) ? table(v) : v.length ? `<ul class="bp-ul">${v.map((x) => `<li>${flat(x)}</li>`).join("")}</ul>` : '<p class="faint">none</p>';
    if (!isObj(v)) return `<p>${flat(v)}</p>`;
    const big = (x) => (Array.isArray(x) && x.some((y) => isObj(y) || String(y).length > 40)) || (isObj(x) && depth < 1);
    const small = Object.entries(v).filter(([, x]) => !big(x)), rest = Object.entries(v).filter(([, x]) => big(x));
    return (small.length ? `<dl class="kv bp-kv">${small.map(([k, x]) => `<dt>${esc(k)}</dt><dd>${flat(x)}</dd>`).join("")}</dl>` : "") +
      rest.map(([k, x]) => `<h3>${esc(k)}</h3>${readable(x, depth + 1)}`).join("");
  }

  /* ---------- page ---------- */
  const side = (files, cur) => {
    const groups = [...new Set(files.map((f) => f.group))];
    return `<nav class="dside bp-side" aria-label="Blueprint files"><ul>${groups.map((g) => `<li class="grp"><span class="lbl">${esc(g)}</span><ul class="dnav-l1">${files.filter((f) => f.group === g).map((f) => {
      const short = g.startsWith("Template: ") ? f.path.split("/").slice(2).join("/") : f.path.split("/").slice(f.path.includes("/") ? 1 : 0).join("/");
      return `<li><a href="${href(f.path)}" class="${f.path === cur ? "on" : ""}" title="${esc(f.desc || f.path)}">${esc(short).replace(/\//g, "/<wbr>")}</a></li>`; }).join("")}</ul></li>`).join("")}</ul></nav>`;
  };
  const note = (f) => (!f.editable ? "Scripts are shown here but only changed in Git."
    : f.template ? "This is a template: {{ … }} and [[name]] are filled in when something is built, so the YAML syntax is not checked on save." : "");

  function fileView(p) {
    const f = B.f[p];
    if (!f) { loadFile(p); return '<div class="card"><span class="faint">loading…</span></div>'; }
    if (f.err) return `<div class="card"><span class="bad-text">${esc(f.err)}</span></div>`;
    const e = B.edit, md_ = /\.md$/i.test(p), nice = md_ || f.data !== null;
    if (e) return `<div class="card deditor"><div class="title"><h2>Edit <span class="mono">${esc(p)}</span></h2><span class="sp"></span><button class="ghost sm" data-bp="close" ${e.busy ? "disabled" : ""}>Close the editor</button></div>
      ${e.error ? `<div class="dnote bad" role="alert">${esc(e.error)}</div>` : ""}
      <textarea id="bp-text" spellcheck="false" aria-label="Text of ${esc(p)}" ${e.busy ? "disabled" : ""}>${esc(e.text)}</textarea>
      <div class="faint bp-note">${esc(note(f))} Save commits to Git as you. Nothing that is already built changes.</div></div>`;
    const raw = B.raw || !nice;
    return `<div class="card"><div class="title bp-head"><h2 class="mono">${esc(p)}</h2><span class="sp"></span>
        ${nice ? `<button class="ghost sm" data-bp="raw">${raw ? "Readable view" : "Show file"}</button>` : ""}
        ${f.url ? `<a class="ghost sm" href="${esc(f.url)}" target="_blank" rel="noopener">Git${icon("external", "xs")}</a>` : ""}
        ${canEdit() && f.editable ? '<button class="primary sm" data-bp="edit">Edit</button>' : ""}</div>
      ${f.error ? `<div class="dnote bad">${esc(f.error)}</div>` : ""}
      ${f.desc && !md_ && !raw ? `<p class="muted">${esc(f.desc)}</p>` : ""}
      ${raw ? `<pre class="bp-pre" tabindex="0">${esc(f.text)}</pre>${note(f) ? `<div class="faint bp-note">${esc(note(f))}</div>` : ""}` : `<div class="bp-read">${md_ ? mdBlock(f.text) : readable(f.data)}</div>`}</div>
      <div class="card" style="margin-top:14px"><div class="title"><h2>History</h2></div>${histList(f.history)}</div>`;
  }

  window.blueprintsPage = (params = {}) => {
    const intro = "The standards new sites, servers and apps are built from. What already exists is not changed by them.";
    if (!B.list) { if (!B.err) loadList(); return hero("Blueprints", intro, []) + `<div class="card">${B.err ? `<span class="bad-text">${esc(B.err)}</span>` : '<span class="faint">loading…</span>'}</div>`; }
    const files = B.list.files;
    if (!files.length) return hero("Blueprints", intro, []) + `<div class="card"><div class="empty">No blueprints yet. Add YAML or Markdown files to <span class="mono">${esc(B.list.path)}/</span> in the configuration repository.</div></div>`;
    const cur = params.f || files[0].path;
    if (B.edit && B.edit.path !== cur) B.edit = null;
    if (B.last !== cur) { B.last = cur; B.raw = false; }
    const ai = S.me && S.me.ai && (ICC().features || {}).hermes;
    return hero("Blueprints", `${intro} Files in ${B.list.url ? `<a href="${esc(B.list.url)}" target="_blank" rel="noopener" class="mono">${esc(B.list.path)}</a>` : `<span class="mono">${esc(B.list.path)}</span>`}.`,
      [[files.length, "files"], [new Set(files.filter((f) => f.group.startsWith("Template: ")).map((f) => f.group)).size, "templates"]]) +
      (ai ? `<div class="banner hint">${icon("hermes")}<span>To build something from a blueprint or add a new one, ask ${esc(AGENT())} in <a href="#/hermes">chat</a>.</span></div>` : "") +
      `<div class="dlayout">${side(files, cur)}<div class="bp-main">${fileView(cur)}</div></div>`;
  };

  /* ---------- events ---------- */
  document.addEventListener("input", (e) => { if (e.target.id === "bp-text" && B.edit) B.edit.text = e.target.value; });
  document.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-bp]"); if (!b) return;
    e.preventDefault(); e.stopPropagation();
    const p = B.last, act = b.dataset.bp;
    if (act === "raw") { B.raw = !B.raw; return render(); }
    if (act === "close") { if (B.edit && B.edit.text !== B.edit.orig && !confirm("Discard your changes?")) return; B.edit = null; return render(); }
    if (act === "edit") {
      b.disabled = true; delete B.f[p]; await loadFile(p); // start from the newest version
      const f = B.f[p]; if (B.last !== p || !f || f.err) return;
      B.edit = { path: p, text: f.text, orig: f.text, sha: f.sha, busy: false, error: "" }; render(); $("#bp-text")?.focus();
    }
  });
  async function save() {
    const e = B.edit; if (!e || e.busy) return "";
    e.busy = true; e.error = ""; again();
    try {
      await papi("POST", "/blueprints/file", { path: e.path, text: e.text, sha: e.sha });
      B.edit = null; delete B.f[e.path]; B.list = null; S.cfg = null;
    } catch (ex) { e.busy = false; e.error = ex.message; }
    again();
    return e.error;
  }
  ICCEdit.register({ on: (name) => name === "blueprints" && !!B.edit, editable: () => !!B.edit, dirty: () => !!(B.edit && B.edit.text !== B.edit.orig),
    save, busy: () => !!(B.edit && B.edit.busy), discard: () => { B.edit = null; } });
  // coming back to the page shows what is in Git now
  window.addEventListener("hashchange", () => { if (current !== "blueprints" && !B.edit) { B.list = null; B.f = {}; } });
})();
