/* ICC — Inventory › Networks: IPAM (VLAN map, DHCP scopes and usage, leases) from networks.yaml in Git plus the live
   state of the UniFi controllers. Drift can be pushed to UniFi (Git -> controller) or adopted into Git. */
"use strict";

S.ipam = null; S.ipamErr = null; S.ipamOpen = S.ipamOpen || {}; S.ipamSel = new Set(); S.ipamBusy = false;
async function loadIpam(fresh) {
  try { S.ipam = await papi("GET", `/ipam${fresh ? "?fresh=1" : ""}`); S.ipamErr = null; } catch (e) { S.ipamErr = e.message; }
}
const ipamRefresh = (fresh) => loadIpam(fresh).then(() => { if (current === "networks") render(); });
const typePill = (t) => `<span class="pill ip-${t}">${t}</span>`;
const vlanTxt = (v) => (v ? String(v) : "untagged");
const fmtV = (v) => (v === null || v === undefined || v === "" ? "—" : v === true ? "on" : v === false ? "off" : String(v));

function netStatus(n) {
  if (n.liveError) return `<span class="faint" title="${esc(n.liveError)}">no live data</span>`;
  if (!n.live) return `<span class="lvl l2"><i>!</i>not on controller</span>`;
  if (n.drift.length) return `<span class="lvl l1"><i>${n.drift.length}</i>drift</span>`;
  return `<span class="ip-ok">${dot("up")} in sync</span>`;
}

function leaseTable(n) {
  if (!n.leases.length) return '<div class="faint" style="padding:10px 14px">No clients, reservations or documented addresses in this subnet.</div>';
  return `<table class="tbl ip-leases"><thead><tr><th>IP</th><th>Name</th><th>Hostname</th><th>MAC</th><th>Device / uplink</th><th>Type</th></tr></thead><tbody>
    ${n.leases.map((l) => `<tr><td class="mono">${esc(l.ip)}</td><td>${l.node ? `<a data-node="${esc(l.node)}" style="cursor:pointer">${esc(l.name || l.node)}</a>` : esc(l.name || "—")}</td>
      <td class="mono faint">${esc(l.hostname || "")}</td><td class="mono">${esc(l.mac || "—")}</td>
      <td>${l.online === true ? dot("up", "online") : l.online === false ? dot("unknown", "offline") : ""} ${esc(l.device || (l.online === null ? "documented in inventory" : ""))}</td>
      <td>${typePill(l.type)}</td></tr>`).join("")}</tbody></table>`;
}

window.networksPage = () => {
  if (!S.ipam) {
    if (!S.ipamErr) ipamRefresh();
    return hero("Networks", "VLANs, subnets and DHCP scopes.", []) + `<div class="card">${S.ipamErr ? `<span class="bad-text">${esc(S.ipamErr)}</span>` : '<span class="faint">loading…</span>'}</div>`;
  }
  const d = S.ipam;
  if (!d.configured) {
    return hero("Networks", "IP address management: VLANs, subnets, DHCP scopes and reservations.", []) +
      `<div class="card"><p>No network plan yet. Create <span class="mono">${esc(d.path)}</span> with your UniFi controllers (see the <a href="#/docs?p=configuration.md">configuration docs</a>), then use <b>Adopt into Git</b> here to import the networks the controllers already have.</p></div>`;
  }
  const nets = d.networks.filter((n) => inSiteStrict(n.site));
  const changes = d.changes.filter((c) => nets.some((n) => n.id === c.network));
  const unplanned = d.unplanned.filter((u) => inSiteStrict(u.site));
  const leases = nets.reduce((a, n) => a + n.leases.filter((l) => l.online).length, 0);
  const scopes = nets.filter((n) => n.dhcp.enabled);
  const ctrl = d.controllers.filter((c) => inSiteStrict(c.site));
  let h = hero("Networks", `IP address management. The plan is <a href="${esc(d.url || "#/config")}" target="_blank" rel="noopener" class="mono">${esc(d.path)}</a> in Git; UniFi fills in live usage and differences show up as drift.`,
    [[nets.length, "networks"], [nets.filter((n) => n.vlan).length, "VLANs"], [scopes.length, "DHCP scopes"], [leases, "clients online"], [changes.length, "drift"]]);
  h += `<div class="ip-ctrl">${ctrl.map((c) => `<span class="pill">${sitePill(c.site)} UniFi ${esc(c.type === "unifi-os" ? "OS" : "Network")} · <span class="mono">${esc(c.url.replace(/^https?:\/\//, ""))}</span> · ${c.write ? "read/write" : "read-only"} ${c.error ? `<span class="bad-text" title="${esc(c.error)}">· unreachable</span>` : ""}</span>`).join("")}
    <span class="sp"></span><button class="ghost" id="ip-reload">${icon("refresh", "xs")} Refresh live data</button></div>`;
  for (const c of ctrl) if (c.error) h += `<div class="banner bad">${dot("down")}<span>Controller ${esc(c.id)}: ${esc(c.error)}</span></div>`;

  if (changes.length || unplanned.length) {
    const pend = changes.filter((c) => c.writable);
    h += `<div class="card ip-drift"><div class="title"><h2>Drift: Git plan vs UniFi</h2><span class="sp"></span>
      ${pend.length ? `<button class="primary" id="ip-push" ${S.ipamSel.size && !S.ipamBusy ? "" : "disabled"}>Push ${S.ipamSel.size || ""} to UniFi</button>` : ""}</div>
      <p class="faint" style="margin:0 0 8px">Tick what Git should enforce on the controller, or adopt the controller's value into Git. Nothing is ever deleted on UniFi.</p>
      ${changes.length ? `<table class="tbl"><thead><tr><th></th><th>Network</th><th>Setting</th><th>UniFi now</th><th>Git plan</th><th></th></tr></thead><tbody>
      ${changes.map((c) => `<tr><td>${c.writable ? `<input type="checkbox" data-ipsel="${esc(c.id)}" ${S.ipamSel.has(c.id) ? "checked" : ""}>` : ""}</td>
        <td><b>${esc(c.networkName)}</b></td><td>${esc(c.what)}</td><td class="mono">${esc(fmtV(c.from))}</td><td class="mono">${esc(fmtV(c.to))}</td>
        <td>${c.blocked ? `<span class="faint" title="${esc(c.blocked)}">locked</span>` : !c.writable ? '<span class="faint">read-only controller</span>' : ""}
          <button class="ghost xs" data-ipadopt="${esc(c.network)}">Adopt UniFi value</button></td></tr>`).join("")}</tbody></table>` : ""}
      ${nets.flatMap((n) => n.drift.filter((x) => x.key === "_res_unplanned").map((x) => `<div class="ip-note">${esc(n.name)}: reservation <b>${esc(x.name || x.mac)}</b> → <span class="mono">${esc(x.live)}</span> exists only in UniFi. <button class="ghost xs" data-ipadopt="${esc(n.id)}">Adopt into Git</button></div>`)).join("")}
      ${unplanned.length ? `<div class="ip-note">Only on the controller, not in Git: ${unplanned.map((u) => `<b>${esc(u.name)}</b> (VLAN ${esc(vlanTxt(u.vlan))}, <span class="mono">${esc(u.subnet || "")}</span>)`).join(", ")}. <button class="ghost xs" id="ip-adopt-new">Adopt into Git</button></div>` : ""}
    </div>`;
  }

  // VLAN map per site
  const sites = [...new Set(nets.map((n) => n.site))];
  for (const sid of sites) {
    const sn = nets.filter((n) => n.site === sid).sort((a, b) => a.vlan - b.vlan);
    h += `<div class="card pad0 ip-map"><div class="title" style="padding:12px 14px 0"><h2>${sitePill(sid)} VLAN map</h2><span class="faint">${plural(sn.length, "network")}</span></div>
      <table class="tbl"><thead><tr><th>VLAN</th><th>Network</th><th>Subnet</th><th>Gateway</th><th>DHCP scope</th><th>Scope usage</th><th>Addresses used</th><th>Status</th></tr></thead><tbody>
      ${sn.map((n) => {
        const pu = n.dhcp.size ? n.dhcp.used / n.dhcp.size : 0, au = n.hosts ? n.addrUsed / n.hosts : 0, open = S.ipamOpen[n.id];
        return `<tr class="ip-row ${open ? "on" : ""}" data-ipnet="${esc(n.id)}">
          <td><span class="vlan-tag">${esc(vlanTxt(n.vlan))}</span></td>
          <td><b>${esc(n.name)}</b>${n.purpose === "guest" ? ' <span class="pill">guest</span>' : ""}${n.desc ? `<div class="sub">${esc(n.desc)}</div>` : ""}</td>
          <td class="mono">${esc(n.subnet || "")}</td><td class="mono">${esc(n.gateway || "")}</td>
          <td>${n.dhcp.enabled ? `<span class="mono">${esc(n.dhcp.start)} – ${esc(String(n.dhcp.stop).split(".").pop())}</span>${n.dhcp.domain ? `<div class="sub">${esc(n.dhcp.domain)}</div>` : ""}` : '<span class="faint">DHCP off</span>'}</td>
          <td>${n.dhcp.enabled ? `${bar(pu)} <span class="ip-num">${n.dhcp.used} / ${n.dhcp.size}</span>` : ""}</td>
          <td>${bar(au)} <span class="ip-num">${n.addrUsed} / ${n.hosts}</span></td>
          <td>${netStatus(n)}${n.conflicts.length ? ` <span class="lvl l1" style="margin-left:8px" title="${esc(n.conflicts.join("\n"))}"><i>${n.conflicts.length}</i>conflict${n.conflicts.length > 1 ? "s" : ""}</span>` : ""}</td></tr>
          ${open ? `<tr class="ip-detail"><td colspan="8">${n.conflicts.length ? `<div class="ip-conf">${n.conflicts.map((c) => `<div>${dot("warn")} ${esc(c)}</div>`).join("")}</div>` : ""}${leaseTable(n)}</td></tr>` : ""}`;
      }).join("")}</tbody></table></div>`;
  }
  h += `<p class="faint" style="font-size:12px">Types: <b>dynamic</b> = DHCP lease from the pool · <b>reserved</b> = fixed IP (DHCP reservation) · <b>static</b> = address outside the pool, set on the device or documented in the inventory. Live data is cached 30 s.</p>`;
  return h;
};

document.addEventListener("click", async (e) => {
  if (current !== "networks") return;
  const sel = e.target.closest("input[data-ipsel]");
  if (sel) { sel.checked ? S.ipamSel.add(sel.dataset.ipsel) : S.ipamSel.delete(sel.dataset.ipsel); return render(); }
  if (e.target.closest("#ip-reload")) { e.preventDefault(); S.ipamSel.clear(); return ipamRefresh(true); }
  const row = e.target.closest("tr[data-ipnet]");
  if (row && !e.target.closest("a,button,input")) { S.ipamOpen[row.dataset.ipnet] = !S.ipamOpen[row.dataset.ipnet]; return render(); }
  const ad = e.target.closest("[data-ipadopt]"), adn = e.target.closest("#ip-adopt-new");
  if (ad || adn) {
    e.preventDefault();
    const what = ad ? `the live UniFi values of “${ad.dataset.ipadopt}”` : "the networks that exist only on the controller";
    if (!confirm(`Write ${what} into the Git plan (networks.yaml)? This is a Git commit; nothing changes on UniFi.`)) return;
    try { await papi("POST", "/ipam/adopt", ad ? { networks: [ad.dataset.ipadopt] } : { networks: [], unplanned: true }); toastMsg("Adopted into Git."); }
    catch (er) { toastMsg(er.message, true); }
    S.ipamSel.clear(); return ipamRefresh(true);
  }
  if (e.target.closest("#ip-push")) {
    e.preventDefault();
    const pick = S.ipam.changes.filter((c) => S.ipamSel.has(c.id));
    const list = pick.map((c) => `• ${c.networkName}: ${c.what} ${fmtV(c.from)} → ${fmtV(c.to)}`).join("\n");
    if (!pick.length || !confirm(`Push these ${pick.length} change(s) to UniFi now?\n\n${list}\n\nThis changes the live network. It is logged in the changelog.`)) return;
    S.ipamBusy = true; render();
    try {
      const r = await papi("POST", "/ipam/apply", { ids: pick.map((c) => c.id), confirm: true });
      const bad = r.results.filter((x) => !x.ok);
      toastMsg(bad.length ? `${r.results.length - bad.length} applied, ${bad.length} failed: ${bad[0].msg}` : `${r.results.length} change(s) pushed to UniFi.`, !!bad.length);
    } catch (er) { toastMsg(er.message, true); }
    S.ipamBusy = false; S.ipamSel.clear(); return ipamRefresh(true);
  }
}, true);

function toastMsg(msg, bad) {
  if (typeof window.toast === "function") return window.toast(msg, bad);
  const t = document.createElement("div"); t.className = `ip-toast ${bad ? "bad" : ""}`; t.textContent = msg;
  document.body.appendChild(t); setTimeout(() => t.remove(), 6000);
}
