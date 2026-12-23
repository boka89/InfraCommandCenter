/* Policy pages (menu Policy): Endpoints, Network devices, RADIUS rules/NAS clients/Logins (radius.js), the certificate
   authority (root, intermediate, CRL, signing templates) and every issued certificate with issuing from a CSR on top.
   Certificates are signed by step-ca; ICC keeps one record per certificate in the config repository (pki/certs/),
   so every issue and revocation is a commit and a changelog line. The RADIUS tab on inventory devices
   (window.ICCPki.itemTab) issues and revokes that device's certificates.
   SPDX-License-Identifier: Apache-2.0 */
(() => {
  const P = (S.pki = { data: null, err: "", loading: false, busy: "", arm: "", reason: "unspecified", note: "", q: "", st: "all",
    form: { mode: "csr", csr: "", dns: "", pw: "", days: "", device: "", template: "" }, tmpl: null });
  const enabled = () => !!(ICC().features || {}).pki;
  const rerender = () => { if (POLICY_ROUTES.includes(current) || current === "item") render(); };
  const day = (iso) => (iso ? String(iso).slice(0, 10) : "—");
  const short = (s) => (s && s.length > 16 ? `${s.slice(0, 8)}…${s.slice(-6)}` : s || "");
  const ST = { active: ["ok", "active"], revoked: ["bad", "revoked"], expired: ["idle", "expired"] };
  const stPill = (c) => { const [k, l] = ST[c.state] || ["idle", c.state]; return `<span class="pill ${k}">${l}</span>`; };
  const soon = (c) => c.state === "active" && Date.parse(c.notAfter) - Date.now() < 30 * 864e5;

  async function load() {
    if (P.loading || !enabled()) return; P.loading = true;
    try { P.data = await papi("GET", "/pki"); P.err = ""; } catch (e) { P.err = e.message; }
    P.loading = false; rerender();
  }
  function download(name, data, type) {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([data], { type })); a.download = name;
    document.body.appendChild(a); a.click(); setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
  }
  async function issue(device) {
    const f = P.form; P.busy = "issue"; P.err = ""; P.note = ""; rerender();
    const body = { device, mode: f.mode, days: +f.days || undefined, template: f.template || "" };
    if (f.mode === "csr") body.csr = f.csr; else { body.password = f.pw; body.dns = f.dns.split(/[\s,]+/).filter(Boolean); }
    try {
      const r = await papi("POST", "/pki/issue", body);
      if (r.p12) download(`${device || r.cert.subject}-${r.cert.serial.slice(0, 8)}.p12`, Uint8Array.from(atob(r.p12), (ch) => ch.charCodeAt(0)), "application/x-pkcs12");
      else download(`${device || r.cert.subject}-${r.cert.serial.slice(0, 8)}.crt`, r.pem, "application/x-pem-file");
      P.note = `Issued ${r.cert.subject}, valid until ${day(r.cert.notAfter)}. ${r.p12 ? "The PKCS#12 file (key + certificate + chain) was downloaded; ICC does not keep the key." : "The certificate was downloaded."}`;
      P.form = { mode: f.mode, csr: "", dns: "", pw: "", days: "", device: "", template: f.template };
      await load();
    } catch (e) { P.err = e.message; }
    P.busy = ""; rerender();
  }
  async function revoke(serial) {
    P.busy = "revoke"; P.err = ""; P.note = ""; rerender();
    try { const r = await papi("POST", "/pki/revoke", { serial, reason: P.reason, confirm: true }); P.note = `Revoked ${r.subject} (${r.reason}). RADIUS rejects it once it has the new CRL.`; P.arm = ""; await load(); }
    catch (e) { P.err = e.message; }
    P.busy = ""; rerender();
  }
  async function saveTemplates() {
    P.busy = "templates"; P.err = ""; P.note = ""; rerender();
    try { P.data = Object.assign(P.data, { templates: await papi("POST", "/pki/templates", { value: P.tmpl }) }); P.tmpl = null; P.note = "Signing templates saved."; }
    catch (e) { P.err = e.message; }
    P.busy = ""; rerender();
    return P.err;
  }
  const tmplRows = () => [...P.data.templates.preset.map((t) => ({ ...t, preset: true })), ...P.data.templates.custom];
  const tmplNorm = (l) => JSON.stringify((l || []).map((t) => ({ id: t.id, name: t.name || "", days: String(t.days ?? ""), cn: t.cn || "", sans: t.sans || [] })));
  const tmplDirty = () => !!(P.tmpl && P.data && tmplNorm(P.tmpl) !== tmplNorm(tmplRows()));

  const revokeCell = (c) => {
    if (c.state !== "active" || !P.data.canManage) return c.state === "revoked" ? `<span class="faint">${esc(day(c.revokedAt))} · ${esc(c.reason || "")}</span>` : "";
    if (P.arm !== c.serial) return `<button class="ghost sm" data-pki-arm="${esc(c.serial)}" ${P.busy ? "disabled" : ""}>Revoke</button>`;
    return `<select data-pki-reason>${P.data.reasons.map((r) => `<option ${r === P.reason ? "selected" : ""}>${esc(r)}</option>`).join("")}</select>
      <button class="sm acc-confirm" data-pki-go="${esc(c.serial)}" ${P.busy ? "disabled" : ""}>${P.busy === "revoke" ? "Revoking…" : "Confirm revoke"}</button>
      <button class="ghost sm" data-pki-cancel="1">Keep</button>`;
  };
  const certTable = (rows, withDevice) => `<table class="tbl acc-tbl"><thead><tr>${withDevice ? "<th>Device</th>" : ""}<th>Subject</th><th>Serial</th><th>Expires</th><th>Status</th><th>Issued</th><th></th></tr></thead><tbody>
    ${rows.map((c) => `<tr>${withDevice ? `<td>${c.device ? `<a href="#/item?id=${encodeURIComponent(c.device)}&t=radius">${esc(c.device)}</a>` : '<span class="faint">—</span>'}</td>` : ""}
      <td class="acc-who"><b title="${esc(c.subject)}">${esc(c.subject)}</b><div class="sub mono">${esc((c.sans || []).join(", "))}</div></td>
      <td class="mono" title="${esc(c.serial)}">${esc(short(c.serial))}</td>
      <td>${esc(day(c.notAfter))}${soon(c) ? ' <span class="pill warn">soon</span>' : ""}</td><td>${stPill(c)}</td>
      <td class="faint">${esc(day(c.issuedAt))} · ${esc(c.issuedVia)} · ${esc(c.issuedBy)}</td><td class="num">${revokeCell(c)}</td></tr>`).join("")
      || `<tr><td colspan="${withDevice ? 7 : 6}" class="faint">No certificates yet.</td></tr>`}</tbody></table>`;
  const msgs = () => `${P.err ? `<div class="acc-err">${esc(P.err)}</div>` : ""}${P.note ? `<div class="card pki-note">${esc(P.note)}</div>` : ""}`;

  function caCard(title, c) {
    if (!c) return `<div class="card"><div class="title"><h2>${title}</h2><span class="pill idle">not available</span></div><div class="empty">The CA has not answered yet.</div></div>`;
    const left = Math.round((Date.parse(c.notAfter) - Date.now()) / 864e5);
    return `<div class="card"><div class="title"><h2>${title}</h2><span class="pill ${left < 90 ? "warn" : "ok"}">${left} days left</span></div>
      <dl class="kv"><dt>Subject</dt><dd>${esc(c.subject)}</dd><dt>Issuer</dt><dd>${esc(c.issuer)}</dd><dt>Valid</dt><dd>${esc(day(c.notBefore))} to ${esc(day(c.notAfter))}</dd>
      <dt>Key</dt><dd>${esc(c.keyType)}</dd><dt>Serial</dt><dd class="mono">${esc(c.serial)}</dd><dt>SHA-256</dt><dd class="mono acc-fp">${esc(c.fingerprint)}</dd></dl></div>`;
  }
  function caView(d) {
    const crl = d.ca.crl, u = d.publicUrls;
    return `<div class="acc-cols">${caCard("Root CA", d.ca.root)}${caCard("Intermediate CA", d.ca.intermediate)}</div>
      <div class="card" style="margin-top:14px"><div class="title"><h2>Certificate revocation list</h2>${crl ? (crl.stale ? '<span class="pill bad">expired</span>' : '<span class="pill ok">current</span>') : '<span class="pill idle">none yet</span>'}</div>
        ${crl ? `<dl class="kv"><dt>Published</dt><dd>${esc(fmtDT(Date.parse(crl.thisUpdate)))}</dd><dt>Next update</dt><dd>${esc(fmtDT(Date.parse(crl.nextUpdate)))}</dd><dt>Revoked</dt><dd>${crl.revoked}</dd></dl>` : ""}
        <p class="muted acc-note">Public, no sign-in: <a href="/pki/intermediate.crl">${esc(u["intermediate.crl"])}</a> · <a href="/pki/intermediate.crt">intermediate.crt</a> · <a href="/pki/root.crt">root.crt</a>. These URLs are in every certificate; RADIUS and clients fetch the CRL from there.</p>
        ${Object.entries(d.ca.errors || {}).map(([k, v]) => `<div class="acc-err">${k === "crl" ? "CRL" : "CA"}: ${esc(v)}</div>`).join("")}</div>
      ${templatesCard(d)}`;
  }
  /* signing templates: predefined (read-only) plus custom ones in cert-templates.yaml */
  function templatesCard(d) {
    // administrators edit the templates in place; the page's Save (bottom right) stores them
    if (d.canManage && !P.tmpl) P.tmpl = tmplRows();
    const editing = d.canManage;
    const list = editing ? P.tmpl : [...d.templates.preset, ...d.templates.custom];
    const row = (t, i) => editing
      ? `<tr><td><input data-tp-name="${i}" value="${esc(t.name)}" placeholder="Name"><div class="sub mono">${esc(t.id)}</div></td>
          <td><input data-tp-days="${i}" inputmode="numeric" value="${esc(t.days)}" style="max-width:90px" title="validity in days"> days</td>
          <td><input data-tp-cn="${i}" value="${esc(t.cn || "")}" placeholder="CN if the CSR has none"></td>
          <td><input data-tp-sans="${i}" value="${esc((t.sans || []).join(", "))}" placeholder="dns:host, uri:…"></td>
          <td class="num"><button class="ghost sm" data-tp-dup="${i}" title="Duplicate this template">Duplicate</button>
            <button class="ghost sm" data-tp-del="${i}" title="Remove this template">✕</button></td></tr>`
      : `<tr><td><b>${esc(t.name)}</b><div class="sub mono">${esc(t.id)}</div></td><td>${t.days} days</td>
          <td class="mono">${esc(t.cn || "—")}</td><td class="mono sub">${esc((t.sans || []).join(", ") || "—")}</td><td></td></tr>`;
    return `<div class="card" style="margin-top:14px"><div class="title"><h2>Signing templates</h2><span class="faint">cert-templates.yaml</span></div>
      <table class="tbl acc-tbl"><thead><tr><th>Template</th><th>Valid</th><th>CN fallback</th><th>SANs</th><th></th></tr></thead><tbody>
      ${list.map(row).join("") || '<tr><td colspan="5" class="faint">No templates.</td></tr>'}</tbody></table>
      ${d.canManage ? `<div class="acc-add"><button class="ghost sm" data-tp-add="1">Add a template</button></div>
      <p class="muted acc-note">A template pre-fills issuing (Policy › Certificates and the device RADIUS tab): validity, an optional common name for CSRs without one, and extra SANs. Device, server and user certificate templates exist out of the box; until the first save they are built in, after it everything lives in <span class="mono">cert-templates.yaml</span>. Duplicate a template to derive one (e.g. a 90-day device certificate).</p>` : ""}</div>`;
  }
  /* issue from a CSR: optionally tied to an inventory device or endpoint (adds urn:icc:device:<id>) */
  function csrCard(d) {
    const f = P.form;
    const can = d.canManage && d.configured;
    if (!can) return "";
    const devs = Object.entries(d.devices || {});
    const tmplOpts = [`<option value="">No template</option>`,
      ...d.templates.preset.map((t) => `<option value="${esc(t.id)}" ${f.template === t.id ? "selected" : ""}>${esc(t.name)} (predefined)</option>`),
      ...d.templates.custom.map((t) => `<option value="${esc(t.id)}" ${f.template === t.id ? "selected" : ""}>${esc(t.name)}</option>`)];
    return `<div class="card" style="margin-bottom:14px"><div class="title"><h2>Issue a certificate from a CSR</h2></div>
      <form class="pki-form" data-pki-form="">
        <textarea id="pki-csr" class="mono" rows="7" placeholder="-----BEGIN CERTIFICATE REQUEST-----">${esc(f.csr)}</textarea>
        <div class="acc-add">
          <input id="pki-device" list="pki-devs" placeholder="Inventory device or endpoint (optional)" value="${esc(f.device)}" style="max-width:260px">
          <datalist id="pki-devs">${devs.map(([id, v]) => `<option value="${esc(id)}">${esc(v.name)}</option>`).join("")}</datalist>
          <select id="pki-template">${tmplOpts.join("")}</select>
          <input id="pki-days" inputmode="numeric" placeholder="Valid for ${d.certDays} days" value="${esc(f.days)}" style="max-width:170px">
          <button class="primary sm" type="submit" ${P.busy ? "disabled" : ""}>${P.busy === "issue" ? "Issuing…" : "Sign the CSR"}</button></div>
        <div class="faint acc-hint">Without a device the certificate carries only the CSR's names (and the template's); with one it is also bound to <span class="mono">urn:icc:device:&lt;id&gt;</span> so RADIUS recognises it.</div>
      </form></div>`;
  }
  function certsView(d) {
    const q = P.q.toLowerCase();
    const rows = d.certs.filter((c) => (P.st === "all" || c.state === P.st || (P.st === "soon" && soon(c))) && (!q || [c.device, c.subject, c.serial, ...(c.sans || [])].join(" ").toLowerCase().includes(q)));
    return csrCard(d) + `<div class="filters"><input type="search" id="pki-q" placeholder="Device, subject, serial…" value="${esc(P.q)}">
      <select id="pki-st">${[["all", "All"], ["active", "Active"], ["soon", "Expiring in 30 days"], ["revoked", "Revoked"], ["expired", "Expired"]].map(([v, l]) => `<option value="${v}" ${P.st === v ? "selected" : ""}>${l}</option>`).join("")}</select>
      <span class="sp"></span><span class="faint">${rows.length} of ${d.certs.length} · records in <span class="mono">${esc(d.dir)}</span></span></div>
      <div class="card">${certTable(rows, true)}</div>`;
  }

  /* one Policy page body; the tabs bar comes from the menu group in app.js */
  const TITLE = { rules: "RADIUS policy", nas: "Network devices", log: "RADIUS Logs", ca: "Certificate authority", certs: "Certificates" };
  function policyBody(v) {
    if (!enabled()) return hero(TITLE[v] || "Policy", "RADIUS policies and the certificate authority for EAP-TLS.", []) +
      `<div class="card"><div class="empty">The certificate authority is not enabled. Create it with <span class="mono">scripts/icc_pki_init.sh</span> and set <span class="mono">pki.enabled</span> in the Helm values (docs/radius-pki.md).</div></div>`;
    if (!P.data) { load(); return hero(TITLE[v] || "Policy", "", []) + `<div class="card"><div class="empty">${P.err ? esc(P.err) : "Loading…"}</div></div>`; }
    const d = P.data, n = (s) => d.certs.filter((c) => c.state === s).length;
    return hero(TITLE[v] || "Policy", "Network access: RADIUS policy sets for EAP-TLS, MAB and iPSK (who may log in, on which VLAN, with which PSK), the certificate authority, every device certificate and the revocation list.",
      [[n("active"), "valid certificates"], [d.certs.filter(soon).length, "certificates expire in 30 days"], [n("revoked"), "revoked certificates"]]) +
      (d.configured ? "" : '<div class="acc-err">The CA is reachable but ICC has no provisioner key: certificates cannot be issued or revoked (pki.provisionerSecret).</div>') +
      (d.canManage ? "" : '<div class="card pki-note">You can view certificates; issuing and revoking is limited to PKI administrators.</div>') +
      msgs() + (v === "certs" ? certsView(d) : v === "ca" ? caView(d) : window.ICCRadius.view(v));
  }
  window.policyPage = policyBody; // app.js's menu-group wrapper calls this for #/rules … #/certs
  PAGES.policy = () => { location.replace("#/endpoints"); return ""; }; // older links to #/policy

  /* RADIUS tab on an inventory device */
  function itemTab(it) {
    if (!P.data) { load(); return `<div class="card"><div class="empty">${P.err ? esc(P.err) : "Loading…"}</div></div>`; }
    const d = P.data, rows = d.certs.filter((c) => c.device === it.id), f = P.form;
    const can = d.canManage && d.configured;
    const form = !can ? `<div class="empty">${d.configured ? "Only PKI administrators can issue certificates." : "The CA has no provisioner key configured."}</div>` :
      `<form data-pki-form="${esc(it.id)}" class="pki-form">
        <div class="seg"><a href="#" class="btn-seg ${f.mode === "csr" ? "on" : ""}" data-pki-mode="csr">Sign a CSR</a><a href="#" class="btn-seg ${f.mode === "keygen" ? "on" : ""}" data-pki-mode="keygen">Generate key + certificate</a></div>
        ${f.mode === "csr"
          ? `<textarea id="pki-csr" class="mono" rows="7" placeholder="-----BEGIN CERTIFICATE REQUEST-----">${esc(f.csr)}</textarea>
             <div class="acc-add"><select id="pki-template"><option value="">No template</option>${
               [...d.templates.preset, ...d.templates.custom].map((t) => `<option value="${esc(t.id)}" ${f.template === t.id ? "selected" : ""}>${esc(t.name)}</option>`).join("")}</select>
               <input id="pki-days" inputmode="numeric" placeholder="Valid for ${d.certDays} days" value="${esc(f.days)}" style="max-width:180px"></div>
             <div class="faint acc-hint">The certificate gets the CSR's names plus <span class="mono">urn:icc:device:${esc(it.id)}</span>, which ties it to this device; a template adds validity and SANs.</div>`
          : `<div class="acc-add"><input id="pki-dns" placeholder="DNS names (optional), e.g. ${esc(it.id)}.corp.lan" value="${esc(f.dns)}">
               ${ICCSecret.input({ key: "p12pw", attrs: 'id="pki-pw"', value: f.pw, placeholder: "Password for the .p12 file (8+ characters)" })}</div>
             <div class="faint acc-hint">For devices that cannot make their own key (printers, cameras). The key is created here, packed into a password-protected .p12 file for download and not kept by ICC.</div>`}
        <div class="acc-add"><button class="primary sm" type="submit" ${P.busy ? "disabled" : ""}>${P.busy === "issue" ? "Issuing…" : "Issue certificate"}</button></div></form>`;
    return msgs() + `<div class="card"><div class="title"><h2>Certificates</h2><a href="#/certs">All certificates</a></div>${certTable(rows, false)}</div>
      <div class="card" style="margin-top:14px"><div class="title"><h2>Issue a machine certificate</h2></div>${form}</div>
      ${window.ICCRadius.itemCards(it)}`;
  }

  document.addEventListener("click", (e) => {
    if (!POLICY_ROUTES.includes(current) && current !== "item") return;
    const mode = e.target.closest("[data-pki-mode]"); if (mode) { e.preventDefault(); P.form.mode = mode.dataset.pkiMode; return rerender(); }
    const arm = e.target.closest("[data-pki-arm]"); if (arm) { e.preventDefault(); P.arm = arm.dataset.pkiArm; P.reason = "unspecified"; return rerender(); }
    if (e.target.closest("[data-pki-cancel]")) { e.preventDefault(); P.arm = ""; return rerender(); }
    const go = e.target.closest("[data-pki-go]"); if (go) { e.preventDefault(); return revoke(go.dataset.pkiGo); }
    if (e.target.closest("[data-tp-add]")) { P.tmpl.push({ id: `tmpl-${P.tmpl.length + 1}`, name: "", days: 365, cn: "", sans: [] }); return rerender(); }
    const tdup = e.target.closest("[data-tp-dup]"); if (tdup) {
      const i = +tdup.dataset.tpDup, t = P.tmpl[i];
      P.tmpl.splice(i + 1, 0, { ...t, id: ICCG.genId(P.tmpl.map((x) => ({ id: x.id }))) });
      return rerender();
    }
    const tdel = e.target.closest("[data-tp-del]"); if (tdel) { P.tmpl.splice(+tdel.dataset.tpDel, 1); return rerender(); }
  });
  document.addEventListener("input", (e) => {
    const m = { "pki-csr": "csr", "pki-dns": "dns", "pki-pw": "pw", "pki-days": "days", "pki-device": "device" }[e.target.id]; if (m) P.form[m] = e.target.value;
    if (!P.tmpl) return;
    if (e.target.dataset.tpName !== undefined) P.tmpl[+e.target.dataset.tpName].name = e.target.value;
    if (e.target.dataset.tpDays !== undefined) P.tmpl[+e.target.dataset.tpDays].days = e.target.value.replace(/[^0-9]/g, "");
    if (e.target.dataset.tpCn !== undefined) P.tmpl[+e.target.dataset.tpCn].cn = e.target.value;
    if (e.target.dataset.tpSans !== undefined) P.tmpl[+e.target.dataset.tpSans].sans = e.target.value.split(/[\s,]+/).filter(Boolean);
    if (e.target.id === "pki-q") { P.q = e.target.value; render(true); const q = $("#pki-q"); if (q && document.activeElement !== q) { q.focus(); q.setSelectionRange(q.value.length, q.value.length); } }
  });
  document.addEventListener("change", (e) => {
    if (e.target.id === "pki-st") { P.st = e.target.value; rerender(); }
    if (e.target.id === "pki-template") P.form.template = e.target.value;
    if (e.target.matches("[data-pki-reason]")) P.reason = e.target.value;
  });
  document.addEventListener("submit", (e) => {
    const f = e.target.closest("[data-pki-form]");
    if (!f) return; e.preventDefault();
    return issue(f.dataset.pkiForm || P.form.device || "");
  });
  window.addEventListener("hashchange", () => { P.err = ""; P.note = ""; P.arm = ""; if ((POLICY_ROUTES.some((r) => location.hash.startsWith(`#/${r}`)) || /^#\/item/.test(location.hash)) && enabled()) load(); });
  /* Certificate authority page: the signing templates are its only editable part; one Save, bottom right (app.js) */
  ICCEdit.register({ on: (name) => name === "ca", editable: () => !!(P.data && P.data.canManage && enabled()), dirty: tmplDirty, save: saveTemplates,
    busy: () => P.busy === "templates", discard: () => { P.tmpl = null; P.err = ""; } });
  window.ICCPki = { load, itemTab, enabled };
})();
