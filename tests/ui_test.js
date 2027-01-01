// SPDX-License-Identifier: Apache-2.0
// Browser checks, started by ui_test.py: node ui_test.js <ICC url> <metrics control url>
"use strict";
const { chromium } = require("playwright");
const [, , URL, FAKE] = process.argv;
let fails = 0;
const check = (name, ok, info = "") => { console.log(`${ok ? "ok   " : "FAIL "}${name}${!ok && info !== "" ? `  (${typeof info === "string" ? info : JSON.stringify(info)})` : ""}`); if (!ok) fails++; };
const PAGES = ["", "alarms", "design", "blueprints", "config", "devices", "services", "topology", "networks", "endpoints", "netdev", "planner", "changelog", "docs", "hermes", "access", "access?v=directory", "access?v=agent", "access?v=history"];

(async () => {
  const b = await chromium.launch();
  const errors = [];
  const person = async (user, password, opt = {}) => {
    const c = await b.newContext({ viewport: { width: 1360, height: 900 }, ...opt }), p = await c.newPage();
    p.on("pageerror", (e) => errors.push(`${p.url()}: ${e.message}`));
    p.on("console", (m) => { if (/Content Security Policy/.test(m.text())) errors.push(`${p.url()}: ${m.text()}`); });
    p.on("dialog", (d) => d.accept());
    await p.goto(`${URL}/login.html`);
    await p.fill("input[name=user]", user); await p.fill("input[name=password]", password); await p.press("input[name=password]", "Enter");
    await p.waitForSelector(".hero h1", { timeout: 15000 });
    return p;
  };
  const open = async (p, h) => { await p.goto(`${URL}/#/${h}`); await p.waitForFunction(() => document.querySelector("#app").children.length && !document.querySelector("#app > .loading")); await p.waitForTimeout(300); };
  const save = async (p) => { await p.click("[data-sb-save]"); await p.waitForFunction(() => !document.querySelector("#savebar.dirty") && /Saved|No unsaved/.test(document.querySelector("#savebar").textContent)); };

  // health: unknown is not OK
  let p = await person("admin", "ui-test-pw");
  await p.waitForFunction(() => /All OK/.test(document.querySelector("#health-mini").textContent), null, { timeout: 10000 }).catch(() => {});
  check("metrics up: All OK", /All OK/.test(await p.textContent("#health-mini")), await p.textContent("#health-mini"));
  await fetch(`${FAKE}/down`, { method: "POST" });
  await open(p, "alarms"); await p.reload(); await p.waitForFunction(() => /Unknown/.test(document.querySelector("#health-mini").textContent), null, { timeout: 15000 }).catch(() => {});
  check("metrics down: Unknown, never All OK", /Unknown/.test(await p.textContent("#health-mini")) && !/All OK/.test(await p.textContent("body")), await p.textContent("#health-mini"));
  await fetch(`${FAKE}/up`, { method: "POST" });

  // a Proxmox node that is gone, then all of them
  const text = async (h, sel = "#app") => { await open(p, h); await p.reload(); await p.waitForSelector(sel); await p.waitForTimeout(600); return p.textContent(sel); };
  await fetch(`${FAKE}/pve-one`, { method: "POST" });
  let t = await text("alarms");
  check("proxmox: one node gone = one alarm", /PVE01-HQ/.test(t) && /not answering/.test(t) && !/PVE02-HQ|PVE03-HQ|Proxmox metrics/.test(t), t);
  t = await text("item?id=k8s01-hq");
  check("proxmox: guest of the dead node is unknown, not up", /Proxmox node PVE01-HQ is offline/.test(t) && !/Healthy/.test(t), t);
  t = await text("item?id=pve01-hq&t=metrics&r=6h", ".ic-stats");
  check("chart: an old value is not called now", /no data for 3h/.test(t) && !/now/.test(t), t);
  if (process.env.ICC_UI_SHOT) await p.screenshot({ path: process.env.ICC_UI_SHOT });
  await fetch(`${FAKE}/pve-none`, { method: "POST" });
  t = await text("alarms");
  check("proxmox: nobody answers = one P2 alarm", /no Proxmox node answers/.test(t) && !/PVE0\d-HQ/.test(t) && /1P2 high/i.test(t), t);
  await fetch(`${FAKE}/pve-ok`, { method: "POST" });
  await open(p, "alarms"); await p.reload(); await p.waitForFunction(() => /All OK/.test(document.querySelector("#health-mini").textContent), null, { timeout: 15000 });

  // Access: find a group in the directory, give it AI access, save, revoke for one person
  await open(p, "access"); await p.reload();
  await p.fill("#acc-q", "team"); await p.click("[data-acc-pick]");
  const row = (n) => p.locator(".acc-rules tr", { hasText: n });
  await row("IT Team").locator("select").selectOption("operator");
  if (await row("IT Team").locator(".switch").getAttribute("aria-checked") === "false") await row("IT Team").locator(".switch").click();
  await row("Everyone else").locator("select").selectOption("viewer");
  await save(p); await p.reload(); await p.waitForSelector(".acc-rules .switch");
  check("access: group rule with AI access is saved", (await row("IT Team").locator("select").inputValue()) === "operator" && (await row("IT Team").locator(".switch").getAttribute("aria-checked")) === "true");
  const ada = await person("ada", "pw-ada"), dan = await person("dan", "pw-dan");
  check("an operator with AI access sees the agent, not Access", await ada.isVisible('#nav a[data-r="hermes"]') && !(await ada.isVisible(".nav-access")));
  await open(dan, "planner");
  check("a viewer sees no agent and no New task", !(await dan.isVisible('#nav a[data-r="hermes"]')) && !(await dan.isVisible("#t-new")));
  await p.reload(); await p.waitForSelector(".acc-people");
  const adaRow = p.locator(".acc-people tr", { hasText: "Ada Admin" });
  await adaRow.locator(".switch").click(); await save(p);
  await ada.reload(); await ada.waitForSelector(".hero h1");
  check("AI access of one person revoked: gone at once", !(await ada.isVisible('#nav a[data-r="hermes"]')) && await ada.isVisible("#nav a[data-r=planner]"));
  await open(p, "access?v=directory"); await p.waitForSelector(".acc-srv");
  check("directory tab: server state", /LDAPS/.test(await p.textContent(".acc-srv")), await p.textContent(".acc-srv"));
  check("directory tab: no bind password", !(await p.content()).includes("reader-pw"));

  // Blueprints: readable view, edit, refused YAML, save
  await open(p, "blueprints?f=network.yaml"); await p.waitForSelector(".bp-t");
  check("blueprints: YAML shows as a table", /Guest Wi-Fi/.test(await p.textContent(".bp-t")));
  await p.click('[data-bp="edit"]'); await p.waitForSelector("#bp-text");
  const bpText = await p.inputValue("#bp-text");
  await p.fill("#bp-text", "a: [1"); await p.click("[data-sb-save]"); await p.waitForSelector(".deditor .dnote.bad");
  check("blueprints: broken YAML is refused, the text stays", /line/.test(await p.textContent(".deditor .dnote.bad")) && (await p.inputValue("#bp-text")) === "a: [1");
  await p.fill("#bp-text", bpText.replace("Guest Wi-Fi", "Visitors")); await p.click("[data-sb-save]"); await p.waitForSelector(".bp-t");
  check("blueprints: saved and shown", /Visitors/.test(await p.textContent(".bp-t")), await p.textContent(".bp-main"));
  await open(dan, "blueprints?f=network.yaml"); await dan.waitForSelector(".bp-t");
  check("blueprints: a viewer reads but cannot edit", !(await dan.isVisible('[data-bp="edit"]')));

  // keyboard
  await open(p, "planner"); await p.waitForSelector(".task, [data-task]");
  await p.locator("[data-task]").first().focus(); await p.keyboard.press("Enter");
  check("keyboard: Enter opens a task", await p.isVisible("#drawer"));
  await p.keyboard.press("Escape");
  check("keyboard: Escape closes it", !(await p.isVisible("#drawer")));
  const unnamed = await p.evaluate(() => [...document.querySelectorAll("button, a[href], input, select")].filter((e) => e.offsetParent && !(e.textContent.trim() || e.getAttribute("aria-label") || e.title || e.placeholder || e.labels?.length)).map((e) => e.outerHTML.slice(0, 90)));
  check("every control has a name", !unnamed.length, unnamed);

  // phone
  const m = await person("admin", "ui-test-pw", { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
  const h = await m.evaluate(() => document.querySelector(".side").getBoundingClientRect().height);
  check("phone: the header is at most 130 px", h <= 130, h);
  const wide = [];
  for (const x of PAGES) { await open(m, x); const o = await m.evaluate(() => document.documentElement.scrollWidth - innerWidth); if (o > 0) wide.push([x, o]); }
  check("phone: no page scrolls sideways", !wide.length, wide);
  for (const x of PAGES) await open(p, x);
  check("no script errors, nothing blocked by the CSP", !errors.length, errors);

  // headers and the client's address through nginx
  const r = await fetch(`${URL}/login.html`), miss = ["content-security-policy", "x-frame-options", "x-content-type-options", "referrer-policy"].filter((k) => !r.headers.get(k));
  check("security headers on the login page", !miss.length, miss);
  const bad = (ip) => fetch(`${URL}/papi/login`, { method: "POST", headers: { "Content-Type": "application/json", "X-ICC": "1", "X-Forwarded-For": ip }, body: '{"user":"zed","password":"x"}' }).then((x) => x.status);
  const st = []; for (let i = 0; i < 6; i++) st.push(await bad("198.51.100.1"));
  check("lockout counts the client behind the proxy", st[5] === 429 && (await bad("198.51.100.2")) === 401, st);

  await b.close();
  console.log(fails ? `${fails} failure(s)` : "all checks passed");
  process.exit(fails ? 1 : 0);
})().catch((e) => { console.error("FAIL ", e); process.exit(1); });
