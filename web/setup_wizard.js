/* First-run setup wizard for the web / Kindle / phone page. One screen at a time. */
(function () {
  var STEPS = ["welcome", "folder", "telemetry", "phone", "discord", "betty", "done"];
  var index = 0;
  var skipped = {};
  var data = {};
  var lan = {};
  var joined = false;
  var voice = "aegis";
  var muted = false;
  var timer = null;
  var open = false;
  var VOICES = [["aegis", "APEX"], ["hornet", "HORNET (F/A-18)"], ["viper", "VIPER (F-16)"], ["rita", "RITA (SU-27)"],
    ["typhoon", "TYPHOON (RAF)"], ["gpws", "GPWS (HEAVY)"], ["warthog", "WARTHOG (A-10)"], ["dry_ai", "DRY AI"], ["wso", "WSO"]];

  function T(key, def) { return (typeof tr === "function") ? tr(key, def) : def; }
  function el(id) { return document.getElementById(id); }
  function esc(t) { return String(t == null ? "" : t).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }

  function steps() {
    var s = data.steps;
    if (Array.isArray(s) && s.length) return s;
    return STEPS;
  }
  function current() {
    var s = steps();
    if (index >= s.length) index = s.length - 1;
    if (index < 0) index = 0;
    return s[index];
  }

  function ensure() {
    if (el("wizOverlay")) return;
    var box = document.createElement("div");
    box.id = "wizOverlay";
    box.setAttribute("role", "dialog");
    box.innerHTML =
      '<div class="wizCard">' +
      '<div class="wizHead"><span class="wizBrand">APEX DYNAMICS</span><span class="wizProg" id="wizProg"></span></div>' +
      '<div class="wizTitle" id="wizTitle"></div>' +
      '<div class="wizBody" id="wizBody"></div>' +
      '<div class="wizLive" id="wizLive"></div>' +
      '<div class="wizActions" id="wizActions"></div>' +
      '<div class="wizQr" id="wizQr"></div>' +
      '<div class="wizVoices" id="wizVoices"></div>' +
      '<div class="wizNav">' +
      '<button type="button" id="wizBack">BACK</button>' +
      '<span class="wizSpacer"></span>' +
      '<button type="button" id="wizSkip">SKIP</button>' +
      '<button type="button" class="cyan" id="wizNext">NEXT</button>' +
      '</div></div>';
    document.body.appendChild(box);
    el("wizBack").onclick = back;
    el("wizSkip").onclick = skip;
    el("wizNext").onclick = function () { next(false); };
  }

  function markDone() {
    fetch("/api/setup-wizard", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ done: true }) }).catch(function () {});
  }

  function poll() {
    fetch("/api/setup-wizard", { cache: "no-store" }).then(function (r) { return r.json(); }).then(function (j) {
      if (!j || typeof j !== "object") return;
      var here = open ? current() : "";
      data = j;
      if (j.betty) {
        if (j.betty.voice) voice = j.betty.voice;
        muted = !!j.betty.muted;
      }
      if (here) {
        var s = steps();
        var at = s.indexOf(here);
        if (at >= 0) index = at;
      }
      if (open) render();
    }).catch(function () {});
    if (open && current() === "phone") {
      fetch("/api/lan-info", { cache: "no-store" }).then(function (r) { return r.json(); }).then(function (j) {
        lan = j || {};
        if (open && current() === "phone") render();
      }).catch(function () {});
    }
  }

  function showWizard() {
    ensure();
    index = 0;
    skipped = {};
    joined = false;
    open = true;
    el("wizOverlay").classList.add("open");
    render();
    poll();
    if (timer) clearInterval(timer);
    timer = setInterval(poll, 2000);
  }

  function hideWizard(mark) {
    open = false;
    if (timer) { clearInterval(timer); timer = null; }
    var box = el("wizOverlay");
    if (box) box.classList.remove("open");
    if (mark) markDone();
  }

  function back() {
    if (index > 0) { index -= 1; render(); poll(); }
  }
  function skip() {
    var key = current();
    if (key === "welcome") { hideWizard(true); return; }
    if (key !== "done") skipped[key] = true;
    next(true);
  }
  function next() {
    if (current() === "done") { hideWizard(true); return; }
    if (index < steps().length - 1) index += 1;
    render();
    if (current() === "done") markDone();
    poll();
  }

  function action(label, fn, cls) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = cls || "cyan";
    b.textContent = label;
    b.onclick = fn;
    el("wizActions").appendChild(b);
    return b;
  }

  function statusSteps() { return ((data.status || {}).steps) || {}; }

  function render() {
    ensure();
    var key = current();
    var s = steps();
    var st = statusSteps();
    el("wizProg").textContent = T("wizard.step", "STEP") + " " + (index + 1) + " / " + s.length;
    el("wizBack").style.visibility = "visible"; el("wizBack").disabled = index === 0;
    el("wizBack").textContent = T("wizard.back", "BACK");
    el("wizSkip").style.display = key === "done" ? "none" : "";
    el("wizSkip").textContent = T("wizard.skip", "SKIP");
    el("wizNext").textContent = key === "done" ? T("wizard.done", "DONE") : T("wizard.next", "NEXT");
    el("wizActions").innerHTML = "";
    el("wizQr").innerHTML = "";
    el("wizQr").style.display = "none";
    el("wizVoices").innerHTML = "";
    el("wizVoices").style.display = "none";
    var title = "", body = "", live = "", liveCls = "";

    if (key === "welcome") {
      title = T("wizard.welcome", "Let's get you set up — about 2 minutes");
      body = T("wizard.welcome_body", "We will check your game folder, Game Telemetry, phone or tablet, Discord and Betty. You can skip anything and change it later.");
    } else if (key === "folder") {
      title = T("wizard.folder", "Star Citizen folder");
      body = T("wizard.folder_body", "The Dash looks for Star Citizen by itself.");
      var f = st.folder || {};
      if (f.ok) {
        live = T("wizard.found", "Found your game ✓") + "  " + (f.detail || "");
        liveCls = "ok";
      } else {
        live = T("wizard.folder_web", "Game not found. On the Dash PC, open CONFIG > SETUP and tap BROWSE, then pick the Star Citizen folder.");
        liveCls = "warn";
      }
    } else if (key === "telemetry") {
      title = T("wizard.telemetry", "Game Telemetry");
      body = T("wizard.telemetry_body", "Game Telemetry lets the Dash read your ship.");
      var t = st.telemetry || {};
      if (t.ok) {
        live = "✓  " + (t.chip || T("wizard.turned_on", "Turned on")) + "  " + (t.detail || "");
        liveCls = "ok";
      } else {
        live = T("wizard.telemetry_off", "Telemetry is off. Tap TURN ON TELEMETRY, then restart Star Citizen.");
        liveCls = "warn";
        action(T("wizard.turn_on", "TURN ON TELEMETRY"), function () {
          fetch("/api/telemetry_cfg", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enable: true }) }).then(poll).catch(function () {});
        });
        action(T("wizard.later", "I'll do this later"), function () { skip(); }, "");
        body += " " + T("wizard.restart", "Restart Star Citizen after turning it on.");
      }
    } else if (key === "phone") {
      title = T("wizard.phone", "Phone or tablet (optional)");
      body = T("wizard.phone_body", "Connect the phone or tablet to the same Wi-Fi, then scan this code.");
      el("wizQr").style.display = "";
      el("wizQr").innerHTML = lan.svg || "";
      var url = lan.url || ((st.pairing || {}).detail || "");
      if (data.lan_client) {
        live = T("wizard.phone_ok", "A phone or tablet connected ✓") + "  " + url;
        liveCls = "ok";
      } else {
        live = url || T("wizard.phone_wait", "The address appears here when this PC is on the network.");
      }
    } else if (key === "discord") {
      title = T("wizard.discord", "Discord QRF (optional)");
      body = T("wizard.discord_body", "Connect Discord once so the QRF button can call your org.");
      var d = st.discord || {};
      if (d.ok) {
        var detail = String(d.detail || "").replace("Signed in as ", "").trim();
        live = T("wizard.connected_as", "CONNECTED AS") + (detail ? " " + detail : "") + " ✓";
        liveCls = "ok";
      } else {
        live = T("wizard.discord_off", "Not connected yet. You can skip this.");
        liveCls = "warn";
        action(T("wizard.connect_discord", "CONNECT DISCORD"), connectDiscord);
      }
    } else if (key === "testers") {
      title = T("wizard.testers", "Join the Apex Dash testers Discord");
      body = T("wizard.testers_body", "This is where to report bugs (the #dash-bugs forum) and get help.");
      live = joined ? T("wizard.invite_opened", "Invite opened ✓") : T("wizard.testers_hint", "Optional. Tap JOIN DISCORD, or skip.");
      liveCls = joined ? "ok" : "";
      action(T("wizard.join_discord", "JOIN DISCORD"), joinTesters);
    } else if (key === "betty") {
      title = T("wizard.betty", "Betty voice");
      body = T("wizard.betty_body", "Pick the voice Betty uses, then tap PREVIEW to hear it.");
      live = muted ? T("wizard.betty_off", "Betty is off") : T("wizard.betty_on", "Betty is on");
      var box = el("wizVoices");
      box.style.display = "";
      VOICES.forEach(function (v) {
        var b = document.createElement("button");
        b.type = "button";
        b.textContent = v[1];
        b.className = v[0] === voice ? "cyan" : "";
        b.onclick = function () {
          voice = v[0];
          if (typeof send === "function") send({ type: "apex", cmd: "betty_voice", name: v[0] });
          render();
        };
        box.appendChild(b);
      });
      action(T("wizard.preview", "PREVIEW"), function () {
        var a = new Audio("/api/betty/sound/calibrated?t=" + Date.now());
        a.play().catch(function () {});
      });
      action(muted ? T("wizard.betty_turn_on", "BETTY ON") : T("wizard.betty_turn_off", "BETTY OFF"), function () {
        muted = !muted;
        if (typeof send === "function") send({ type: "apex", cmd: "mute", on: muted });
        render();
      }, "");
    } else if (key === "done") {
      title = T("wizard.done_title", "You're set");
      var labels = [["folder", T("wizard.folder", "Star Citizen folder")], ["telemetry", T("wizard.telemetry", "Game Telemetry")],
        ["phone", T("wizard.phone_short", "Phone or tablet")], ["discord", T("wizard.discord_short", "Discord QRF")]];
      if (s.indexOf("testers") >= 0) labels.push(["testers", T("wizard.testers_short", "Testers Discord")]);
      labels.push(["betty", T("wizard.betty", "Betty voice")]);
      var complete = data.complete || {};
      body = labels.map(function (pair) {
        var k = pair[0], lab = pair[1], state;
        if (skipped[k]) state = T("wizard.skipped", "skipped");
        else if (k === "testers") state = joined ? T("wizard.invite_opened_short", "invite opened") : T("wizard.not_joined", "not joined");
        else if (complete[k] || k === "betty") state = T("wizard.set", "set");
        else state = T("wizard.not_set", "not set yet");
        return esc(lab) + ": " + esc(state);
      }).join("<br>");
      live = T("wizard.rerun_hint", "You can rerun this anytime from CONFIG > SETUP > RUN SETUP AGAIN");
      if (data.tester_invite) action(T("wizard.join_testers", "JOIN TESTERS DISCORD"), joinTesters);
    }
    el("wizTitle").textContent = title;
    if (key === "done") el("wizBody").innerHTML = body; else el("wizBody").textContent = body;
    el("wizLive").textContent = live;
    el("wizLive").className = "wizLive" + (liveCls ? " " + liveCls : "");
  }

  function connectDiscord() {
    var local = /^(localhost|127\.0\.0\.1)$/.test(location.hostname);
    var w = null;
    if (local) { try { w = window.open("", "_blank"); } catch (e) {} }
    fetch("/api/qrf/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ open_browser: false }) })
      .then(function (r) { return r.json(); }).then(function (j) {
        j = j || {};
        if (!j.ok || !j.url) { if (w) w.close(); el("wizLive").textContent = j.error || "Could not start the Discord login."; return; }
        if (w) { try { w.location = j.url; } catch (e) {} }
        else el("wizLive").textContent = T("qrf.login_pc", "Open this link in a browser on the Dash PC, sign in with Discord, then come back here:") + " " + j.url;
        poll();
      }).catch(function () { if (w) w.close(); });
  }

  function joinTesters() {
    var url = data.tester_invite;
    if (!url) return;
    window.open(url, "_blank", "noopener");
    joined = true;
    render();
  }

  function maybeShow() {
    fetch("/api/setup-wizard", { cache: "no-store" }).then(function (r) { return r.json(); }).then(function (j) {
      data = j || {};
      if (j && j.show) showWizard();
    }).catch(function () {});
  }

  window.apexSetupWizard = { rerun: showWizard, maybeShow: maybeShow };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function () { setTimeout(maybeShow, 600); });
  else setTimeout(maybeShow, 600);
})();
