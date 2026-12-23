/* Self-service onboarding page (/onboard/#<token>): no sign-in, the one-time link is the credential.
   Detects the system and offers what it installs natively: a configuration profile (iPhone, iPad, Mac), a PowerShell
   script (Windows) or a PKCS#12 file with a one-time password (Android, Linux, other). API: /papi/onboard/*.
   SPDX-License-Identifier: Apache-2.0 */
(() => {
  const $ = (s) => document.querySelector(s);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  if (window.matchMedia && matchMedia("(prefers-color-scheme: light)").matches) document.documentElement.dataset.theme = "light";
  // keep the token out of the address bar (screenshots, history); sessionStorage survives a reload of this tab
  let token = location.hash.replace(/^#/, "");
  if (token) { sessionStorage.setItem("icc-onboard", token); history.replaceState(null, "", location.pathname); } else token = sessionStorage.getItem("icc-onboard") || "";
  const O = { info: null, err: "", busy: false, plat: "", done: null };

  function detect() {
    const ua = navigator.userAgent || "";
    if (/iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1)) return "ios";
    if (/Macintosh|Mac OS X/.test(ua)) return "macos";
    if (/Windows/.test(ua)) return "windows";
    if (/Android/.test(ua)) return "android";
    return "other";
  }
  async function api(action, body) {
    const r = await fetch(`/papi/onboard/${action}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ token, ...body }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || `HTTP ${r.status}`);
    return j;
  }
  async function load() {
    if (!token) { O.err = "This page needs the onboarding link your administrator sent you."; return draw(); }
    try { O.info = await api("info"); const det = detect(); O.plat = det !== "other" ? det : O.info.endpoint.platform || "other"; }
    catch (e) { O.err = e.message; }
    draw();
  }
  async function go(action, body) {
    O.busy = true; O.err = ""; draw();
    try {
      const r = await api(action, body);
      O.done = { action, ...r };
      if (r.url) location.href = r.url;  // a plain navigation: iOS only installs profiles downloaded this way
      if (action !== "apple" || r.enrolled) sessionStorage.removeItem("icc-onboard");
    } catch (e) { O.err = e.message; }
    O.busy = false; draw();
  }

  const steps = (xs) => `<ol class="ob-steps">${xs.map((x) => `<li>${x}</li>`).join("")}</ol>`;
  const btn = (id, label) => `<button class="primary ob-go" id="${id}" ${O.busy ? "disabled" : ""}>${O.busy ? "Working…" : label}</button>`;
  const kv = (rows) => `<dl class="kv ob-kv">${rows.filter((r) => r[1]).map(([k, v]) => `<dt>${esc(k)}</dt><dd class="mono">${esc(v)}</dd>`).join("")}</dl>`;
  function wifiValues(i, extra) {
    return kv([["Network (SSID)", i.ssid], ["EAP method", "TLS"], ["CA certificate", O.plat === "android" ? `${i.endpoint.id} (from the same file)` : `${i.rootName || i.org + " Root CA"} (in the same file)`],
      ["Domain / server name", i.serverName], ["Identity", i.endpoint.id], ["User certificate", i.endpoint.id], ...(extra || [])]);
  }

  function body() {
    const i = O.info, p = O.plat, d = O.done, net = i.ssid ? `<b>${esc(i.ssid)}</b>` : "the network";
    if (p === "ios" || p === "macos") {
      if (d && d.action === "apple") return `<p>The profile is downloading.</p>${p === "ios"
        ? steps(["Open <b>Settings</b>. Tap <b>Profile Downloaded</b> near the top (or General › VPN &amp; Device Management).", "Tap <b>Install</b> and enter your passcode. The warning that the profile is not signed is expected.", `Done: the ${esc(i.platforms.ios)} joins ${net} with its certificate.`])
        : steps(["Open <b>System Settings › General › Device Management</b> (older macOS: System Preferences › Profiles).", "Double-click the downloaded profile, click <b>Install</b> and confirm with your password.", `Done: the Mac joins ${net}${i.wired ? " and the wired network" : ""} with its certificate.`])}
        ${d.enrolled ? "" : '<p class="faint">The device makes its own key and fetches its certificate while the profile installs, so stay online.</p>'}
        <p class="faint">Nothing happened? <a href="#" id="ob-again">Download again</a>${d.enrolled ? " (needs a new link: this one is used)" : ""}.</p>`;
      return `<p>Install a profile that trusts ${esc(i.org)}'s certificate authority, gives this ${p === "ios" ? "device" : "Mac"} its own certificate and sets up ${net}.</p>
        ${p === "ios" ? '<p class="faint">Use Safari: other browsers cannot install profiles.</p>' : ""}${btn("ob-apple", "Download the profile")}`;
    }
    if (p === "windows") {
      if (d && d.action === "windows") return `<p>The script <span class="mono">onboard-${esc(i.endpoint.id)}.ps1</span> is downloading.</p>
        ${steps(["Open your Downloads folder, right-click the file and choose <b>Run with PowerShell</b>.", "Allow it to make changes (it adds the certificate to the computer).", `It creates a key${" "}(in the TPM when there is one), gets the certificate and adds ${net}${i.wired ? " and wired 802.1X" : ""}.`])}
        <p class="faint">Blocked by policy? Open PowerShell as administrator and run<br><code>powershell -ExecutionPolicy Bypass -File "$HOME\\Downloads\\onboard-${esc(i.endpoint.id)}.ps1"</code></p>
        <p class="faint">The link inside the script works once, until ${esc(String(i.expires).slice(0, 10))}.</p>`;
      return `<p>Download a small PowerShell script that gets this computer a machine certificate and sets up ${net}${i.wired ? " and the wired network" : ""}.</p>${btn("ob-win", "Download the script")}`;
    }
    if (d && d.action === "p12") return `<p>The certificate file <span class="mono">${esc(i.endpoint.id)}.p12</span> is downloading. Its password, which you need in a minute:</p>
        <div class="ob-pw mono" id="ob-pw">${esc(d.password)}</div><p class="faint">Shown only here and only now. Keep this page open until you are done. No file? <a href="${esc(d.url)}" download>Download again</a>.</p>
        ${p === "android" ? steps(["Open <b>Settings › Security &amp; privacy › More security settings › Encryption &amp; credentials › Install a certificate › Wi-Fi certificate</b> (the path differs a little per phone; search Settings for <i>certificate</i>).",
          `Pick the downloaded file, enter the password above and name it <b>${esc(i.endpoint.id)}</b>.`, `Open Wi-Fi, tap ${net} and enter:`]) + wifiValues(i)
          : steps(["Import the file into your system's certificate store or network manager, with the password above.", "Create the network connection with these values:"]) + wifiValues(i)
            + `<p class="faint">NetworkManager: <code>nmcli connection add type wifi ssid "${esc(i.ssid)}" wifi-sec.key-mgmt wpa-eap 802-1x.eap tls 802-1x.identity ${esc(i.endpoint.id)} 802-1x.domain-suffix-match ${esc(i.serverName)} 802-1x.ca-cert root.crt 802-1x.private-key ${esc(i.endpoint.id)}.p12 802-1x.private-key-password '…'</code> (root.crt: <a href="${esc(d.rootUrl)}">download</a>)</p>`}`;
    return `<p>Get a certificate file for this ${p === "android" ? "phone" : "device"} and set up ${net} with it. The file comes with a one-time password, shown on the next screen.</p>
      ${btn("ob-p12", "Get the certificate")}<p class="faint">The link works once: keep this page open until the network is set up.</p>`;
  }

  function draw() {
    const i = O.info;
    if (i) { $("#ob-org").textContent = `${i.org} network access`; $("#ob-sub").textContent = `${i.endpoint.name}${i.endpoint.owner ? " · " + i.endpoint.owner : ""}`; }
    const err = O.err ? `<div class="acc-err">${esc(O.err)}</div>` : "";
    if (!i) { $("#ob").innerHTML = err; return; }
    const plats = Object.entries(i.platforms).map(([k, v]) => `<option value="${k}" ${k === O.plat ? "selected" : ""}>${esc(v)}</option>`).join("");
    $("#ob").innerHTML = `${err}<label class="ob-plat">This device is <select id="ob-plat" ${O.done ? "disabled" : ""}>${plats}</select></label>
      ${body()}${i.help ? `<p class="ob-help">${esc(i.help)}</p>` : ""}
      <details class="ob-more"><summary>What gets installed</summary><p class="faint">A certificate that identifies this device (<span class="mono">${esc(i.endpoint.id)}</span>, valid ${esc(i.certDays)} days), the ${esc(i.org)} root certificate, so the device can check it talks to the real network (server <span class="mono">${esc(i.serverName)}</span>), and the network settings. Nothing else: no management, no access to your data. Root certificate SHA-256: <span class="mono ob-fp">${esc(i.rootSha256)}</span></p></details>`;
  }
  document.addEventListener("change", (e) => { if (e.target.id === "ob-plat") { O.plat = e.target.value; draw(); } });
  document.addEventListener("click", (e) => {
    const t = e.target.closest("#ob-apple,#ob-win,#ob-p12,#ob-again"); if (!t) return;
    e.preventDefault();
    if (t.id === "ob-again") { O.done = null; return draw(); }
    if (t.id === "ob-apple") return go("apple", { platform: O.plat });
    if (t.id === "ob-win") return go("windows");
    return go("p12");
  });
  load();
})();
