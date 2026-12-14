/* Access page: who can use the AI agent (Discord, ICC sign-in) and what the agent can use on its host.
   Wanted state: access.yaml in Git (every change a commit + changelog line). ICC applies the sign-in part itself; the
   agent host applies Discord + toolsets (scripts/hermes_access_sync.py) and reports in access-status.yaml. */
(() => {
  const A = (S.acc = { data: null, err: "", busy: "", arm: "", form: { dname: "", did: "", kind: "group", val: "" }, loading: false });
  const agentName = () => (ICC().assistant && ICC().assistant.name) || "Hermes";
  const rerender = () => { if (current === "access") render(); };
  let poll = null;
  async function load() {
    if (A.loading) return; A.loading = true;
    try { A.data = await papi("GET", "/access"); A.err = ""; } catch (e) { A.err = e.message; }
    A.loading = false; rerender();
    const pend = A.data && (A.data.pending.discord || A.data.pending.toolsets);
    clearTimeout(poll); if (pend && current === "access") poll = setTimeout(load, 10000);
  }
  async function act(body, key) {
    A.busy = key; A.err = ""; rerender();
    try { A.data = await papi("POST", "/access", body); A.arm = ""; if (body.kind === "discord" && body.op === "add") { A.form.dname = ""; A.form.did = ""; } if (["group", "user", "block"].includes(body.kind) && body.op === "add") A.form.val = ""; loadDocs(); }
    catch (e) { A.err = e.message; }
    A.busy = ""; rerender();
    clearTimeout(poll); poll = setTimeout(load, 10000);
  }
  const ic = { shield: '<svg class="ic-svg" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l8 3v6c0 4.5-3.4 8.3-8 9-4.6-.7-8-4.5-8-9V6z M9 12l2 2 4-4"/></svg>' };
  const rmBtn = (key, label = "Remove") => A.arm === key
    ? `<button class="sm acc-confirm" data-acc-go="${esc(key)}">Confirm ${label.toLowerCase()}</button> <button class="ghost sm" data-acc-cancel="1">Keep</button>`
    : `<button class="ghost sm" data-acc-arm="${esc(key)}" ${A.busy ? "disabled" : ""}>${label}</button>`;
  const stPill = (pending, st) => !st ? `<span class="pill idle" title="No report from the agent host yet (hermes_access_sync.py)">not applied yet</span>`
    : pending ? `<span class="pill warn">waiting for the agent host…</span>` : `<span class="pill ok">applied</span>`;

  function discordCard(d) {
    const rows = d.access.people.discord, st = d.status && d.status.applied ? d.status : null;
    const on = new Set(st ? st.applied.discord.map(String) : []);
    return `<div class="card"><div class="title"><h2>Discord</h2>${stPill(d.pending.discord, st)}</div>
      <p class="muted acc-note">Only these Discord users can talk to ${esc(agentName())} (in any channel the bot is in). Changes are applied on the agent host within a minute; the ${esc(agentName())} gateway restarts (about 10 s).</p>
      <table class="tbl acc-tbl"><thead><tr><th>Name</th><th>Discord user ID</th><th>Added</th><th>On the agent</th><th></th></tr></thead><tbody>
      ${rows.map((x) => `<tr><td><b>${esc(x.name)}</b></td><td class="mono">${esc(x.id)}</td><td class="faint">${esc([x.added, x.by].filter(Boolean).join(" · ") || "—")}</td>
        <td>${st ? (on.has(x.id) ? '<span class="pill ok">active</span>' : '<span class="pill warn">pending</span>') : "—"}</td>
        <td class="num">${rows.length > 1 ? rmBtn("discord:" + x.id) : '<span class="faint" title="At least one Discord user keeps access">last user</span>'}</td></tr>`).join("")
        || `<tr><td colspan="5" class="faint">Nobody yet${st && st.applied.discord.length ? ` — the agent currently allows ${st.applied.discord.length} user(s) that are not in the list; add them to manage them here.` : "."}</td></tr>`}
      ${st ? st.applied.discord.filter((id) => !rows.some((x) => x.id === id)).map((id) => `<tr><td class="faint">unknown</td><td class="mono">${esc(id)}</td><td class="faint">only on the agent</td><td><span class="pill warn">to be removed</span></td><td></td></tr>`).join("") : ""}
      </tbody></table>
      <form class="acc-add" data-acc-form="discord"><input id="acc-dname" placeholder="Name (e.g. Jane)" value="${esc(A.form.dname)}" maxlength="60">
        <input id="acc-did" class="mono" placeholder="Discord user ID (17–20 digits)" value="${esc(A.form.did)}" inputmode="numeric" maxlength="21">
        <button class="primary sm" type="submit" ${A.busy ? "disabled" : ""}>${A.busy === "discord-add" ? "Adding…" : "Add Discord user"}</button></form>
      <div class="faint acc-hint">Discord user ID: Discord › Settings › Advanced › Developer Mode on, then right-click the user › Copy User ID.</div></div>`;
  }

  function iccCard(d) {
    const si = d.signin, x = d.access.people.icc, rows = [];
    if (si.admin) rows.push(["Local account", si.admin, "Break-glass administrator", "deploy"]);
    for (const u of si.localUsers.filter((u) => u !== si.admin)) rows.push(["Local account", u, "users file", "deploy"]);
    if (si.providers.includes("ldap")) rows.push(["Directory group", si.ldapGroup || "any directory user", "Deployment setting (ICC_LDAP_GROUP_DN)", "deploy"]);
    if (si.providers.includes("oidc")) rows.push(["SSO group", si.oidcGroups.join(", ") || "any SSO user", "Deployment setting (ICC_OIDC_ALLOWED_GROUPS)", "deploy"]);
    for (const g of x.groups) rows.push(["Directory / SSO group", g, "Added here", "group:" + g]);
    for (const u of x.users) rows.push(["User", u, "Added here", "user:" + u]);
    const blocked = x.blocked.map((u) => ["Access removed", u, "Cannot sign in, sessions ended", "block:" + u]);
    const anyGroup = (si.providers.includes("ldap") && si.ldapGroup) || (si.providers.includes("oidc") && si.oidcGroups.length);
    const kinds = anyGroup ? ["group", "user", "block"] : ["block"]; if (!kinds.includes(A.form.kind)) A.form.kind = kinds[0];
    return `<div class="card"><div class="title"><h2>ICC sign-in</h2><span class="pill ok" title="ICC applies this itself at sign-in">applied by ICC</span></div>
      <p class="muted acc-note">Everyone who can sign in to ICC can chat with ${esc(agentName())} on the ${esc(agentName())} page and manage this page. Rules from the deployment are shown for reference; change them in the Helm values.</p>
      <table class="tbl acc-tbl acc-fixed"><thead><tr><th style="width:24%">Type</th><th>Who</th><th style="width:118px"></th></tr></thead><tbody>
      ${rows.map(([t, w, src, key]) => `<tr><td>${esc(t)}</td><td class="acc-who"><b title="${esc(w)}">${esc(w)}</b><div class="sub">${esc(src)}</div></td><td class="num">${key === "deploy" ? '<span class="faint">deployment</span>' : rmBtn(key)}</td></tr>`).join("")}
      ${blocked.map(([t, w, src, key]) => `<tr class="acc-blocked"><td><span class="pill bad">${esc(t)}</span></td><td class="acc-who"><b>${esc(w)}</b><div class="sub">${esc(src)}</div></td><td class="num">${rmBtn(key, "Restore")}</td></tr>`).join("")}
      </tbody></table>
      <form class="acc-add" data-acc-form="icc"><select id="acc-kind">
          ${anyGroup ? `<option value="group" ${A.form.kind === "group" ? "selected" : ""}>Allow a group</option><option value="user" ${A.form.kind === "user" ? "selected" : ""}>Allow a user (outside the groups)</option>` : ""}
          <option value="block" ${A.form.kind === "block" ? "selected" : ""}>Remove a user's access</option></select>
        <input id="acc-val" placeholder="${A.form.kind === "group" && anyGroup ? "CN=Group,OU=…,DC=… (or SSO group name)" : "Sign-in name, e.g. jdoe"}" value="${esc(A.form.val)}" maxlength="300">
        <button class="primary sm" type="submit" ${A.busy ? "disabled" : ""}>${A.busy === "icc-add" ? "Applying…" : A.form.kind === "block" ? "Remove access" : "Add"}</button></form></div>`;
  }

  function agentCard(d) {
    const st = d.status && d.status.facts ? d.status : null;
    if (!st) return `<div class="card"><div class="title"><h2>What ${esc(agentName())} can use</h2><span class="pill idle">no report</span></div>
      <div class="empty">The agent host has not reported yet. Install <span class="mono">scripts/hermes_access_sync.py</span> on the host where ${esc(agentName())} runs (systemd timer, every minute; see docs/access.md). It applies Discord users and toolsets and reports the credentials the agent holds.</div></div>`;
    const f = st.facts, dis = new Set(d.access.agent.disabledToolsets), on = new Set(st.applied.disabledToolsets || []), docs = d.access.agent.systems || [];
    const pt = f.platformToolsets || {}, usedIn = (n) => Object.keys(pt).filter((p) => pt[p].includes(n));
    const creds = f.credentials || [], ks = f.kubernetes || [], keys = (f.ssh || {}).keys || [], hosts = (f.ssh || {}).hosts || [];
    const all = Object.entries(f.toolsets || {}).filter(([n]) => !n.startsWith("hermes-")).sort((a, b) => a[0].localeCompare(b[0]));
    const ts = all.filter(([n]) => usedIn(n).length || dis.has(n) || on.has(n)), unused = all.filter((x) => !ts.includes(x));
    return `<div class="card"><div class="title"><h2>On the agent host</h2><span class="faint">reported by <b class="mono">${esc(f.host || "?")}</b>${st.appliedAt ? ` · applied ${esc(fmtDT(st.appliedAt))}` : ""}</span></div>
      ${(st.errors || []).length ? `<div class="acc-err">${st.errors.map(esc).join("<br>")}</div>` : ""}
      <div class="acc-grid">
        <div><h3>Kubernetes</h3>${ks.length ? `<ul class="acc-list">${ks.map((k) => `<li><b>${esc(k.context)}</b>${k.current ? ' <span class="pill ok">current</span>' : ""}<div class="faint mono">${esc(k.server)} · ${esc(k.user)}</div></li>`).join("")}</ul>` : '<div class="faint">No kubeconfig.</div>'}
          <h3>GitHub CLI</h3>${(f.github || []).length ? `<ul class="acc-list">${f.github.map((g) => `<li><b>${esc(g.user || "?")}</b> <span class="faint">@ ${esc(g.host)}</span></li>`).join("")}</ul>` : '<div class="faint">Not signed in.</div>'}</div>
        <div><h3>SSH keys</h3>${keys.length ? `<ul class="acc-list">${keys.map((k) => `<li><b>${esc(k.file)}</b> <span class="faint">${esc(k.type)} · ${esc(k.comment)}</span><div class="faint mono acc-fp">${esc(k.fingerprint)}</div></li>`).join("")}</ul>` : '<div class="faint">None.</div>'}
          ${hosts.length ? `<div class="faint" style="margin-top:6px">SSH config hosts: ${hosts.map((h) => `<span class="mono">${esc(h)}</span>`).join(", ")}</div>` : ""}</div>
        <div><h3>Credentials <span class="faint">(names only)</span></h3>${creds.length ? `<ul class="acc-list">${creds.map((c) => `<li><span class="mono">${esc(c.name)}</span>${c.system ? ` <span class="faint">· ${esc(c.system)}</span>` : ""}</li>`).join("")}</ul>` : '<div class="faint">None.</div>'}</div>
      </div>
      ${docs.length ? `<h3 style="margin-top:14px">Documented access <span class="faint" style="text-transform:none;letter-spacing:0">(accounts the host cannot discover; edit <span class="mono">agent.systems</span> in Git)</span></h3>
      <table class="tbl acc-tbl"><thead><tr><th>System</th><th>How</th><th>Scope</th><th>Where</th></tr></thead><tbody>
      ${docs.map((x) => `<tr><td><b>${esc(x.name)}</b></td><td>${esc(x.how)}</td><td class="faint">${esc(x.scope)}</td><td class="faint mono">${esc(x.where)}</td></tr>`).join("")}</tbody></table>` : ""}
      <h3 style="margin-top:14px">Toolsets ${stPill(d.pending.toolsets, st)}</h3>
      <p class="muted acc-note">Switching a toolset off removes those tools from ${esc(agentName())} everywhere (Discord and ICC). Applied on the agent host within a minute; the gateway restarts.</p>
      <table class="tbl acc-tbl"><thead><tr><th>Toolset</th><th>What it does</th><th>Used in</th><th>State</th><th></th></tr></thead><tbody>
      ${ts.map(([n, desc]) => { const off = dis.has(n), live = !on.has(n), u = usedIn(n); return `<tr><td class="mono"><b>${esc(n)}</b></td><td class="faint">${esc(desc)}</td>
        <td class="acc-used">${u.length ? u.map((p) => `<span class="pill">${esc(p === "api_server" ? "ICC" : p)}</span>`).join(" ") : '<span class="faint">—</span>'}</td>
        <td>${off ? `<span class="pill ${live ? "warn" : "bad"}">${live ? "switching off…" : "off"}</span>` : `<span class="pill ${live ? "ok" : "warn"}">${live ? "on" : "switching on…"}</span>`}</td>
        <td class="num">${off ? `<button class="ghost sm" data-acc-ts="on:${esc(n)}" ${A.busy ? "disabled" : ""}>Switch on</button>` : rmBtn("toolset:" + n, "Switch off")}</td></tr>`; }).join("")}
      </tbody></table>
      ${unused.length ? `<details class="acc-more"><summary>${unused.length} more toolsets are installed but not enabled in any channel</summary>
        <ul class="acc-list">${unused.map(([n, desc]) => `<li><span class="mono">${esc(n)}</span> <span class="faint">· ${esc(desc)}</span></li>`).join("")}</ul></details>` : ""}</div>`;
  }

  PAGES.access = () => {
    if (!A.data && !A.err) { load(); return hero("Access", `Who can use ${esc(agentName())} and what ${esc(agentName())} can use.`, []) + '<div class="card"><div class="empty">Loading…</div></div>'; }
    if (!A.data) return hero("Access", "", []) + `<div class="card"><div class="empty">${esc(A.err)}</div></div>`;
    const d = A.data, st = d.status && d.status.facts;
    return `${hero("Access", `Who can use ${esc(agentName())} and what ${esc(agentName())} can use. Every change is a commit to <span class="mono">${esc(d.file)}</span> plus a changelog entry.`, [
      [d.access.people.discord.length, "Discord users"],
      [d.access.people.icc.groups.length + d.access.people.icc.users.length + (d.signin.ldapGroup ? 1 : 0) + d.signin.oidcGroups.length + d.signin.localUsers.length, "ICC sign-in rules"],
      st ? [(st.credentials || []).length + (st.kubernetes || []).length + ((st.ssh || {}).keys || []).length, "credentials on the agent host"] : null,
      [d.access.agent.disabledToolsets.length, "toolsets off"]])}
      ${A.err ? `<div class="card acc-err">${esc(A.err)}</div>` : ""}
      <h2 class="acc-sec">Who can use ${esc(agentName())}</h2>
      <div class="acc-cols">${discordCard(d)}${iccCard(d)}</div>
      <h2 class="acc-sec">What ${esc(agentName())} can use</h2>
      ${agentCard(d)}
      <div class="card" style="margin-top:14px"><div class="title"><h2>History</h2><span class="faint mono">${esc(d.file)}</span></div>${histList(d.history)}</div>`;
  };

  document.addEventListener("click", (e) => {
    if (current !== "access") return;
    const arm = e.target.closest("[data-acc-arm]"); if (arm) { e.preventDefault(); A.arm = arm.dataset.accArm; return rerender(); }
    if (e.target.closest("[data-acc-cancel]")) { e.preventDefault(); A.arm = ""; return rerender(); }
    const go = e.target.closest("[data-acc-go]");
    if (go) {
      e.preventDefault();
      const [kind, ...rest] = go.dataset.accGo.split(":"), value = rest.join(":");
      return act(kind === "toolset" ? { op: "add", kind, value } : { op: "remove", kind, value }, "rm");
    }
    const ts = e.target.closest("[data-acc-ts]"); if (ts) { e.preventDefault(); return act({ op: "remove", kind: "toolset", value: ts.dataset.accTs.slice(3) }, "ts"); }
  });
  document.addEventListener("input", (e) => {
    if (current !== "access") return;
    const m = { "acc-dname": "dname", "acc-did": "did", "acc-val": "val" }[e.target.id]; if (m) A.form[m] = e.target.value;
  });
  document.addEventListener("change", (e) => { if (current === "access" && e.target.id === "acc-kind") { A.form.kind = e.target.value; rerender(); } });
  document.addEventListener("submit", (e) => {
    const f = e.target.closest("[data-acc-form]"); if (!f) return;
    e.preventDefault();
    if (f.dataset.accForm === "discord") return act({ op: "add", kind: "discord", value: A.form.did.trim(), name: A.form.dname.trim() }, "discord-add");
    return act({ op: "add", kind: A.form.kind, value: A.form.val.trim() }, "icc-add");
  });
  window.addEventListener("hashchange", () => { if (location.hash.startsWith("#/access")) load(); });
  window.ICCAccess = { load, icon: ic.shield };
})();
