/* Policy page (#/policy): RADIUS and PKI. Certificate authority (root, intermediate, CRL) and every issued certificate;
   the RADIUS tab on inventory devices (window.ICCPki.itemTab) issues and revokes that device's certificates.
   Certificates are signed by step-ca; ICC keeps one record per certificate in the config repository (pki/certs/),
   so every issue and revocation is a commit and a changelog line. RADIUS policies arrive in a later release.
   SPDX-License-Identifier: Apache-2.0 */
(() => {
  const P = (S.pki = { data: null, err: "", loading: false, busy: "", arm: "", reason: "unspecified", note: "", q: "", st: "all",
    form: { mode: "csr", csr: "", dns: "", pw: "", days: "" } });
  const enabled = () => !!(ICC().features || {}).pki;
  const rerender = () => { if (current === "policy" || current === "item") render(); };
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
    const body = { device, mode: f.mode, days: +f.days || undefined };
    if (f.mode === "csr") body.csr = f.csr; else { body.password = f.pw; body.dns = f.dns.split(/[\s,]+/).filter(Boolean); }
    try {
      const r = await papi("POST", "/pki/issue", body);
      if (r.p12) download(`${device}-${r.cert.serial.slice(0, 8)}.p12`, Uint8Array.from(atob(r.p12), (ch) => ch.charCodeAt(0)), "application/x-pkcs12");
      else download(`${device}-${r.cert.serial.slice(0, 8)}.crt`, r.pem, "application/x-pem-file");
      P.note = `Issued ${r.cert.subject}, valid until ${day(r.cert.notAfter)}. ${r.p12 ? "The PKCS#12 file (key + certificate + chain) was downloaded; ICC does not keep the key." : "The certificate was downloaded."}`;
      P.form = { mode: f.mode, csr: "", dns: "", pw: "", days: "" };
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

  const revokeCell = (c) => {
    if (c.state !== "active" || !P.data.canManage) return c.state === "revoked" ? `<span class="faint">${esc(day(c.revokedAt))} · ${esc(c.reason || "")}</span>` : "";
    if (P.arm !== c.serial) return `<button class="ghost sm" data-pki-arm="${esc(c.serial)}" ${P.busy ? "disabled" : ""}>Revoke</button>`;
    return `<select data-pki-reason>${P.data.reasons.map((r) => `<option ${r === P.reason ? "selected" : ""}>${esc(r)}</option>`).join("")}</select>
      <button class="sm acc-confirm" data-pki-go="${esc(c.serial)}" ${P.busy ? "disabled" : ""}>${P.busy === "revoke" ? "Revoking…" : "Confirm revoke"}</button>
      <button class="ghost sm" data-pki-cancel="1">Keep</button>`;
  };
  const certTable = (rows, withDevice) => `<table class="tbl acc-tbl"><thead><tr>${withDevice ? "<th>Device</th>" : ""}<th>Subject</th><th>Serial</th><th>Expires</th><th>Status</th><th>Issued</th><th></th></tr></thead><tbody>
    ${rows.map((c) => `<tr>${withDevice ? `<td><a href="#/item?id=${encodeURIComponent(c.device)}&t=radius">${esc(c.device)}</a></td>` : ""}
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
        ${Object.entries(d.ca.errors || {}).map(([k, v]) => `<div class="acc-err">${k === "crl" ? "CRL" : "CA"}: ${esc(v)}</div>`).join("")}</div>`;
  }
  function certsView(d) {
    const q = P.q.toLowerCase();
    const rows = d.certs.filter((c) => (P.st === "all" || c.state === P.st || (P.st === "soon" && soon(c))) && (!q || [c.device, c.subject, c.serial, ...(c.sans || [])].join(" ").toLowerCase().includes(q)));
    return `<div class="filters"><input type="search" id="pki-q" placeholder="Device, subject, serial…" value="${esc(P.q)}">
      <select id="pki-st">${[["all", "All"], ["active", "Active"], ["soon", "Expiring in 30 days"], ["revoked", "Revoked"], ["expired", "Expired"]].map(([v, l]) => `<option value="${v}" ${P.st === v ? "selected" : ""}>${l}</option>`).join("")}</select>
      <span class="sp"></span><span class="faint">${rows.length} of ${d.certs.length} · records in <span class="mono">${esc(d.dir)}</span></span></div>
      <div class="card">${certTable(rows, true)}</div>`;
  }

  PAGES.policy = (p) => {
    const v = ["ca", "certs"].includes(p.v) ? p.v : "ca";
    const tabs = `<div class="tabs">${[["ca", "Certificate authority"], ["certs", "Certificates"]].map(([t, l]) => `<a href="#/policy?v=${t}" class="${t === v ? "on" : ""}">${l}</a>`).join("")}</div>`;
    if (!enabled()) return tabs + hero("Policy", "RADIUS policies and the certificate authority for EAP-TLS.", []) +
      `<div class="card"><div class="empty">The certificate authority is not enabled. Create it with <span class="mono">scripts/icc_pki_init.sh</span> and set <span class="mono">pki.enabled</span> in the Helm values (docs/radius-pki.md).</div></div>`;
    if (!P.data) { load(); return tabs + hero("Policy", "", []) + `<div class="card"><div class="empty">${P.err ? esc(P.err) : "Loading…"}</div></div>`; }
    const d = P.data, n = (s) => d.certs.filter((c) => c.state === s).length;
    return tabs + hero("Policy", "Certificate authority for RADIUS EAP-TLS: every device certificate, its status and the revocation list.",
      [[n("active"), "active"], [d.certs.filter(soon).length, "expire in 30 days"], [n("revoked"), "revoked"]]) +
      (d.configured ? "" : '<div class="acc-err">The CA is reachable but ICC has no provisioner key: certificates cannot be issued or revoked (pki.provisionerSecret).</div>') +
      (d.canManage ? "" : '<div class="card pki-note">You can view certificates; issuing and revoking is limited to PKI administrators.</div>') +
      msgs() + (v === "certs" ? certsView(d) : caView(d));
  };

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
             <div class="faint acc-hint">The certificate gets the CSR's names plus <span class="mono">urn:icc:device:${esc(it.id)}</span>, which ties it to this device.</div>`
          : `<div class="acc-add"><input id="pki-dns" placeholder="DNS names (optional), e.g. ${esc(it.id)}.corp.lan" value="${esc(f.dns)}">
               <input id="pki-pw" type="password" autocomplete="new-password" placeholder="Password for the .p12 file (8+ characters)" value="${esc(f.pw)}"></div>
             <div class="faint acc-hint">For devices that cannot make their own key (printers, cameras). The key is created here, packed into a password-protected .p12 file for download and not kept by ICC.</div>`}
        <div class="acc-add"><input id="pki-days" inputmode="numeric" placeholder="Valid for ${d.certDays} days" value="${esc(f.days)}" style="max-width:180px">
          <button class="primary sm" type="submit" ${P.busy ? "disabled" : ""}>${P.busy === "issue" ? "Issuing…" : "Issue certificate"}</button></div></form>`;
    return msgs() + `<div class="card"><div class="title"><h2>Certificates</h2><a href="#/policy?v=certs">All certificates</a></div>${certTable(rows, false)}</div>
      <div class="card" style="margin-top:14px"><div class="title"><h2>Issue a machine certificate</h2></div>${form}</div>
      <div class="card" style="margin-top:14px"><div class="title"><h2>RADIUS</h2><span class="pill idle">next release</span></div>
        <div class="empty">EAP-TLS policies (VLAN, access rules) for this device arrive with the RADIUS servers. Certificates issued now already identify the device.</div></div>`;
  }

  document.addEventListener("click", (e) => {
    if (current !== "policy" && current !== "item") return;
    const mode = e.target.closest("[data-pki-mode]"); if (mode) { e.preventDefault(); P.form.mode = mode.dataset.pkiMode; return rerender(); }
    const arm = e.target.closest("[data-pki-arm]"); if (arm) { e.preventDefault(); P.arm = arm.dataset.pkiArm; P.reason = "unspecified"; return rerender(); }
    if (e.target.closest("[data-pki-cancel]")) { e.preventDefault(); P.arm = ""; return rerender(); }
    const go = e.target.closest("[data-pki-go]"); if (go) { e.preventDefault(); return revoke(go.dataset.pkiGo); }
  });
  document.addEventListener("input", (e) => {
    const m = { "pki-csr": "csr", "pki-dns": "dns", "pki-pw": "pw", "pki-days": "days" }[e.target.id]; if (m) P.form[m] = e.target.value;
    if (e.target.id === "pki-q") { P.q = e.target.value; render(true); const q = $("#pki-q"); if (q && document.activeElement !== q) { q.focus(); q.setSelectionRange(q.value.length, q.value.length); } }
  });
  document.addEventListener("change", (e) => {
    if (e.target.id === "pki-st") { P.st = e.target.value; rerender(); }
    if (e.target.matches("[data-pki-reason]")) P.reason = e.target.value;
  });
  document.addEventListener("submit", (e) => { const f = e.target.closest("[data-pki-form]"); if (!f) return; e.preventDefault(); issue(f.dataset.pkiForm); });
  window.addEventListener("hashchange", () => { P.err = ""; P.note = ""; P.arm = ""; if (/^#\/(policy|item)/.test(location.hash) && enabled()) load(); });
  window.ICCPki = { load, itemTab, enabled };
})();
