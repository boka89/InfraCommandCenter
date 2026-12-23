/* ICC — AI chat workspace (Hermes Agent), modelled on Open WebUI "Folders & Projects":
   nested folders (a folder = project: its instructions act as system prompt for its chats, inherited by
   subfolders), chats grouped by date, pin / archive / rename / move (menu or drag & drop) / delete,
   full-text search, unread markers, live run card (what the agent is doing now, its plan, a step timeline
   with results, elapsed timers), optimistic send, finish toasts, stop.
   Folders + instructions: Git (settings/hermes/<login>.yaml). Transcripts: ICC data volume.
   Loaded after app.js + portal.js (uses S, $, esc, icon, md, mdBlock, papi, streamJob, fmtDT, render …). */
"use strict";

S.hx = { folders: [], chats: [], loaded: false, chat: null, q: "", qIds: null, draft: "",
  open: (() => { try { return JSON.parse(localStorage.getItem("hxOpen")) || {}; } catch (_) { return {}; } })() };
const hxR = () => route().params;
const go = (h) => { S.forceRender = true; location.hash = h; };
const fById = (id) => S.hx.folders.find((f) => f.id === id);
const fKids = (id) => S.hx.folders.filter((f) => (f.parent || null) === (id || null)).sort((a, b) => a.name.localeCompare(b.name));
const fPath = (id) => { const out = []; let f = fById(id); while (f && out.length < 10) { out.unshift(f); f = fById(f.parent); } return out; };
const fSub = (id) => [id, ...fKids(id).flatMap((k) => fSub(k.id))];
const visible = (c) => !S.hx.q || c.title.toLowerCase().includes(S.hx.q.toLowerCase()) || !!(S.hx.qIds && S.hx.qIds.has(c.id));

async function hxLoad() {
  try { const d = await papi("GET", "/hermes/chats"); S.hx.folders = d.folders; S.hx.chats = d.chats; S.hx.loaded = true; S.hx.err = null; }
  catch (e) { S.hx.err = e.message; S.hx.loaded = true; }
}
async function hxLoadChat(id) {
  try { S.hx.chat = await papi("GET", `/hermes/chats/${id}`); const m = S.hx.chats.find((c) => c.id === id); if (m) m.unread = false; }
  catch (e) { S.hx.chat = { id, missing: e.message }; }
}

/* ---------------- sidebar ---------------- */
function chatItem(c, depth = 0) {
  const on = hxR().c === c.id, n = c.now;
  const mark = c.running ? `<span class="hx-busy" title="${esc(n ? n.doing : AGENT() + " is working")}"><span class="spin xs"></span>${n && n.since ? `<span data-since="${n.since}"></span>` : ""}</span>`
    : c.state === "input" ? `<span class="sdot need" title="${esc(AGENT())} needs your input"></span>` : c.unread ? '<span class="hx-unread" title="New answer"></span>' : "";
  return `<div class="hx-item ${on ? "on" : ""} ${c.running ? "live" : ""}" draggable="true" data-drag-chat="${c.id}" style="padding-left:${10 + depth * 14}px">
    <a href="#/hermes?c=${c.id}" class="hx-t" title="${esc(c.title)}">${c.pinned ? icon("pin", "xs0") : ""}${esc(c.title)}</a>
    ${mark}
    <button class="hx-dots" data-menu-chat="${c.id}" aria-label="Chat actions">${icon("dots")}</button></div>`;
}
function folderNode(f, depth) {
  const open = !!S.hx.open[f.id], sub = fSub(f.id);
  const chats = S.hx.chats.filter((c) => c.folder === f.id && !c.archived && visible(c));
  const unread = S.hx.chats.filter((c) => sub.includes(c.folder) && c.unread && !c.archived).length;
  const on = hxR().f === f.id;
  return `<div class="hx-folder ${on ? "on" : ""}" draggable="true" data-drag-folder="${f.id}" data-drop-folder="${f.id}" style="padding-left:${6 + depth * 14}px">
      <button class="hx-tw" data-toggle="${f.id}" aria-label="${open ? "Collapse" : "Expand"}">${icon(open ? "chevron" : "chevright")}</button>
      <a href="#/hermes?f=${f.id}" class="hx-t">${icon("folder")}<span>${esc(f.name)}</span>${f.instructions ? '<span class="hx-proj" title="Has instructions (project)">P</span>' : ""}</a>
      ${unread ? `<span class="hx-badge">${unread}</span>` : ""}
      <button class="hx-dots" data-menu-folder="${f.id}" aria-label="Folder actions">${icon("dots")}</button></div>
    ${open ? fKids(f.id).map((k) => folderNode(k, depth + 1)).join("") + chats.map((c) => chatItem(c, depth + 1)).join("") : ""}`;
}
function dateGroups(list) {
  const today = dayKey(Date.now()), yest = dayKey(Date.now() - 864e5), g = {};
  for (const c of list) {
    const d = dayKey((c.updated || 0) * 1000), age = Date.now() / 1000 - (c.updated || 0);
    const k = d === today ? "Today" : d === yest ? "Yesterday" : age < 7 * 86400 ? "Previous 7 days" : age < 30 * 86400 ? "Previous 30 days" : "Older";
    (g[k] ||= []).push(c);
  }
  return ["Today", "Yesterday", "Previous 7 days", "Previous 30 days", "Older"].filter((k) => g[k]).map((k) => [k, g[k]]);
}
const SYSF = { alarms: ["bell", "Alarms", "alarm fixes"], tasks: ["planner", "Planner runs", "Planner tasks run by the AI"] };
function sysFolders() {
  const out = Object.entries(SYSF).map(([id, [ic, name]]) => {
    const cs = S.hx.chats.filter((c) => c.folder === id && !c.archived);
    if (!cs.length && id === "tasks") return "";
    const run = cs.filter((c) => c.running).length, unread = cs.filter((c) => c.unread).length;
    return `<div class="hx-folder sys ${hxR().f === id ? "on" : ""}"><a href="#/hermes?f=${id}" class="hx-t">${icon(ic)}<span>${name}</span></a>
      ${run ? `<span class="sdot busy" title="${run} running"></span>` : ""}${unread ? `<span class="hx-badge">${unread}</span>` : `<span class="faint hx-cnt">${cs.length}</span>`}</div>`;
  }).join("");
  return out ? `<div class="hx-h">Runs</div>${out}` : "";
}
function sysFolderPage(id) {
  const [ic, name, what] = SYSF[id];
  const cs = S.hx.chats.filter((c) => c.folder === id && !c.archived).sort((a, b) => b.created - a.created);
  const n = (r) => cs.filter((c) => c.result === r).length;
  return `<header class="hx-head"><span class="hx-title">${icon(ic)} ${name}</span><span class="sp"></span><span class="faint">${cs.length} ${what}</span></header>
    <div class="hx-folderpage">
      ${id === "alarms" ? `<div class="hx-runstats"><span>${resultPill("resolved")} ${n("resolved")}</span><span>${resultPill("partial")} ${n("partial")}</span><span>${resultPill("needs")} ${n("needs")}</span><span>${resultPill("failed")} ${n("failed")}</span></div>` : ""}
      <section class="card pad0">${cs.length ? `<table class="tbl hx-runs"><thead><tr><th></th><th>${id === "alarms" ? "Alarm" : "Task"}</th><th>Started</th><th>Duration</th><th>Result</th></tr></thead><tbody>
        ${cs.map((c) => `<tr data-href="#/hermes?c=${c.id}"><td>${c.running ? '<span class="sdot busy"></span>' : c.unread ? '<span class="sdot ok" title="not read yet"></span>' : ""}</td>
          <td><a href="#/hermes?c=${c.id}"><b>${esc(c.title.replace(/^Alarm: /, ""))}</b></a></td><td class="faint">${esc(fmtDT(new Date(c.created * 1000).toISOString()))}</td>
          <td class="faint">${c.running ? "running…" : esc(durTxt(c.duration))}</td><td>${c.running ? '<span class="faint">working</span>' : resultPill(c.result) || '<span class="faint">—</span>'}</td></tr>`).join("")}</tbody></table>`
        : `<div class="empty">Nothing yet. Use <b>Check &amp; fix with ${esc(AGENT())}</b> on an alarm; the diagnosis, the fix and the result land here.</div>`}</section></div>`;
}
document.addEventListener("click", (e) => { const tr = e.target.closest("tr[data-href]"); if (tr && !e.target.closest("a")) { e.preventDefault(); go(tr.dataset.href); } }, true);
function sideHtml() {
  if (!S.hx.loaded) return '<div class="faint" style="padding:12px">loading…</div>';
  const live = S.hx.chats.filter((c) => !c.archived && visible(c));
  const pinned = live.filter((c) => c.pinned), loose = live.filter((c) => !c.folder && !c.pinned);
  const arch = S.hx.chats.filter((c) => c.archived && visible(c));
  return `<div class="hx-top"><button class="primary" id="hx-new">${icon("plus")}New chat</button><button class="ghost" id="hx-newfolder" title="New folder">${icon("folderplus")}</button></div>
    <label class="hx-search">${icon("search")}<input type="search" id="hx-q" placeholder="Search chats…" value="${esc(S.hx.q)}"></label>
    <div class="hx-list" id="hx-list">
      ${pinned.length ? `<div class="hx-h">Pinned</div>${pinned.map((c) => chatItem(c)).join("")}` : ""}
      ${sysFolders()}
      <div class="hx-h" data-drop-folder="">Folders</div>
      ${fKids(null).map((f) => folderNode(f, 0)).join("") || '<div class="hx-empty">No folders yet. A folder with instructions works as a project.</div>'}
      ${dateGroups(loose).map(([k, cs]) => `<div class="hx-h" data-drop-folder="">${k}</div>${cs.map((c) => chatItem(c)).join("")}`).join("") || (S.hx.q ? '<div class="hx-empty">No chats match.</div>' : "")}
      ${arch.length ? `<button class="hx-h hx-arch" id="hx-arch">${icon(S.hx.showArch ? "chevron" : "chevright")}Archived (${arch.length})</button>${S.hx.showArch ? arch.map((c) => chatItem(c)).join("") : ""}` : ""}
    </div>`;
}

/* ---------------- main pane ---------------- */
function downBanner() {
  if (!(ICC().features || {}).hermes) return `<div class="banner hint">${icon("hermes")}<span><b>No AI agent is set up yet.</b> ICC works without one. To chat, run Planner tasks and check alarms with AI, connect a Hermes Agent (ICC_HERMES_URL), see docs/ai-hermes.md.</span></div>`;
  return S.hHealth && !S.hHealth.ok ? `<div class="banner bad">${dot("down")}<span><b>${esc(AGENT())} is not reachable</b> (${esc(S.hHealth.error || "no answer")}). ICC talks to the Hermes Agent API server (ICC_HERMES_URL); messages can't be sent until it answers. See docs/ai-hermes.md.</span></div>` : "";
}
function composer(ph) {
  const ms = (S.hx.chat && S.hx.chat.messages) || [], last = ms[ms.length - 1];
  const busy = (hxR().c || S.hx.chat?.id === "_new") && LIVE(last);
  const down = S.hHealth && !S.hHealth.ok;
  return `<form id="hx-form" class="hx-composer"><textarea id="hx-in" rows="1" placeholder="${esc(ph)}">${esc(S.hx.draft)}</textarea>
    ${busy ? `<button type="button" class="stop-btn" id="hx-stop" ${last.job ? "" : "disabled"} title="Stop ${esc(AGENT())}">${icon("stop")}Stop</button>` : `<button class="primary" type="submit" id="hx-send" ${down ? "disabled" : ""} aria-label="Send">${icon("send")}</button>`}</form>
    <div class="hx-foot faint" id="hx-foot">Enter to send · Shift+Enter new line · ${esc(AGENT())} has full infrastructure access; config changes are committed to Git under your name.</div>`;
}
function crumbs(fid) {
  const p = fPath(fid);
  return p.length ? `<span class="hx-crumbs">${icon("folder")}${p.map((f) => `<a href="#/hermes?f=${f.id}">${esc(f.name)}</a>`).join('<span class="faint">/</span>')}</span>` : '<span class="faint">No folder</span>';
}
const RESULT = { resolved: ["ok", "up", "Resolved"], partial: ["warn", "warn", "Partly resolved"], failed: ["bad", "down", "Not resolved"], needs: ["need", "need", "Needs you"] };
const resultPill = (r) => (RESULT[r] ? `<span class="res-pill ${RESULT[r][0]}"><span class="dot ${RESULT[r][1]}"></span>${RESULT[r][2]}</span>` : "");
const durTxt = (s) => (s == null ? "" : s < 90 ? `${Math.round(s)} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(1)} h`);
/* elapsed clock for live elements: <span data-since="<epoch s>">, updated every second by the ticker below */
const elap = (sec) => { sec = Math.max(0, Math.floor(sec)); const h = Math.floor(sec / 3600), m = Math.floor(sec / 60) % 60, x = sec % 60; return h ? `${h}h ${String(m).padStart(2, "0")}m` : m ? `${m}m ${String(x).padStart(2, "0")}s` : `${x}s`; };
function tick() { const now = Date.now() / 1000; document.querySelectorAll("[data-since]").forEach((el) => { el.textContent = elap(now - +el.dataset.since); }); }
setInterval(tick, 1000);
const LIVE = (m) => ["sending", "queued", "running"].includes(m && m.status);
/* tool -> icon + human label */
const TOOLS = [[/^(terminal|execute_code|process)/, "terminal", "Running a command"], [/^browser/, "globe", "Using the browser"], [/^web_/, "globe", "Reading the web"],
  [/^(read_file|search_files)/, "file", "Reading files"], [/^(write_file|patch)/, "edit", "Editing files"], [/^skill/, "book", "Using a skill"],
  [/^(delegate_task|subagent)/, "users", "Working with a sub-agent"], [/^todo/, "planner", "Updating the plan"], [/^(memory|context_notes)/, "book", "Taking notes"],
  [/^vision/, "eye", "Looking at an image"], [/^tool_(call|search|describe)/, "plug", "Using a connected tool"]];
const toolInfo = (t) => { const x = TOOLS.find(([re]) => re.test(t || "")); return x ? { ic: x[1], label: x[2] } : { ic: "play", label: `Using ${t}` }; };
Object.assign(ICON_PATHS, {
  terminal: "M4 5h16v14H4z M7.5 9.5l3 2.5-3 2.5 M12.5 15h4", globe: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z M3 12h18 M12 3c2.5 2.6 3.7 5.6 3.7 9s-1.2 6.4-3.7 9c-2.5-2.6-3.7-5.6-3.7-9S9.5 5.6 12 3z",
  file: "M6 3h8l4 4v14H6z M14 3v4h4 M9 12h6 M9 16h6", book: "M5 4.5A1.5 1.5 0 0 1 6.5 3H19v16H6.5A1.5 1.5 0 0 0 5 20.5z M5 20.5A1.5 1.5 0 0 0 6.5 22H19v-3",
  users: "M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7z M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6 M16 4.5a3.5 3.5 0 0 1 0 6.5 M18 14c1.9.8 3 2.9 3 6",
  eye: "M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z", plug: "M9 3v5 M15 3v5 M6 8h12v3a6 6 0 0 1-12 0z M12 17v4",
  down: "M6 9l6 6 6-6" });
function stepRow(x) {
  const st = x.ok === false ? "bad" : x.ok ? "ok" : "run", ti = toolInfo(x.tool);
  const head = `<i class="mk ${st}"></i>${icon(ti.ic, "st-ic")}<span class="st-tool">${esc(x.tool)}</span><span class="st-prev">${esc(x.preview || "")}</span>
    <span class="st-dur">${st === "run" && x.t ? `<span data-since="${x.t}"></span>` : +x.dur >= 1 ? esc(durTxt(+x.dur)) : ""}</span>`;
  return x.out ? `<li class="${st}"><details><summary>${head}</summary><pre class="st-out">${esc(x.out)}</pre></details></li>` : `<li class="${st}"><div class="st-row">${head}</div></li>`;
}
const TODO_ST = { completed: ["ok", "done"], in_progress: ["run", "doing"], pending: ["", "backlog"], cancelled: ["skip", "stop"] };
function planHtml(todos, live) {
  if (!todos || !todos.length) return "";
  const done = todos.filter((t) => t.status === "completed").length;
  return `<div class="run-plan"><div class="run-sub"><b>Plan</b><span class="faint">${done} of ${todos.length} done</span><span class="run-bar"><i style="width:${Math.round((100 * done) / todos.length)}%"></i></span></div>
    <ul class="plan">${todos.map((t) => { const [c, ic] = TODO_ST[t.status] || TODO_ST.pending; return `<li class="${c}">${t.status === "in_progress" && live ? '<span class="spin xs"></span>' : icon(ic, "pl-ic")}<span>${esc(t.text)}</span></li>`; }).join("")}</ul></div>`;
}
function runCard(m) {
  const st = m.steps || [], fails = st.filter((x) => x.ok === false).length;
  const cnt = `${st.length} step${st.length === 1 ? "" : "s"}${fails ? ` · ${fails} failed` : ""}`;
  if (LIVE(m)) {
    const cur = st.length && !("ok" in st[st.length - 1]) ? st[st.length - 1] : null;
    const doing = m.status === "sending" ? "Sending" : m.status === "queued" ? "Queued, waiting for the agent" : cur ? toolInfo(cur.tool).label : m.text ? "Writing the answer" : "Thinking";
    const shown = S.hx.allSteps ? st : st.slice(-6), hidden = st.length - shown.length;
    return `<div class="run live" id="hx-run">
      <div class="run-h"><span class="spin"></span><span class="run-doing"><b>${esc(doing)}</b>${cur && cur.preview ? `<span class="run-prev">${esc(cur.preview)}</span>` : ""}</span>
        <span class="run-meta">${st.length ? `${cnt} · ` : ""}<span data-since="${m.started || m.ts || Date.now() / 1000}">${elap(Date.now() / 1000 - (m.started || m.ts || Date.now() / 1000))}</span></span></div>
      ${!cur && !m.text && m.thinking ? `<div class="run-think">${esc(m.thinking)}</div>` : ""}
      ${planHtml(m.todos, true)}
      ${st.length ? `<ol class="stl">${hidden ? `<li class="more"><button class="linkish" id="hx-allsteps">${hidden} earlier step${hidden === 1 ? "" : "s"}</button></li>` : ""}${shown.map(stepRow).join("")}</ol>` : ""}
    </div>`;
  }
  if (!st.length && !(m.todos || []).length) return "";
  const took = m.duration != null ? `Worked for ${durTxt(m.duration)} · ` : "";
  return `<details class="run done"><summary>${icon("chevright", "run-tw")}<span>${took}${cnt}</span>${(m.todos || []).length ? `<span class="faint">· plan ${m.todos.filter((t) => t.status === "completed").length}/${m.todos.length}</span>` : ""}</summary>
    ${planHtml(m.todos)}<ol class="stl">${st.map(stepRow).join("")}</ol></details>`;
}
const whenTxt = (ts) => (ts ? fmtDT(new Date(ts * 1000).toISOString()) : "");
function msgHtml(m) {
  if (m.role === "user" && m.system) return `<div class="msg sys"><div class="bubble">${mdBlock(m.text)}</div></div>`;
  if (m.role === "user") return `<div class="msg me"><div class="bubble">${md(m.text)}</div>${m.ts ? `<div class="hx-meta faint">${esc(whenTxt(m.ts))}</div>` : ""}</div>`;
  const live = LIVE(m);
  const body = m.text ? mdBlock(m.text) : live ? "" : m.status === "completed" ? '<span class="faint">(no answer text)</span>' : "";
  const meta = [m.status && !["completed", "running", "queued", "sending"].includes(m.status) ? `<span class="hx-st ${esc(m.status)}">${esc(m.status)}</span>` : "",
    !live && m.ts ? esc(whenTxt(m.finished || m.ts)) : "", m.job ? `<a href="#" data-joblog="${esc(m.job)}">log</a>` : ""].filter(Boolean).join(" · ");
  return `<div class="msg bot ${live ? "is-live" : ""}" ${live ? `id="hx-live" data-job="${esc(m.job || "")}"` : ""}>${m.result ? `<div>${resultPill(m.result)}</div>` : ""}
    ${runCard(m)}<div class="bubble">${body}${m.error ? `<div class="bad-text">${esc(m.error)}</div>` : ""}</div>${live ? `<div id="hx-ask">${askHtml((S.hermes.find((x) => x.id === m.job) || {}).input)}</div>` : ""}
    ${meta ? `<div class="hx-meta faint">${meta}</div>` : ""}</div>`;
}
function askHtml(inp) {
  if (!inp) return "";
  const appr = inp.kind === "approval";
  return `<div class="hx-ask"><div class="hx-ask-h"><span class="sdot need"></span><b>${esc(AGENT())} ${appr ? "asks for approval" : "needs your input"}</b></div>
    ${inp.question ? `<div class="hx-ask-q">${appr ? `<code>${esc(inp.question)}</code>` : mdBlock(inp.question)}</div>` : ""}
    ${inp.choices && inp.choices.length ? `<div class="hx-ask-c">${inp.choices.map((c) => `<button class="${appr && c === "deny" ? "ghost danger" : "ghost"}" data-answer="${esc(c)}">${esc(c)}</button>`).join("")}</div>` : ""}
    ${appr ? "" : `<div class="hx-ask-f"><input id="hx-ans" placeholder="Type your answer…" autocomplete="off"><button class="primary" id="hx-ans-send">Send</button></div>`}</div>`;
}
function paintInput(inp) { const el = $("#hx-ask"); if (el) el.innerHTML = askHtml(inp); }
async function hxAnswer(ans) {
  const live = $("#hx-live"); if (!live || !ans) return;
  try { await papi("POST", `/hermes/jobs/${live.dataset.job}/answer`, { answer: ans }); paintInput(null); const j = S.hermes.find((x) => x.id === live.dataset.job); if (j) j.input = null; loadHermes(); }
  catch (e) { alert(e.message); }
}
document.addEventListener("click", (e) => {
  const a = e.target.closest("[data-answer]"); if (a) { e.preventDefault(); return hxAnswer(a.dataset.answer); }
  if (e.target.closest("#hx-ans-send")) { e.preventDefault(); return hxAnswer(($("#hx-ans")?.value || "").trim()); }
}, true);
document.addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.id === "hx-ans") { e.preventDefault(); hxAnswer(e.target.value.trim()); } }, true);

function mainHtml() {
  const r = hxR();
  if (r.c || (S.hx.chat && S.hx.chat.id === "_new")) {
    const c = S.hx.chat;
    if (!c || (r.c && c.id !== r.c)) return '<div class="hx-center faint">loading…</div>';
    if (c.missing) return `<div class="hx-center"><span class="bad-text">${esc(c.missing)}</span></div>`;
    const lastM = c.messages[c.messages.length - 1] || {};
    return `<header class="hx-head"><button class="hx-title" id="hx-rename" title="Rename">${esc(c.title)}</button>${SYSF[c.folder] ? `<a class="faint" href="#/hermes?f=${c.folder}">${icon(SYSF[c.folder][0], "xs")} ${SYSF[c.folder][1]}</a>` : crumbs(c.folder)}${resultPill(lastM.result)}<span class="sp"></span>
        <button class="ghost sm" data-chat-act="pin">${icon("pin")}${c.pinned ? "Unpin" : "Pin"}</button>
        <button class="ghost sm" data-menu-chat="${c.id}" data-move-only="1">${icon("folder")}Move</button>
        <button class="ghost sm" data-chat-act="archive">${icon("archive")}${c.archived ? "Unarchive" : "Archive"}</button>
        <button class="ghost sm danger" data-chat-act="delete" aria-label="Delete chat">${icon("trash")}</button></header>
      ${downBanner()}
      <button class="hx-jump" id="hx-jump" hidden>${icon("down")}New activity</button>
      <div class="hx-msgs" id="hx-msgs">${c.messages.length ? c.messages.map(msgHtml).join("") : `<div class="hx-center faint">Ask ${esc(AGENT())} anything about the infrastructure.${c.folder && fPath(c.folder).some((f) => f.instructions) ? " This folder's instructions apply." : ""}</div>`}</div>
      ${composer(`Message ${AGENT()}…`)}`;
  }
  if (r.f && SYSF[r.f]) return sysFolderPage(r.f);
  if (r.f) {
    const f = fById(r.f);
    if (!f) return '<div class="hx-center faint">Folder not found.</div>';
    const sub = fSub(f.id), chats = S.hx.chats.filter((c) => sub.includes(c.folder) && !c.archived).sort((a, b) => b.updated - a.updated);
    return `<header class="hx-head"><span class="hx-title">${icon("folder")} ${esc(f.name)}</span>${fPath(f.parent).length ? crumbs(f.parent) : ""}<span class="sp"></span>
        <button class="ghost sm" data-folder-act="newchat">${icon("plus")}New chat here</button><button class="ghost sm" data-folder-act="sub">${icon("folderplus")}Subfolder</button>
        <button class="ghost sm" data-folder-act="rename">${icon("edit")}Rename</button><button class="ghost sm danger" data-folder-act="delete" aria-label="Delete folder">${icon("trash")}</button></header>
      <div class="hx-folderpage">
        <section class="card"><div class="title"><h2>Instructions</h2><span class="faint">system prompt for every chat in this folder and its subfolders</span></div>
          <textarea id="hx-ins" data-fid="${esc(f.id)}" rows="7" placeholder="e.g. You are working on the branch office. Always check the firewall first. Answer in German.">${esc(S.hx.ins && S.hx.ins.fid === f.id ? S.hx.ins.text : f.instructions || "")}</textarea>
          <div class="faint" style="margin-top:8px">Save (bottom right) stores it in Git: ${esc((ICC().repo || {}).settings || "settings")}/hermes/${esc(S.me?.user || "")}.yaml</div></section>
        <section class="card"><div class="title"><h2>Chats (${chats.length})</h2></div>
          ${chats.length ? `<ul class="list">${chats.map((c) => `<li><a href="#/hermes?c=${c.id}" style="flex:1"><b>${esc(c.title)}</b></a><span class="faint">${fPath(c.folder).slice(fPath(f.id).length).map((x) => esc(x.name)).join(" / ")}</span><span class="when">${esc(fmtDT(c.updated * 1000))}</span></li>`).join("")}</ul>` : '<div class="empty">No chats in this folder yet.</div>'}</section>
      </div>`;
  }
  const n = S.hx.chats.length;
  return `${downBanner()}<div class="hx-hello"><h1>What should ${esc(AGENT())} do?</h1>
      <p class="muted">An AI operator with memory, skills and full access to your infrastructure. ${n ? `${n} chat${n === 1 ? "" : "s"} so far.` : ""}</p>
      ${S.hx.newFolder ? `<p>New chat in ${crumbs(S.hx.newFolder)} <a href="#" id="hx-nofolder">(no folder)</a></p>` : ""}
      <div class="hx-sugg">${["What needs attention right now?", "Summarise what changed this week", "Check backups on all sites", "What is waiting on people in the Planner?"].map((t) => `<button class="ghost" data-sugg="${esc(t)}">${esc(t)}</button>`).join("")}</div></div>
    ${composer(`Message ${AGENT()}…`)}`;
}

/* ---------------- status strip: chats where the AI is busy, waits for you, or has an unread answer ---------------- */
const HX_ST = { input: ["need", "Needs you"], working: ["busy", "Working"], ready: ["ok", "Ready"] };
function stripHtml() {
  const mine = S.hx.chats.filter((c) => !c.archived && HX_ST[c.state]).map((c) => {
    const j = S.hermes.find((x) => x.chat === c.id && (x.status === "running" || x.status === "queued"));
    const sub = c.state === "input" ? (j && j.input ? (j.input.kind === "approval" ? "approve a command" : "answer a question") : c.asks ? "asks you something" : "run failed, take a look")
      : c.state === "working" ? (c.now ? c.now.doing : "working") : "answer ready";
    return { href: `#/hermes?c=${c.id}`, title: c.title, st: c.state, sub, since: c.state === "working" ? (c.now && c.now.since) || (j && (j.started || j.created)) : null, t: c.updated, on: hxR().c === c.id };
  });
  const runs = S.hermes.filter((j) => j.kind !== "chat" && !j.chat && (j.status === "running" || j.status === "queued")).map((j) => ({
    job: j.id, title: j.title, st: j.input ? "input" : "working", sub: `${j.kind === "alarm" ? "alarm fix" : "Planner task"} · ${j.input ? "answer a question" : j.status}`, since: j.started || j.created, t: j.created }));
  const all = [...mine, ...runs].sort((a, b) => ["input", "working", "ready"].indexOf(a.st) - ["input", "working", "ready"].indexOf(b.st) || b.t - a.t);
  if (!all.length) return `<div class="hx-strip empty"><span class="faint">${esc(AGENT())} is idle. Running work shows up here live.</span></div>`;
  return `<div class="hx-strip">${all.map((x) => `<a class="hx-chip ${x.st} ${x.on ? "on" : ""}" ${x.href ? `href="${x.href}"` : `href="#" data-job="${esc(x.job)}"`} title="${esc(HX_ST[x.st][1])}">
      ${x.st === "working" ? '<span class="spin xs"></span>' : `<span class="sdot ${HX_ST[x.st][0]}"></span>`}<span class="hx-chip-t"><b>${esc(x.title)}</b><small>${x.since ? `<span data-since="${x.since}">${elap(Date.now() / 1000 - x.since)}</span> · ` : ""}${esc(x.sub)}</small></span></a>`).join("")}</div>`;
}
function paintStrip() { const el = $("#hx-strip-wrap"); if (el) { el.innerHTML = stripHtml(); tick(); } }
window.hxTick = () => { if (current === "hermes") paintStrip(); };
window.hxStatusChanged = async () => {
  await hxLoad(); paintStrip(); paintSide();
  const live = $("#hx-live");
  if (live) { const j = S.hermes.find((x) => x.id === live.dataset.job); paintInput(j ? j.input : null); }
};
/* a run finished: toast when the user is not looking at that chat */
window.hxFinished = (j) => {
  if (j.kind === "chat" && !j.chat) return;
  if (current === "hermes" && j.chat && hxR().c === j.chat && document.visibilityState === "visible") return;
  const ok = j.status === "completed", href = j.chat ? `#/hermes?c=${j.chat}` : "";
  const t = document.createElement("div");
  t.className = `hx-toast ${ok ? "" : "bad"}`;
  t.innerHTML = `<span class="dot ${ok ? "up" : j.status === "cancelled" ? "stopped" : "down"}"></span><span class="hx-toast-t"><b>${esc(AGENT())} ${ok ? "finished" : j.status}</b><small>${esc(j.title || "")}</small></span>
    ${href ? `<a class="btn ghost sm" href="${href}">Open</a>` : j.id ? `<a class="btn ghost sm" href="#" data-job="${esc(j.id)}">Open</a>` : ""}<button class="ghost sm" aria-label="Dismiss">${icon("plus", "x45")}</button>`;
  t.addEventListener("click", (e) => { if (e.target.closest("a,button")) setTimeout(() => t.remove(), 50); });
  ($("#hx-toasts") || document.body.appendChild(Object.assign(document.createElement("div"), { id: "hx-toasts" }))).appendChild(t);
  setTimeout(() => t.classList.add("out"), 12000); setTimeout(() => t.remove(), 12600);
  if (current === "hermes") hxRefreshSide();
};
/* tab title: how many AI threads are working */
const BASE_TITLE = document.title;
window.hxTitle = () => { const n = S.hermes.filter((j) => j.status === "running" || j.status === "queued").length; document.title = n ? `(${n} working) ${BASE_TITLE}` : BASE_TITLE; };

PAGES.hermes = () => {
  if (S.me && !S.me.ai) return hero(esc(AGENT()), "", []) + `<div class="card"><div class="empty">You have no access to ${esc(AGENT())}. An administrator can grant it on the Access page.</div></div>`;
  if (!S.hx.loaded) hxLoad().then(() => { if (current === "hermes") { S.forceRender = true; render(); } });
  return `<div class="hx-page"><div id="hx-strip-wrap">${S.hx.loaded ? stripHtml() : ""}</div><div class="hx" id="hx"><aside class="hx-side" id="hx-side">${sideHtml()}</aside><section class="hx-main" id="hx-main">${mainHtml()}</section></div></div>`;
};
window.hermesAfterRender = () => {
  const r = hxR();
  if (r.c && (!S.hx.chat || S.hx.chat.id !== r.c)) { hxLoadChat(r.c).then(() => { paintMain(); hxRefreshSide(); }); return; }
  afterMain();
};
window.paintMain = paintMain;
function paintMain(keepScroll) {
  const m = $("#hx-main"); if (!m) return;
  const box = $("#hx-msgs"), top = box ? box.scrollTop : 0, near = !box || nearBottom(box);
  m.innerHTML = mainHtml(); afterMain();
  const nb = $("#hx-msgs"); if (keepScroll && nb && !near) nb.scrollTop = top;
  ICCEdit.paint(); // a folder page has the Save button (instructions)
}
let sideSig = "";
function paintSide() {
  const s = $("#hx-side"); if (!s) return; const q = document.activeElement?.id === "hx-q";
  s.innerHTML = sideHtml(); tick(); sideSig = sigOf();
  if (q) { const i = $("#hx-q"); i.focus(); i.setSelectionRange(i.value.length, i.value.length); }
}
const sigOf = () => JSON.stringify([S.hx.chats.map((c) => [c.id, c.title, c.folder, c.state, c.unread, c.pinned, c.archived, c.now && c.now.doing]), S.hx.folders.length, hxR().c, hxR().f]);
async function hxRefreshSide() { await hxLoad(); if (!$("#hx-menu") && sigOf() !== sideSig) paintSide(); paintStrip(); }
const nearBottom = (box) => box.scrollHeight - box.scrollTop - box.clientHeight < 160;
function afterMain() {
  const box = $("#hx-msgs"); if (box) box.scrollTop = box.scrollHeight;
  const inp = $("#hx-in"); if (inp) { autosize(inp); if (!S.hx.noFocus) inp.focus({ preventScroll: true }); }
  tick(); ensurePoll();
}
function autosize(t) { t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 260) + "px"; }

/* ---------------- live updates: poll the open chat while its last answer is running ----------------
   The server writes steps / plan / partial text into the chat file on every agent event, so a plain GET is
   enough and survives reloads, network blips and leaving / coming back to the chat. */
let hxPoll = null, hxPolling = null;
function ensurePoll() {
  const id = hxR().c, live = $("#hx-live");
  if (!id || !live || !live.dataset.job) return;
  if (hxPolling === id) return;
  hxPolling = id; pollChat(id, 400);
}
function pollChat(id, delay = 1500) {
  clearTimeout(hxPoll);
  hxPoll = setTimeout(async () => {
    if (current !== "hermes" || hxR().c !== id) { hxPolling = null; return; }
    let c; try { c = await papi("GET", `/hermes/chats/${id}`); } catch (_) { return pollChat(id, 5000); }
    if (current !== "hermes" || hxR().c !== id) { hxPolling = null; return; }
    const last = c.messages[c.messages.length - 1], running = last && last.role === "assistant" && LIVE(last);
    const prev = S.hx.chat; S.hx.chat = c;
    const box = $("#hx-msgs"), live = $("#hx-live");
    if (running && live && prev && prev.messages && prev.messages.length === c.messages.length) {
      const near = box && nearBottom(box);
      const run = $("#hx-run"), html = runCard(last);
      if (run && run.outerHTML !== html) { const open = [...run.querySelectorAll("details[open]")].map((d) => d.parentElement && [...d.parentElement.parentElement.children].indexOf(d.parentElement)); run.outerHTML = html; const nr = $("#hx-run"); open.forEach((i) => nr?.querySelector(".stl")?.children[i]?.querySelector("details")?.setAttribute("open", "")); }
      const b = $("#hx-live .bubble"), t = last.text ? mdBlock(last.text) : "";
      if (b && b.dataset.len !== String((last.text || "").length)) { b.innerHTML = t; b.dataset.len = String((last.text || "").length); }
      const meta = S.hx.chats.find((x) => x.id === id), st = last.steps || [], cur = st.length && !("ok" in st[st.length - 1]) ? st[st.length - 1] : null;
      if (meta) { meta.now = { since: last.started || last.ts, steps: st.length, doing: cur ? `${cur.tool}: ${cur.preview || ""}`.slice(0, 140) : last.text ? "Writing the answer" : "Thinking" }; paintStrip(); }
      tick();
      if (box) { if (near) box.scrollTop = box.scrollHeight; else $("#hx-jump") && ($("#hx-jump").hidden = false); }
      return pollChat(id, document.visibilityState === "visible" ? 1500 : 5000);
    }
    if (running) { S.hx.noFocus = true; paintMain(true); S.hx.noFocus = false; return pollChat(id, 1500); }
    hxPolling = null; S.hx.noFocus = true; paintMain(true); S.hx.noFocus = false; hxRefreshSide(); loadHermes();
  }, delay);
}
document.addEventListener("scroll", (e) => { if (e.target.id === "hx-msgs" && nearBottom(e.target)) { const j = $("#hx-jump"); if (j) j.hidden = true; } }, true);

/* ---------------- actions ---------------- */
async function hxSend(text) {
  const msg = (text ?? $("#hx-in")?.value ?? "").trim(); if (!msg || S.hx.sending) return;
  const ms0 = (hxR().c && S.hx.chat && S.hx.chat.id === hxR().c && S.hx.chat.messages) || [];
  if (LIVE(ms0[ms0.length - 1])) return composerNote(`${AGENT()} is still working on this chat. Wait for the answer, or press Stop first. Your text stays in the box.`, true);
  S.hx.draft = ""; S.hx.sending = true;
  const now = Date.now() / 1000, mine = { role: "user", text: msg, ts: now }, pend = { role: "assistant", text: "", status: "sending", ts: now };
  let id = hxR().c;
  // show the message and a "Sending" run card at once; the server answer replaces them
  if (id && S.hx.chat && S.hx.chat.id === id) S.hx.chat.messages.push(mine, pend);
  else S.hx.chat = { id: "_new", title: msg.slice(0, 80), folder: S.hx.newFolder || null, messages: [mine, pend] };
  paintMain();
  try {
    if (!id) { const c = await papi("POST", "/hermes/chats", { folder: S.hx.newFolder || null }); id = c.id; S.hx.newFolder = null; }
    const d = await papi("POST", `/hermes/chats/${id}/messages`, { message: msg });
    S.hx.chat = d.chat; S.hx.sending = false; loadHermes();
    if (hxR().c !== id) { await hxLoad(); go(`#/hermes?c=${id}`); } else { paintMain(); hxRefreshSide(); }
  } catch (e) {
    S.hx.sending = false;
    const ms = S.hx.chat && S.hx.chat.messages; if (ms && ms[ms.length - 1] === pend) { ms.pop(); ms.pop(); }
    if (S.hx.chat && S.hx.chat.id === "_new") S.hx.chat = null;
    S.hx.draft = msg; paintMain(); composerNote(`Not sent: ${e.message}`, true);
  }
}
function composerNote(text, bad) {
  const f = $("#hx-foot"); if (!f) return;
  f.textContent = text; f.classList.toggle("bad-text", !!bad); f.classList.add("note");
  clearTimeout(composerNote.t); composerNote.t = setTimeout(() => { const g = $("#hx-foot"); if (g) { g.classList.remove("bad-text", "note"); g.textContent = `Enter to send · Shift+Enter new line · ${AGENT()} has full infrastructure access; config changes are committed to Git under your name.`; } }, 7000);
}
async function chatPatch(id, body) { await papi("POST", `/hermes/chats/${id}`, body); if (S.hx.chat && S.hx.chat.id === id) Object.assign(S.hx.chat, body); await hxLoad(); paintSide(); if (hxR().c === id) paintMain(); }
async function chatDelete(id) {
  const c = S.hx.chats.find((x) => x.id === id); if (!confirm(`Delete the chat "${c ? c.title : id}"? This cannot be undone.`)) return;
  await papi("DELETE", `/hermes/chats/${id}`, {}); await hxLoad();
  if (hxR().c === id) go("#/hermes"); else paintSide();
}
async function folderOp(body) {
  try { const d = await papi("POST", "/hermes/folders", body); S.hx.folders = d.folders; await hxLoad(); return true; } catch (e) { alert(e.message); return false; }
}
async function newFolder(parent) {
  const name = prompt(parent ? "Subfolder name" : "Folder name (a folder with instructions works as a project)"); if (!name) return;
  if (await folderOp({ op: "create", name, parent: parent || null })) { if (parent) S.hx.open[parent] = true; saveOpen(); S.forceRender = true; render(); }
}
const saveOpen = () => localStorage.setItem("hxOpen", JSON.stringify(S.hx.open));

/* popover menu */
function closeMenu() { $("#hx-menu")?.remove(); }
function openMenu(btn, items) {
  closeMenu();
  const r = btn.getBoundingClientRect(), m = document.createElement("div");
  m.id = "hx-menu"; m.className = "scope-pop hx-menu";
  m.innerHTML = items.map((it, i) => (it.sep ? `<div class="hx-sep">${esc(it.sep)}</div>` : `<button class="sc-item ${it.danger ? "danger" : ""}" data-mi="${i}" style="padding-left:${10 + (it.depth || 0) * 14}px">${it.icon ? `<span class="sc-ic">${icon(it.icon)}</span>` : ""}<span>${esc(it.label)}</span></button>`)).join("");
  document.body.appendChild(m);
  m.style.position = "fixed"; m.style.width = "240px"; m.style.right = "auto";
  m.style.left = Math.min(r.left, innerWidth - 250) + "px";
  m.style.top = (r.bottom + 4 + m.offsetHeight > innerHeight ? Math.max(8, r.top - m.offsetHeight - 4) : r.bottom + 4) + "px";
  m.onclick = (e) => { const b = e.target.closest("[data-mi]"); if (!b) return; e.stopPropagation(); const it = items[+b.dataset.mi]; closeMenu(); it.act && it.act(); };
}
function moveItems(chatId) {
  const tree = (pid, depth) => fKids(pid).flatMap((f) => [{ label: f.name, icon: "folder", depth, act: () => chatPatch(chatId, { folder: f.id }) }, ...tree(f.id, depth + 1)]);
  return [{ sep: "Move to" }, { label: "No folder", icon: "chat", act: () => chatPatch(chatId, { folder: null }) }, ...tree(null, 0),
    { label: "New folder…", icon: "folderplus", act: async () => { const n = prompt("Folder name"); if (n && await folderOp({ op: "create", name: n })) { const f = S.hx.folders[S.hx.folders.length - 1]; chatPatch(chatId, { folder: f.id }); } } }];
}
function chatMenu(btn, id) {
  const c = S.hx.chats.find((x) => x.id === id) || S.hx.chat; if (!c) return;
  if (btn.dataset.moveOnly) return openMenu(btn, moveItems(id));
  openMenu(btn, [
    { label: "Rename", icon: "edit", act: async () => { const t = prompt("Chat title", c.title); if (t) chatPatch(id, { title: t }); } },
    { label: c.pinned ? "Unpin" : "Pin", icon: "pin", act: () => chatPatch(id, { pinned: !c.pinned }) },
    { label: c.archived ? "Unarchive" : "Archive", icon: "archive", act: () => chatPatch(id, { archived: !c.archived }) },
    ...moveItems(id),
    { sep: "" }, { label: "Delete", icon: "trash", danger: true, act: () => chatDelete(id) }]);
}
function folderMenu(btn, id) {
  const f = fById(id); if (!f) return;
  openMenu(btn, [
    { label: "New chat here", icon: "plus", act: () => { S.hx.newFolder = id; go("#/hermes"); } },
    { label: "New subfolder", icon: "folderplus", act: () => newFolder(id) },
    { label: "Open / instructions", icon: "edit", act: () => go(`#/hermes?f=${id}`) },
    { label: "Rename", icon: "edit", act: async () => { const n = prompt("Folder name", f.name); if (n && await folderOp({ op: "update", id, name: n })) paintSide(); } },
    { label: "Move to top level", icon: "folder", act: async () => { if (await folderOp({ op: "update", id, parent: null })) paintSide(); } },
    { sep: "" }, { label: "Delete folder", icon: "trash", danger: true, act: () => folderDelete(id) }]);
}
async function folderDelete(id) {
  const f = fById(id); if (!confirm(`Delete folder "${f.name}"? Its chats and subfolders move up one level; nothing is deleted.`)) return;
  if (await folderOp({ op: "delete", id })) { if (hxR().f === id) go("#/hermes"); else paintSide(); }
}

/* ---------------- events ---------------- */
document.addEventListener("click", async (e) => {
  if (!$("#hx")) return;
  if ($("#hx-menu") && !e.target.closest("#hx-menu")) closeMenu();
  const t = e.target.closest("#hx-new,#hx-newfolder,#hx-arch,#hx-nofolder,#hx-rename,#hx-stop,#hx-jump,#hx-allsteps,[data-toggle],[data-menu-chat],[data-menu-folder],[data-chat-act],[data-folder-act],[data-sugg],[data-joblog]");
  if (!t) return;
  e.preventDefault(); e.stopPropagation();
  const c = S.hx.chat, fid = hxR().f;
  if (t.id === "hx-jump") { const b = $("#hx-msgs"); if (b) b.scrollTo({ top: b.scrollHeight, behavior: "smooth" }); t.hidden = true; return; }
  if (t.id === "hx-allsteps") { S.hx.allSteps = true; const last = c && c.messages[c.messages.length - 1]; const run = $("#hx-run"); if (run && last) run.outerHTML = runCard(last); tick(); return; }
  if (t.id === "hx-new") { S.hx.newFolder = fid || (c && c.folder) || null; S.hx.chat = null; S.hx.allSteps = false; return go("#/hermes"); }
  if (t.id === "hx-newfolder") return newFolder(null);
  if (t.id === "hx-arch") { S.hx.showArch = !S.hx.showArch; return paintSide(); }
  if (t.id === "hx-nofolder") { S.hx.newFolder = null; return paintMain(); }
  if (t.id === "hx-rename") { const n = prompt("Chat title", c.title); if (n) chatPatch(c.id, { title: n }); return; }
  if (t.id === "hx-stop") { const last = c.messages[c.messages.length - 1]; if (!last.job) return; if (!confirm(`Stop ${AGENT()}? Work done so far stays, the run ends now.`)) return; t.disabled = true; t.lastChild.textContent = "Stopping…"; try { await papi("POST", `/hermes/jobs/${last.job}/stop`, {}); t.disabled = true; } catch (err) { alert(err.message); } return; }
  if (t.dataset.toggle) { S.hx.open[t.dataset.toggle] = !S.hx.open[t.dataset.toggle]; saveOpen(); return paintSide(); }
  if (t.dataset.menuChat) return chatMenu(t, t.dataset.menuChat);
  if (t.dataset.menuFolder) return folderMenu(t, t.dataset.menuFolder);
  if (t.dataset.chatAct === "pin") return chatPatch(c.id, { pinned: !c.pinned });
  if (t.dataset.chatAct === "archive") return chatPatch(c.id, { archived: !c.archived });
  if (t.dataset.chatAct === "delete") return chatDelete(c.id);
  if (t.dataset.folderAct === "newchat") { S.hx.newFolder = fid; return go("#/hermes"); }
  if (t.dataset.folderAct === "sub") return newFolder(fid);
  if (t.dataset.folderAct === "rename") { const f = fById(fid); const n = prompt("Folder name", f.name); if (n && await folderOp({ op: "update", id: fid, name: n })) { S.forceRender = true; render(); } return; }
  if (t.dataset.folderAct === "delete") return folderDelete(fid);
  if (t.dataset.sugg) return hxSend(t.dataset.sugg);
  if (t.dataset.joblog) return openJob(t.dataset.joblog);
}, true);
document.addEventListener("submit", (e) => { if (e.target.id === "hx-form") { e.preventDefault(); hxSend(); } });
document.addEventListener("keydown", (e) => { if (e.target.id === "hx-in" && e.key === "Enter" && !e.shiftKey) { e.preventDefault(); hxSend(); } });
let qTimer = null;
document.addEventListener("input", (e) => {
  if (e.target.id === "hx-in") { S.hx.draft = e.target.value; autosize(e.target); }
  if (e.target.id === "hx-ins") S.hx.ins = { fid: e.target.dataset.fid, text: e.target.value };
  if (e.target.id === "hx-q") {
    S.hx.q = e.target.value; S.hx.qIds = null; paintSide(); clearTimeout(qTimer);
    if (S.hx.q.length >= 3) qTimer = setTimeout(async () => { try { const d = await papi("GET", `/hermes/chats?q=${encodeURIComponent(S.hx.q)}`); S.hx.qIds = new Set(d.chats.map((c) => c.id)); paintSide(); } catch (_) { /* ignore */ } }, 300);
  }
});
/* drag & drop: chats onto folders (or a section header = no folder), folders onto folders */
document.addEventListener("dragstart", (e) => {
  const c = e.target.closest?.("[data-drag-chat]"), f = e.target.closest?.("[data-drag-folder]");
  if (c) e.dataTransfer.setData("text/hx", "chat:" + c.dataset.dragChat); else if (f) e.dataTransfer.setData("text/hx", "folder:" + f.dataset.dragFolder); else return;
  e.dataTransfer.effectAllowed = "move";
});
document.addEventListener("dragover", (e) => { const d = e.target.closest?.("[data-drop-folder]"); if (d && $("#hx")) { e.preventDefault(); document.querySelectorAll(".hx-drop").forEach((x) => x.classList.remove("hx-drop")); d.classList.add("hx-drop"); } });
document.addEventListener("dragleave", (e) => { e.target.closest?.("[data-drop-folder]")?.classList.remove("hx-drop"); });
document.addEventListener("drop", async (e) => {
  const d = e.target.closest?.("[data-drop-folder]"); if (!d || !$("#hx")) return;
  e.preventDefault(); d.classList.remove("hx-drop");
  const [kind, id] = (e.dataTransfer.getData("text/hx") || ":").split(":"), target = d.dataset.dropFolder || null;
  if (kind === "chat") return chatPatch(id, { folder: target });
  if (kind === "folder" && id !== target) { if (target && fSub(id).includes(target)) return alert("A folder cannot move into its own subfolder."); if (await folderOp({ op: "update", id, parent: target })) { if (target) { S.hx.open[target] = true; saveOpen(); } paintSide(); } }
});
(function sideLoop() {
  const busy = S.hx.chats.some((c) => c.running) || S.hermes.some((j) => j.status === "running" || j.status === "queued");
  setTimeout(() => { if (current === "hermes" && $("#hx") && document.visibilityState === "visible" && !$("#hx-menu")) hxRefreshSide(); sideLoop(); }, busy ? 4000 : 20000);
})();

/* a folder's instructions: the page's one Save (bottom right, app.js), which also asks before leaving unsaved text */
{
  const insDirty = () => !!(S.hx.ins && fById(S.hx.ins.fid) && S.hx.ins.text !== (fById(S.hx.ins.fid).instructions || ""));
  let insBusy = false;
  ICCEdit.register({
    on: (name, hash) => name === "hermes" && /[?&]f=/.test(hash) && !/[?&]c=/.test(hash), editable: () => !!$("#hx-ins"), dirty: insDirty, busy: () => insBusy,
    discard: () => { S.hx.ins = null; },
    async save() {
      const { fid, text } = S.hx.ins; insBusy = true; ICCEdit.paint();
      try { const d = await papi("POST", "/hermes/folders", { op: "update", id: fid, instructions: text }); S.hx.folders = d.folders; S.hx.ins = null; await hxLoad(); paintSide(); return ""; }
      catch (e) { return e.message; } finally { insBusy = false; }
    },
  });
}
