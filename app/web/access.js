/* Access page: who may use ICC and its AI agent (roles, AI access), the directory behind it, Discord, and what the agent
   can use on its host. Wanted state: access.yaml in Git. One Save commits every change on the page (all tabs). ICC applies
   roles and AI access itself, at once; the agent host applies Discord + toolsets (scripts/hermes_access_sync.py). */
(() => {
  const A = (S.acc = { data: null, err: "", loading: false, busy: false, d: null, q: "", res: null, resErr: "", pq: "", sel: null, form: { type: "group", name: "", dname: "", did: "" }, dir: null, dirErr: "", dirBusy: false, mem: null });
  const agentName = () => (ICC().assistant && ICC().assistant.name) || "Hermes";
  const rerender = () => { if (current === "access") render(true); };
  const clone = (x) => JSON.parse(JSON.stringify(x));
  const ROLES = [["viewer", "Viewer"], ["operator", "Operator"], ["admin", "Administrator"]];
  const roleName = (r) => (r === "none" ? "No access" : (ROLES.find((x) => x[0] === r) || [, r])[1]);
  const rank = (r) => ["none", "viewer", "operator", "admin"].indexOf(r);
  const norm = (n) => String(n || "").trim().replace(/\s*,\s*/g, ",").toLowerCase();
  const cn = (n) => { const m = /^(?:cn|ou)=((?:\\.|[^,\\])+)/i.exec(n || ""); return m ? m[1].replace(/\\(.)/g, "$1") : String(n || ""); };
  const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
  const ROLE_HELP = { viewer: "sees every page, changes nothing", operator: "edits the Planner, docs and network plan; can be given AI access", admin: "everything: access, certificates, RADIUS, endpoints, backup" };
  const isAdmin = () => !!(S.me && S.me.role === "admin");

  /* ---------- data and the draft ---------- */
  const draftOf = (d) => { const i = d.access.people.icc; return clone({ default: i.default, rules: i.rules, blocked: i.blocked, discord: d.access.people.discord, disabledToolsets: d.access.agent.disabledToolsets }); };
  const canon = (x) => JSON.stringify({ d: x.default, r: x.rules.map((r) => [r.type, norm(r.name), r.role, r.ai]).sort(), b: [...x.blocked].sort(), i: x.discord.map((y) => y.id).sort(), t: [...x.disabledToolsets].sort() });
  const dirty = () => !!(A.data && A.d) && canon(A.d) !== canon(draftOf(A.data));
  let poll = null;
  async function load() {
    if (A.loading || !isAdmin()) return; A.loading = true;
    try { const d = await papi("GET", "/access"), keep = dirty(); A.data = d; A.err = ""; if (!keep) A.d = draftOf(d); } catch (e) { A.err = e.message; }
    A.loading = false; if (!dirty()) rerender();
    const pend = A.data && (A.data.pending.discord || A.data.pending.toolsets);
    clearTimeout(poll); if (pend && current === "access") poll = setTimeout(load, 10000);
  }
  async function loadDir(fresh) {
    if (A.dirBusy) return; A.dirBusy = true; rerender();
    try { A.dir = await papi("GET", `/access/directory${fresh ? "?fresh=1" : ""}`); A.dirErr = ""; } catch (e) { A.dirErr = e.message; }
    A.dirBusy = false; rerender();
  }
  async function save() {
    A.busy = true; ICCEdit.paint(); let err = "";
    try { A.data = await papi("POST", "/access", { ...A.d, etag: A.data.etag }); A.d = draftOf(A.data); A.res = null; A.q = ""; await loadMe(); loadDocs(); }
    catch (e) { err = e.message; }
    A.busy = false; rerender();
    clearTimeout(poll); poll = setTimeout(load, 10000);
    return err;
  }
  ICCEdit.register({ on: (name) => name === "access", keeps: (name) => name === "access", editable: () => isAdmin() && !!A.data, dirty, save, busy: () => A.busy,
    discard: () => { A.d = draftOf(A.data); }, label: () => "Unsaved changes" });

  /* what a person may do with the rules as they are on the page now (same order as icc_access.effective) */
  function effective(login, groups, breakglass) {
    if (breakglass) return { role: "admin", ai: true, why: "Break-glass administrator" };
    if (A.d.blocked.includes(login)) return { role: "none", ai: false, why: "Sign-in blocked", blocked: true };
    const u = A.d.rules.find((r) => r.type === "user" && r.name === login);
    if (u) return { role: u.role, ai: u.ai, why: "Own rule", own: true };
    const mine = new Set((groups || []).map(norm)), hits = A.d.rules.filter((r) => r.type === "group" && mine.has(norm(r.name)));
    if (hits.length) return { role: hits.reduce((a, r) => (rank(r.role) > rank(a) ? r.role : a), "none"), ai: hits.some((r) => r.ai), why: hits.map((r) => cn(r.name)).join(", ") };
    return { role: A.d.default.role, ai: A.d.default.ai, why: "Everyone else" };
  }
  const setRule = (type, name, role, ai) => {
    const n = type === "user" ? name.toLowerCase() : name, r = A.d.rules.find((x) => x.type === type && norm(x.name) === norm(n));
    const v = { role, ai: !!ai && rank(role) >= 2 };
    if (r) Object.assign(r, v); else A.d.rules.push({ type, name: n, added: "", by: "", ...v });
  };

  /* ---------- small parts ---------- */
  const sw = (on, attrs, label, off = "", why = "") => `<button type="button" class="switch" role="switch" aria-checked="${on}" aria-label="${esc(label)}" ${off ? "disabled" : ""} title="${esc(off ? why : on ? "On: press to revoke" : "Off: press to grant")}" ${attrs}><i></i></button>`;
  const roleSel = (role, attrs, label, none = false) => `<select class="acc-role" ${attrs} aria-label="${esc(label)}">${(none ? [["none", "No access"]] : []).concat(ROLES).map(([v, l]) => `<option value="${v}" ${v === role ? "selected" : ""}>${l}</option>`).join("")}</select>`;
  const rolePill = (r) => `<span class="pill role-${r}">${esc(roleName(r))}</span>`;
  const VIA = { local: "Local", ldap: "Directory", oidc: "SSO", "": "Not seen yet" };
  const kindIcon = (t) => `<span class="acc-kind" title="${t === "group" ? "Group" : t === "user" ? "User" : "Everyone else"}">${icon(t === "group" ? "group" : t === "user" ? "user" : "all")}</span>`;
  const needsOp = "The AI has full access to the infrastructure, so it needs the role Operator or Administrator";
  const stPill = (pending, st) => !st ? '<span class="pill idle" title="No report from the agent host yet (hermes_access_sync.py)">not applied yet</span>'
    : pending ? '<span class="pill warn">waiting for the agent host…</span>' : '<span class="pill ok">applied</span>';

  /* ---------- tab: people & roles ---------- */
  function results() {
    if (A.resErr) return `<div class="acc-err">${esc(A.resErr)}</div>`;
    if (!A.res) return "";
    if (!A.res.length) return `<div class="faint acc-hint">Nobody in the directory matches “${esc(A.q)}”.</div>`;
    return `<ul class="acc-res">${A.res.map((x, i) => { const has = A.d.rules.some((r) => r.type === x.type && norm(r.name) === norm(x.type === "group" ? x.dn : x.login));
      return `<li>${kindIcon(x.type)}<div><b>${esc(x.name || x.login)}</b> ${x.type === "user" ? `<span class="mono faint">${esc(x.login)}</span>` : ""}<div class="faint acc-dn">${esc(x.type === "group" ? x.dn : [x.mail, x.groups.length ? x.groups.slice(0, 4).join(", ") : ""].filter(Boolean).join(" · "))}</div></div>
        <span class="sp"></span>${x.type === "user" ? rolePill(x.role) : ""}${has ? '<span class="faint">in the list</span>' : `<button class="ghost sm" data-acc-pick="${i}">${icon("plus", "xs")}Add</button>`}</li>`; }).join("")}</ul>`;
  }
  function addBox(d) {
    const known = [...new Set(d.people.flatMap((p) => p.groups.map((g) => g.name)))].sort();
    if (d.signin.canBrowse) return `<div class="acc-find"><label class="acc-search">${icon("search")}<input type="search" id="acc-q" placeholder="Find a user or group in the directory…" value="${esc(A.q)}" autocomplete="off" aria-label="Find a user or group in the directory"></label>
        <button class="ghost sm" data-acc-manual="1">${A.manual ? "Hide" : "Type a name"}</button></div>
      <div id="acc-results" aria-live="polite">${results()}</div>${A.manual ? manual(known) : ""}`;
    return manual(known) + (d.signin.ldap ? `<div class="faint acc-hint">Set a read-only service account (<code>ICC_LDAP_BIND_DN</code>) to search the directory here.</div>` : "");
  }
  const manual = (known) => `<form class="acc-add" data-acc-form="rule"><select id="acc-type" aria-label="User or group"><option value="group" ${A.form.type === "group" ? "selected" : ""}>Group</option><option value="user" ${A.form.type === "user" ? "selected" : ""}>User</option></select>
      <input id="acc-name" list="acc-known" value="${esc(A.form.name)}" maxlength="300" aria-label="Name" placeholder="${A.form.type === "group" ? "CN=Group,OU=…,DC=… or the SSO group name" : "Sign-in name, e.g. jdoe"}">
      <datalist id="acc-known">${(A.form.type === "group" ? known : (A.data.people || []).map((p) => p.login)).map((g) => `<option value="${esc(g)}">`).join("")}</datalist>
      <button class="ghost" type="submit">${icon("plus", "xs")}Add</button></form>`;

  function rulesCard(d) {
    const cnt = (r) => d.people.filter((p) => p.groups.some((g) => norm(g.name) === norm(r.name))).length;
    const rows = A.d.rules.map((r, i) => ({ r, i })).sort((a, b) => (a.r.type === b.r.type ? 0 : a.r.type === "group" ? -1 : 1) || rank(b.r.role) - rank(a.r.role) || cn(a.r.name).localeCompare(cn(b.r.name)));
    const who = (r) => { const p = r.type === "user" && d.people.find((x) => x.login === r.name); return p && p.name ? p.name : cn(r.name); };
    const base = d.signin.ldapGroup || (d.signin.oidc && d.signin.oidc.allowedGroups.length);
    return `<div class="card"><div class="title"><h2>Who gets what</h2><span class="faint">${plural(A.d.rules.length, "rule")}</span></div>
      <p class="muted acc-note">A user's own rule wins, then the strongest group. Changes count at once, also for people already signed in.</p>
      ${addBox(d)}
      <div class="scroll"><table class="tbl acc-tbl acc-rules"><thead><tr><th>Who</th><th>Role</th><th>${esc(agentName())} (AI)</th><th></th></tr></thead><tbody>
      ${rows.map(({ r, i }) => `<tr><td><div class="nmcell">${kindIcon(r.type)}<div><b>${esc(who(r))}</b><div class="sub acc-dn" title="${esc(r.name)}">${esc(r.name)}${r.type === "group" && cnt(r) ? ` · ${cnt(r)} signed in so far` : ""}</div></div></div></td>
        <td>${roleSel(r.role, `data-acc-role="${i}"`, `Role of ${who(r)}`)}</td>
        <td>${sw(r.ai, `data-acc-ai="${i}"`, `${agentName()} access for ${who(r)}`, rank(r.role) < 2 ? "1" : "", needsOp)}</td>
        <td class="num"><button class="ghost sm" data-acc-del="${i}" title="Remove this rule" aria-label="Remove the rule for ${esc(who(r))}">${icon("trash")}</button></td></tr>`).join("")}
      <tr class="acc-else"><td><div class="nmcell">${kindIcon("")}<div><b>Everyone else</b><div class="sub">${esc(d.signin.ldapGroup ? `members of ${cn(d.signin.ldapGroup)}` : base ? "members of the allowed SSO groups" : "every other account that can sign in")}</div></div></div></td>
        <td>${roleSel(A.d.default.role, 'data-acc-role="else"', "Role of everyone else", true)}</td>
        <td>${sw(A.d.default.ai, 'data-acc-ai="else"', `${agentName()} access for everyone else`, rank(A.d.default.role) < 2 ? "1" : "", needsOp)}</td><td></td></tr>
      </tbody></table></div>
      <details class="acc-more"><summary>What the roles can do</summary><ul class="acc-list">${ROLES.map(([v, l]) => `<li>${rolePill(v)} ${esc(ROLE_HELP[v])}</li>`).join("")}</ul></details></div>`;
  }
  function peopleCard(d) {
    const q = A.pq.toLowerCase(), ps = d.people.filter((p) => !q || [p.login, p.name, p.mail, ...p.groups.map((g) => g.cn)].join(" ").toLowerCase().includes(q));
    const row = (p) => {
      const e = effective(p.login, p.groups.map((g) => g.name), p.breakglass), me = p.login === d.me;
      return `<tr class="${e.blocked ? "acc-blocked" : ""}"><td><div class="nmcell"><span class="avatar sm">${esc((p.name || p.login).slice(0, 1).toUpperCase())}</span><div><b>${esc(p.name || p.login)}</b>${me ? ' <span class="pill">you</span>' : ""}<div class="sub mono">${esc(p.login)}</div></div></div></td>
        <td><span class="pill" ${p.dn ? `title="${esc(p.dn)}"` : ""}>${VIA[p.via] || esc(p.via)}</span></td>
        <td>${rolePill(e.role)}<div class="sub acc-why" title="${esc(p.groups.map((g) => g.cn).join(", ") || "no groups known")}">${esc(e.why)}</div></td>
        <td>${sw(e.ai, `data-acc-pai="${esc(p.login)}"`, `${agentName()} access for ${p.name || p.login}`, p.breakglass || rank(e.role) < 2 ? "1" : "", p.breakglass ? "The break-glass administrator always has access" : e.blocked ? "Sign-in is blocked" : needsOp)}</td>
        <td class="sub">${p.at ? esc(fmtDT(p.at * 1000)) : "—"}</td>
        <td class="num">${p.breakglass || me ? "" : `<button class="ghost sm ${e.blocked ? "" : "danger"}" data-acc-block="${esc(p.login)}">${e.blocked ? "Unblock" : "Block"}</button>`}</td></tr>`; };
    return `<div class="card"><div class="title"><h2>People</h2><input type="search" id="acc-pq" placeholder="Filter…" value="${esc(A.pq)}" aria-label="Filter people"></div>
      <p class="muted acc-note">Everyone who has signed in, and what the rules give them. The switch here adds a rule for that person. Block ends their sessions at once.</p>
      <div class="scroll"><table class="tbl acc-tbl acc-people"><thead><tr><th>Person</th><th>Account</th><th>Role</th><th>${esc(agentName())} (AI)</th><th>Last sign-in</th><th></th></tr></thead><tbody>
      ${ps.map(row).join("") || '<tr><td colspan="6" class="faint">Nobody matches.</td></tr>'}</tbody></table></div></div>`;
  }
  const peopleTab = (d) => `${A.d.default.role === "admin" ? `<div class="banner">${lvlChip(1, "")}<div><b>Everyone who can sign in is an administrator${A.d.default.ai ? ` and can use ${esc(agentName())}` : ""}.</b> Add yourself or your admin group as Administrator, then lower “Everyone else”.</div></div>` : ""}
    ${rulesCard(d)}${peopleCard(d)}`;

  /* ---------- tab: directory ---------- */
  const day = (s) => { const t = Date.parse(s); return isNaN(t) ? "" : t; };
  function dirTab(d) {
    const si = d.signin, cards = [];
    if (si.ldap) {
      const D = A.dir;
      const srv = (s) => { const exp = day(s.certNotAfter), left = exp ? Math.floor((exp - Date.now()) / 86400000) : null;
        return `<li class="acc-srv">${dot(s.ok ? "up" : "down")}<div><b class="mono">${esc(s.url)}</b><div class="sub">${s.ok ? `answers in ${s.ms} ms` : `<span class="bad-text">${esc(s.error || "no answer")}</span>`}</div></div><span class="sp"></span>
          ${s.tls ? `<span class="pill ok" title="Certificate verified">${esc(s.tls)}</span>` : '<span class="pill warn" title="Passwords cross the network unencrypted">no TLS</span>'}${left != null ? `<span class="pill ${left < 14 ? "warn" : ""}">cert ${left} d</span>` : ""}${s.bind ? `<span class="pill ${s.ok ? "ok" : ""}">${esc(s.bind)}</span>` : ""}</li>`; };
      const dn = (x) => (x ? `<span class="mono">${esc(x)}</span>` : '<span class="faint">not set</span>');
      const up = D ? D.servers.filter((s) => s.ok).length : 0;
      cards.push(`<div class="card"><div class="title"><h2>${D && D.mode === "ad" ? "Active Directory" : "LDAP directory"}</h2>${D ? `<span class="pill ${up === D.servers.length ? "ok" : up ? "warn" : "bad"}">${up}/${D.servers.length} servers up</span>` : ""}<span class="sp"></span><button class="ghost sm" data-acc-dir="1" ${A.dirBusy ? "disabled" : ""}>${icon("refresh", "xs")}${A.dirBusy ? "Testing…" : "Test now"}</button></div>
        ${A.dirErr ? `<div class="acc-err">${esc(A.dirErr)}</div>` : ""}
        ${D ? `<ul class="acc-srvs">${D.servers.map(srv).join("") || '<li class="faint">No servers are set (ICC_LDAP_URLS).</li>'}</ul>
        <dl class="kv"><dt>Sign-in</dt><dd>${D.mode === "ad" ? `as <span class="mono">${esc(D.loginAttr)}${D.domain ? "@" + esc(D.domain) : ""}</span>, nested groups count` : `by <span class="mono">${esc(D.userFilter)}</span>`}</dd>
          <dt>Allowed group</dt><dd>${D.groupDN ? dn(D.groupDN) + ' <button class="linkish" data-acc-mem="' + esc(D.groupDN) + '">members</button>' : "everyone in the directory"}</dd>
          <dt>Search base</dt><dd>${dn(D.baseDN)}</dd>
          <dt>Service account</dt><dd>${D.bindDN ? dn(D.bindDN) : `<span class="faint">not set</span>${D.canBrowse ? ", anonymous reads" : ", so no directory search and no group members here"}`}</dd>
          <dt>Certificates</dt><dd>${D.privateCA ? "checked against your own CA" : "checked against public CAs"}</dd></dl>
        <p class="faint acc-hint">Checked ${esc(fmtTime(D.checkedAt * 1000))}. These settings come from the deployment (<code>auth.ldap</code> in the Helm values, <code>ICC_LDAP_*</code>).</p>` : '<div class="empty">Asking the servers…</div>'}</div>`);
      const gs = [...new Map([...(si.ldapGroup ? [si.ldapGroup] : []), ...A.d.rules.filter((r) => r.type === "group" && r.name.includes("=")).map((r) => r.name)].map((g) => [norm(g), g])).values()];
      cards.push(`<div class="card"><div class="title"><h2>Groups ICC uses</h2></div>
        ${gs.length ? `<div class="chips">${gs.map((g) => `<button class="ghost sm ${A.mem && norm(A.mem.dn) === norm(g) ? "on" : ""}" data-acc-mem="${esc(g)}" ${si.canBrowse ? "" : "disabled"} title="${esc(g)}">${icon("group", "xs")}${esc(cn(g))}</button>`).join("")}</div>` : '<div class="faint">None yet. Add a group on People &amp; roles.</div>'}
        ${!si.canBrowse ? '<p class="faint acc-hint">Members are listed when a service account is set.</p>' : A.mem ? (A.mem.err ? `<div class="acc-err" style="margin-top:12px">${esc(A.mem.err)}</div>` : !A.mem.list ? '<div class="empty">Reading the group…</div>'
          : `<div class="scroll"><table class="tbl acc-tbl" style="margin-top:12px"><thead><tr><th>${esc(cn(A.mem.dn))} · ${plural(A.mem.list.length, "member")}${A.mem.more ? "+" : ""}</th><th>Role</th><th>${esc(agentName())} (AI)</th></tr></thead><tbody>
          ${A.mem.list.map((u) => `<tr><td><b>${esc(u.name || u.login)}</b><div class="sub mono">${esc(u.login)}</div></td><td>${rolePill(u.role)}<div class="sub">${esc(u.why)}</div></td><td>${u.ai ? '<span class="pill ok">yes</span>' : '<span class="pill idle">no</span>'}</td></tr>`).join("") || '<tr><td colspan="3" class="faint">This group is empty.</td></tr>'}</tbody></table></div>`) : gs.length ? '<p class="faint acc-hint">Pick a group to see its members and what they may do.</p>' : ""}</div>`);
    } else cards.push(`<div class="card"><div class="title"><h2>LDAP / Active Directory</h2><span class="pill idle">not connected</span></div><div class="empty">Connect a directory with <code>auth.providers: [local, ldap]</code> and <code>auth.ldap</code> in the Helm values (<code>ICC_LDAP_*</code> with compose). Then its users and groups can be given roles and AI access here. See docs/auth.md.</div></div>`);
    if (si.oidc) cards.push(`<div class="card"><div class="title"><h2>Single sign-on</h2><span class="pill ok">on</span></div><dl class="kv"><dt>Issuer</dt><dd class="mono">${esc(si.oidc.issuer)}</dd><dt>Groups claim</dt><dd class="mono">${esc(si.oidc.groupsClaim)}</dd><dt>Allowed groups</dt><dd>${si.oidc.allowedGroups.map((g) => `<span class="pill">${esc(g)}</span>`).join(" ") || "every account of the provider"}</dd></dl></div>`);
    if (si.providers.includes("local")) cards.push(`<div class="card"><div class="title"><h2>Local accounts</h2></div><ul class="acc-list">${d.people.filter((p) => p.via === "local").map((p) => `<li><b>${esc(p.name)}</b> <span class="mono faint">${esc(p.login)}</span>${p.breakglass ? ' <span class="pill" title="Always an administrator, so nobody gets locked out">break-glass</span>' : ""}</li>`).join("")}</ul><p class="faint acc-hint">Passwords are set in the deployment, never here. A session lasts ${esc(si.sessionHours)} h.</p></div>`);
    return `<div class="acc-cols">${cards.join("")}</div>`;
  }

  /* ---------- tab: the agent (Discord, toolsets, host) ---------- */
  function discordCard(d) {
    const rows = A.d.discord, st = d.status && d.status.applied ? d.status : null, on = new Set(st ? st.applied.discord.map(String) : []);
    return `<div class="card"><div class="title"><h2>Discord</h2>${stPill(d.pending.discord, st)}</div>
      <p class="muted acc-note">Only these Discord users can talk to ${esc(agentName())}. The agent host applies a change within a minute.</p>
      <div class="scroll"><table class="tbl acc-tbl"><thead><tr><th>Name</th><th>Discord user ID</th><th>Added</th><th>On the agent</th><th></th></tr></thead><tbody>
      ${rows.map((x) => `<tr><td><b>${esc(x.name)}</b></td><td class="mono">${esc(x.id)}</td><td class="faint">${esc([x.added, x.by].filter(Boolean).join(" · ") || "new")}</td>
        <td>${st ? (on.has(x.id) ? '<span class="pill ok">active</span>' : '<span class="pill warn">pending</span>') : "—"}</td>
        <td class="num">${rows.length > 1 ? `<button class="ghost sm danger" data-acc-ddel="${esc(x.id)}">Revoke</button>` : '<span class="faint" title="At least one Discord user keeps access">last user</span>'}</td></tr>`).join("") || '<tr><td colspan="5" class="faint">Nobody yet.</td></tr>'}
      ${st ? st.applied.discord.filter((id) => !rows.some((x) => x.id === String(id))).map((id) => `<tr><td class="faint">not in the list</td><td class="mono">${esc(id)}</td><td class="faint">only on the agent</td><td><span class="pill warn">to be removed</span></td><td></td></tr>`).join("") : ""}
      </tbody></table></div>
      <form class="acc-add" data-acc-form="discord"><input id="acc-dname" aria-label="Name" placeholder="Name (e.g. Jane)" value="${esc(A.form.dname)}" maxlength="60">
        <input id="acc-did" class="mono" aria-label="Discord user ID" placeholder="Discord user ID (17–20 digits)" value="${esc(A.form.did)}" inputmode="numeric" maxlength="21">
        <button class="ghost" type="submit">${icon("plus", "xs")}Add</button></form>
      <div class="faint acc-hint">Discord › Settings › Advanced › Developer Mode on, then right-click the user › Copy User ID.</div></div>`;
  }
  function hostCards(d) {
    const st = d.status && d.status.facts ? d.status : null;
    if (!st) return `<div class="card"><div class="title"><h2>What ${esc(agentName())} can use</h2><span class="pill idle">no report</span></div>
      <div class="empty">The agent host has not reported yet. Install <span class="mono">scripts/hermes_access_sync.py</span> where ${esc(agentName())} runs (docs/access.md).</div></div>`;
    const f = st.facts, dis = new Set(A.d.disabledToolsets), on = new Set(st.applied.disabledToolsets || []), docs = d.access.agent.systems || [];
    const pt = f.platformToolsets || {}, usedIn = (n) => Object.keys(pt).filter((p) => pt[p].includes(n));
    const creds = f.credentials || [], ks = f.kubernetes || [], keys = (f.ssh || {}).keys || [], hosts = (f.ssh || {}).hosts || [];
    const all = Object.entries(f.toolsets || {}).filter(([n]) => !n.startsWith("hermes-")).sort((a, b) => a[0].localeCompare(b[0]));
    const ts = all.filter(([n]) => usedIn(n).length || dis.has(n) || on.has(n)), unused = all.filter((x) => !ts.includes(x));
    return `<div class="card"><div class="title"><h2>Toolsets</h2>${stPill(d.pending.toolsets, st)}</div>
      <p class="muted acc-note">Off removes those tools from ${esc(agentName())} everywhere, for everyone.</p>
      <div class="scroll"><table class="tbl acc-tbl"><thead><tr><th>Toolset</th><th>What it does</th><th>Used in</th><th>Allowed</th></tr></thead><tbody>
      ${ts.map(([n, desc]) => { const off = dis.has(n), live = !on.has(n), u = usedIn(n); return `<tr><td class="mono"><b>${esc(n)}</b></td><td class="faint">${esc(desc)}</td>
        <td class="acc-used">${u.length ? u.map((p) => `<span class="pill">${esc(p === "api_server" ? "ICC" : p)}</span>`).join(" ") : '<span class="faint">—</span>'}</td>
        <td>${sw(!off, `data-acc-ts="${esc(n)}"`, `Toolset ${n}`)}${off === live ? ' <span class="pill warn">pending</span>' : ""}</td></tr>`; }).join("")}
      </tbody></table></div>
      ${unused.length ? `<details class="acc-more"><summary>${unused.length} more toolsets are installed but not enabled in any channel</summary>
        <ul class="acc-list">${unused.map(([n, desc]) => `<li><span class="mono">${esc(n)}</span> <span class="faint">· ${esc(desc)}</span></li>`).join("")}</ul></details>` : ""}</div>
      <div class="card"><div class="title"><h2>Keys and accounts it holds</h2><span class="faint">reported by <b class="mono">${esc(f.host || "?")}</b>${st.appliedAt ? ` · ${esc(fmtDT(st.appliedAt))}` : ""}</span></div>
      ${(st.errors || []).length ? `<div class="acc-err">${st.errors.map(esc).join("<br>")}</div>` : ""}
      <div class="acc-grid">
        <div><h3>Kubernetes</h3>${ks.length ? `<ul class="acc-list">${ks.map((k) => `<li><b>${esc(k.context)}</b>${k.current ? ' <span class="pill ok">current</span>' : ""}<div class="faint mono">${esc(k.server)} · ${esc(k.user)}</div></li>`).join("")}</ul>` : '<div class="faint">No kubeconfig.</div>'}
          <h3>GitHub CLI</h3>${(f.github || []).length ? `<ul class="acc-list">${f.github.map((g) => `<li><b>${esc(g.user || "?")}</b> <span class="faint">@ ${esc(g.host)}</span></li>`).join("")}</ul>` : '<div class="faint">Not signed in.</div>'}</div>
        <div><h3>SSH keys</h3>${keys.length ? `<ul class="acc-list">${keys.map((k) => `<li><b>${esc(k.file)}</b> <span class="faint">${esc(k.type)} · ${esc(k.comment)}</span><div class="faint mono acc-fp">${esc(k.fingerprint)}</div></li>`).join("")}</ul>` : '<div class="faint">None.</div>'}
          ${hosts.length ? `<div class="faint" style="margin-top:6px">SSH config hosts: ${hosts.map((h) => `<span class="mono">${esc(h)}</span>`).join(", ")}</div>` : ""}</div>
        <div><h3>Credentials <span class="faint">(names only)</span></h3>${creds.length ? `<ul class="acc-list">${creds.map((c) => `<li><span class="mono">${esc(c.name)}</span>${c.system ? ` <span class="faint">· ${esc(c.system)}</span>` : ""}</li>`).join("")}</ul>` : '<div class="faint">None.</div>'}</div>
      </div>
      ${docs.length ? `<h3 style="margin-top:14px">Documented access <span class="faint" style="text-transform:none;letter-spacing:0">(edit <span class="mono">agent.systems</span> in Git)</span></h3>
      <div class="scroll"><table class="tbl acc-tbl"><thead><tr><th>System</th><th>How</th><th>Scope</th><th>Where</th></tr></thead><tbody>
      ${docs.map((x) => `<tr><td><b>${esc(x.name)}</b></td><td>${esc(x.how)}</td><td class="faint">${esc(x.scope)}</td><td class="faint mono">${esc(x.where)}</td></tr>`).join("")}</tbody></table></div>` : ""}</div>`;
  }

  /* ---------- the page ---------- */
  const TABS = [["people", "People & roles"], ["directory", "Directory"], ["agent", ""], ["history", "History"]];
  PAGES.access = (p) => {
    if (S.me && !isAdmin()) return hero("Access", "", []) + `<div class="card"><div class="empty">Only administrators can see and change access. Your role is ${esc(roleName(S.me.role))}${S.me.ai ? `, and you can use ${esc(agentName())}` : ""}.</div></div>`;
    if (!A.data && !A.err) { if (S.me) load(); return hero("Access", "", []) + '<div class="card"><div class="empty">Loading…</div></div>'; }
    if (!A.data) return hero("Access", "", []) + `<div class="card"><div class="empty">${esc(A.err)}</div></div>`;
    const d = A.data, v = TABS.some(([t]) => t === p.v) ? p.v : "people";
    if (v === "directory" && d.signin.ldap && !A.dir && !A.dirBusy && !A.dirErr) setTimeout(loadDir, 0);
    const eff = d.people.map((x) => effective(x.login, x.groups.map((g) => g.name), x.breakglass)), n = (f) => eff.filter(f).length;
    return `<div class="tabs">${TABS.map(([t, l]) => `<a href="#/access${t === "people" ? "" : `?v=${t}`}" class="${t === v ? "on" : ""}">${esc(l || agentName())}</a>`).join("")}</div>
      ${hero("Access", `Who can use ICC and ${esc(agentName())}, and what ${esc(agentName())} can use.`, [
        [d.people.length, "people"], [n((e) => e.role === "admin"), "administrators"], [n((e) => e.ai), `can use ${esc(agentName())}`], [A.d.blocked.length, "blocked"], [A.d.discord.length, "Discord users"]])}
      ${A.err ? `<div class="card acc-err">${esc(A.err)}</div>` : ""}
      <div class="stack">${v === "people" ? peopleTab(d) : v === "directory" ? dirTab(d) : v === "agent" ? discordCard(d) + hostCards(d)
        : `<div class="card"><div class="title"><h2>History</h2><span class="faint mono">${esc(d.file)}</span></div>${histList(d.history)}</div>`}</div>`;
  };

  /* ---------- events ---------- */
  let st = null, seq = 0;
  function find() {
    clearTimeout(st); const q = A.q.trim();
    if (q.length < 2) { A.res = null; A.resErr = ""; seq++; const b = $("#acc-results"); if (b) b.innerHTML = ""; return; }
    st = setTimeout(async () => {
      const my = ++seq; let r = null, err = "";
      try { r = (await papi("GET", `/access/search?q=${encodeURIComponent(q)}`)).results; } catch (e) { err = e.message; }
      if (my !== seq) return;
      A.res = r; A.resErr = err; const b = $("#acc-results"); if (b) b.innerHTML = results();
    }, 250);
  }
  async function showMembers(dn) {
    A.mem = { dn, list: null }; rerender();
    try { const r = await papi("GET", `/access/members?dn=${encodeURIComponent(dn)}`); A.mem = { dn, list: r.members, more: r.more }; } catch (e) { A.mem = { dn, err: e.message }; }
    rerender();
  }
  const change = () => { rerender(); ICCEdit.paint(); };
  document.addEventListener("click", (e) => {
    if (current !== "access" || !A.d) return;
    const t = (a) => { const el = e.target.closest(`[data-acc-${a}]`); return el ? el.dataset["acc" + a[0].toUpperCase() + a.slice(1)] : null; };
    let v;
    if ((v = t("ai")) !== null) { const r = v === "else" ? A.d.default : A.d.rules[+v]; r.ai = !r.ai; return change(); }
    if ((v = t("del")) !== null) { A.d.rules.splice(+v, 1); return change(); }
    if ((v = t("pick")) !== null) { const x = A.res[+v]; setRule(x.type, x.type === "group" ? x.dn : x.login, x.type === "user" && rank(x.role) > 1 ? x.role : "operator", x.type === "user" ? x.ai || rank(x.role) < 2 : true); return change(); }
    if ((v = t("pai")) !== null) { const p = A.data.people.find((x) => x.login === v), ef = effective(v, p.groups.map((g) => g.name)); setRule("user", v, ef.role, !ef.ai); return change(); }
    if ((v = t("block")) !== null) { A.d.blocked = A.d.blocked.includes(v) ? A.d.blocked.filter((x) => x !== v) : [...A.d.blocked, v]; return change(); }
    if ((v = t("ddel")) !== null) { A.d.discord = A.d.discord.filter((x) => x.id !== v); return change(); }
    if ((v = t("ts")) !== null) { const s = A.d.disabledToolsets; A.d.disabledToolsets = s.includes(v) ? s.filter((x) => x !== v) : [...s, v]; return change(); }
    if (t("manual") !== null) { A.manual = !A.manual; return rerender(); }
    if (t("dir") !== null) return loadDir(true);
    if ((v = t("mem")) !== null) return showMembers(v);
  });
  document.addEventListener("input", (e) => {
    if (current !== "access") return;
    const id = e.target.id, m = { "acc-name": "name", "acc-dname": "dname", "acc-did": "did" }[id]; if (m) A.form[m] = e.target.value;
    if (id === "acc-q") { A.q = e.target.value; find(); }
    if (id === "acc-pq") { A.pq = e.target.value; const c = e.target.selectionStart; render(); const i = $("#acc-pq"); if (i) { i.focus(); i.setSelectionRange(c, c); } }
  });
  document.addEventListener("change", (e) => {
    if (current !== "access" || !A.d) return;
    if (e.target.id === "acc-type") { A.form.type = e.target.value; return rerender(); }
    const v = e.target.dataset.accRole; if (v === undefined) return;
    const r = v === "else" ? A.d.default : A.d.rules[+v]; r.role = e.target.value; if (rank(r.role) < 2) r.ai = false; change();
  });
  document.addEventListener("submit", (e) => {
    const f = e.target.closest("[data-acc-form]"); if (!f) return;
    e.preventDefault(); let err = "";
    if (f.dataset.accForm === "discord") {
      const id = A.form.did.trim();
      if (!/^\d{15,21}$/.test(id)) err = "A Discord user ID is a number of 17 to 20 digits.";
      else if (A.d.discord.some((x) => x.id === id)) err = "This Discord user is in the list.";
      else { A.d.discord.push({ id, name: A.form.dname.trim() || id, added: "", by: "" }); A.form.did = A.form.dname = ""; }
    } else {
      const n = A.form.name.trim();
      if (!n) err = "Type a name first.";
      else if (A.form.type === "user" && !/^[a-z0-9._@-]{1,64}$/i.test(n)) err = "Use the sign-in name, for example jdoe.";
      else if (A.d.rules.some((r) => r.type === A.form.type && norm(r.name) === norm(n))) err = "This one is in the list.";
      else { setRule(A.form.type, n, "operator", true); A.form.name = ""; }
    }
    const inp = f.querySelector(f.dataset.accForm === "discord" ? "#acc-did" : "#acc-name");
    if (err) { inp.setCustomValidity(err); inp.reportValidity(); inp.addEventListener("input", () => inp.setCustomValidity(""), { once: true }); return; }
    change();
  });
  window.addEventListener("hashchange", () => { if (location.hash.startsWith("#/access")) load(); });
  window.ICCAccess = { load };
})();
