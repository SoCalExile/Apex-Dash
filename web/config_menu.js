/* CONFIG menu regrouping for the web / tablet dashboard.
   Turns the one long CONFIG scroll into five sections with a sticky section bar:
       SETUP | DISPLAY | BETTY | ADD-ONS | ADVANCED
   Existing elements are moved, not copied, so every button keeps its handler and saved settings. */
(function () {
  "use strict";
  var modal = document.getElementById("cfgModal");
  if (!modal) return;
  var dlg = modal.querySelector(".dlg");
  if (!dlg || dlg.getAttribute("data-regrouped")) return;
  dlg.setAttribute("data-regrouped", "1");

  function $(id) { return document.getElementById(id); }
  function tr(key, fallback) {
    try { if (typeof window.tr === "function") { var v = window.tr(key); if (v && v !== key) return v; } } catch (e) {}
    return fallback;
  }
  function el(tag, cls, html) { var e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; }
  function isHead(n) { return n.nodeType === 1 && n.classList.contains("h"); }

  // group the dialog children by heading
  var kids = Array.prototype.slice.call(dlg.children);
  var header = kids[0];
  var groups = {}, order = [], cur = null;
  kids.slice(1).forEach(function (n) {
    if (isHead(n)) { cur = (n.textContent || "").trim().toUpperCase(); groups[cur] = { head: n, nodes: [] }; order.push(cur); return; }
    if (cur) groups[cur].nodes.push(n);
  });
  function grp(prefix) {
    for (var i = 0; i < order.length; i++) if (order[i].indexOf(prefix) === 0) return groups[order[i]];
    return null;
  }

  var SECTIONS = [["setup", "SETUP"], ["display", "DISPLAY"], ["betty", "BETTY"], ["addons", "ADD-ONS"], ["advanced", "ADVANCED"]];
  var bar = el("div", "cfgTabs");
  bar.id = "cfgTabs";
  var pages = {}, tabBtns = {};
  SECTIONS.forEach(function (s) {
    var b = el("button", "cfgTab", s[1]);
    b.setAttribute("data-sec", s[0]);
    b.onclick = function () { show(s[0], true); };
    bar.appendChild(b);
    tabBtns[s[0]] = b;
    var p = el("div", "cfgPage");
    p.id = "cfgPage_" + s[0];
    pages[s[0]] = p;
  });

  function put(sec, node) { if (node) pages[sec].appendChild(node); }
  function putGroup(sec, g, keepHead) {
    if (!g) return;
    if (keepHead !== false) put(sec, g.head); else if (g.head.parentNode) g.head.parentNode.removeChild(g.head);
    g.nodes.forEach(function (n) { put(sec, n); });
  }

  // ---------- SETUP checklist
  var setup = pages.setup;
  var summary = el("div", "cfgSetupSummary", "SETUP");
  summary.id = "cfgSetupSummary";
  setup.appendChild(summary);

  function card(title, help, key) {
    var c = el("div", "cfgCard");
    var top = el("div", "cfgCardTop");
    var txt = el("div", "cfgCardTxt");
    txt.appendChild(el("div", "cfgCardTitle", title));
    var d = el("div", "cfgCardHelp", help || "");
    txt.appendChild(d);
    top.appendChild(txt);
    var chip = el("span", "cfgChip warn", "");
    chip.id = "cfgChip_" + key;
    top.appendChild(chip);
    c.appendChild(top);
    var body = el("div", "cfgCardBody");
    c.appendChild(body);
    setup.appendChild(c);
    return { card: c, body: body, help: d, chip: chip, top: top };
  }

  var tele = grp("STAR CITIZEN 5.0 TELEMETRY") || grp("TELEMETRY");
  var c1 = card("1 · STAR CITIZEN FOLDER", "Where Star Citizen is installed. Found automatically; use BROWSE only if it says not found.", "folder");
  var c2 = card("2 · GAME TELEMETRY", "Lets the Dash read your ship data. Turn it on once, then restart Star Citizen.", "telemetry");
  var c3 = card("3 · PHONE / TABLET", "Scan with a tablet or phone on the same Wi-Fi to open Dash.", "pairing");
  var c4 = card("4 · DISCORD QRF", "Connect Discord once so the QRF button can call your org for help.", "discord");
  var c5 = card("STAR CITIZEN KEYBINDS", "Copy your key bindings so the Dash buttons press the right keys.", "keybinds");

  if (tele) {
    tele.nodes.forEach(function (n) {
      if (n.id === "quitDashRow") return;
      var folderish = n.querySelector && (n.querySelector("#scFolder") || n.querySelector("#scFolderNow"));
      if (n.id === "scFolderStat") { c1.body.appendChild(n); return; }
      if (folderish) { c1.body.appendChild(n); return; }
      if (n.querySelector && n.querySelector("#tcOn")) {
        c2.body.appendChild(n);
        if ($("tcOn")) $("tcOn").textContent = "TURN ON TELEMETRY";
        if ($("tcOff")) $("tcOff").textContent = "TURN OFF";
        if ($("acEn")) { $("acEn").setAttribute("data-adv", "1"); }
        return;
      }
      if (n.id === "tcStat") { c2.body.appendChild(n); return; }
      c1.body.appendChild(n);
    });
    if (tele.head.parentNode) tele.head.parentNode.removeChild(tele.head);
  }
  // TELEMETRY ACTIONS belongs with the other automation switches
  var advActions = null;
  if ($("acEn")) { advActions = $("acEn"); }

  var pair = grp("PAIRING");
  if (pair) {
    var wrap = null;
    pair.nodes.forEach(function (n) { if (n.classList && n.classList.contains("pairwrap")) wrap = n; });
    if (wrap) {
      var qr = $("lanQr");
      if (qr) c3.body.appendChild(qr);
      var info = wrap.querySelector(".pairinfo");
      if (info) {
        var col = el("div", "cfgPairCol");
        ["lanUrl", "lanPortNote"].forEach(function (id) { if ($(id)) col.appendChild($(id)); });
        var scan = info.querySelector('[data-i18n="pair.scan"]');
        if (scan && scan.parentNode) scan.parentNode.removeChild(scan);
        c3.body.appendChild(col);
      }
    }
  }

  var dc = el("button", "cyan", "CONNECT DISCORD");
  dc.id = "cfgSetupDiscord";
  dc.onclick = function () {
    show("addons", true);
    var q = $("qrfConnect");
    if (q) { try { q.scrollIntoView({ block: "center" }); } catch (e) {} }
  };
  c4.top.appendChild(dc);

  var controls = grp("CONTROLS");
  if ($("syncBtn")) { var r = $("syncBtn").parentNode; c5.body.appendChild(r); }
  if ($("syncStatus")) c5.body.appendChild($("syncStatus"));
  var again = el("button", "cyan", "RUN SETUP AGAIN");
  again.id = "cfgRerunWizard";
  again.style.minHeight = "44px";
  again.style.marginTop = "8px";
  again.onclick = function () {
    var modal = $("cfgModal");
    if (modal) modal.classList.remove("open");
    if (window.apexSetupWizard) window.apexSetupWizard.rerun();
  };
  setup.appendChild(again);

  // ---------- DISPLAY
  putGroup("display", grp("LANGUAGE"));
  putGroup("display", grp("VIEW"));

  // ---------- BETTY / ADD-ONS
  putGroup("betty", grp("BETTY"));
  putGroup("addons", grp("ADD-ONS"));
  if ($("addonsGuide")) $("addonsGuide").style.display = "none";
  if ($("addonsGuide")) $("addonsGuide").hidden = true;

  // ---------- ADVANCED
  if (controls) {
    put("advanced", controls.head);
    controls.nodes.forEach(function (n) { put("advanced", n); });
  }
  if (pair) {
    pair.nodes.forEach(function (n) {
      if (n.classList && n.classList.contains("pairwrap")) {
        // QR moved to SETUP; keep the OBS address here
        var info = n.querySelector(".pairinfo");
        if (info) pages.advanced.appendChild(info);
        if (n.parentNode) n.parentNode.removeChild(n);
      } else put("advanced", n);
    });
    if (pair.head.parentNode) pair.head.parentNode.removeChild(pair.head);
  }
  ["AUTOMATION", "AFK", "AUTO-DECOY", "OFFLINE VOICE"].forEach(function (k) { putGroup("advanced", grp(k)); });
  if (advActions) {
    var h = el("div", "h", "<span>TELEMETRY ACTIONS</span>");
    put("advanced", h);
    var row = el("div", "cfgrow");
    row.appendChild(advActions);
    put("advanced", row);
  }
  // anything left over (classic link etc.) goes to ADVANCED
  Array.prototype.slice.call(dlg.children).forEach(function (n) {
    if (n === header || n === bar) return;
    if (n.classList && n.classList.contains("cfgPage")) return;
    if (n.id === "quitDashRow") return;
    put("advanced", n);
  });

  // ---------- header: SETUP GUIDE, version, QUIT DASH, CLOSE
  var quitRow = $("quitDashRow");
  var ver = el("span", "cfgVer", "");
  ver.id = "cfgVer";
  var close = $("cfgClose");
  if (header) {
    if (close) { header.insertBefore(ver, close); } else header.appendChild(ver);
    if (quitRow) {
      var qb = $("quitDashBtn");
      var help = quitRow.querySelector("span");
      if (help) { help.className = "cfgQuitHelp"; help.textContent = "Stops the whole Dash on this PC."; }
      if (qb) { qb.style.height = "40px"; qb.style.width = "auto"; qb.style.padding = "0 14px"; }
      quitRow.className = "cfgQuitRow";
      if (close) header.insertBefore(quitRow, close); else header.appendChild(quitRow);
    }
  }
  try {
    fetch("/api/whoami").then(function (r) { return r.json(); }).then(function (j) {
      if (j && j.version) ver.textContent = "v" + String(j.version).replace(/^v/, "");
    }).catch(function () {});
  } catch (e) {}

  dlg.appendChild(bar);
  SECTIONS.forEach(function (s) { dlg.appendChild(pages[s[0]]); });

  var current = "setup", picked = false, lastStatus = null;
  function show(sec, user) {
    if (!pages[sec]) sec = "setup";
    current = sec;
    if (user) picked = true;
    SECTIONS.forEach(function (s) {
      pages[s[0]].style.display = s[0] === sec ? "" : "none";
      tabBtns[s[0]].classList.toggle("on", s[0] === sec);
    });
    dlg.scrollTop = 0;
  }
  window.apexCfgShow = show;

  function chip(key, kind, text) {
    var c = $("cfgChip_" + key);
    if (!c) return;
    c.className = "cfgChip " + kind;
    c.textContent = text || "";
  }
  function refresh() {
    fetch("/api/setup-status", { cache: "no-store" }).then(function (r) { return r.json(); }).then(function (j) {
      if (!j || !j.steps) return;
      lastStatus = j;
      summary.textContent = "SETUP  ·  " + (j.summary || "");
      ["folder", "telemetry", "pairing", "discord"].forEach(function (k) {
        var s = j.steps[k];
        if (!s) return;
        chip(k, s.ok ? "ok" : (s.optional ? "warn" : "bad"), s.chip);
        var c = $("cfgChip_" + k);
        var cardEl = c && c.parentNode && c.parentNode.parentNode;
        var d = cardEl && cardEl.querySelector(".cfgCardHelp");
        // phone / tablet keeps its plain help line; the address is shown next to the QR code
        if (d && s.detail && k !== "folder" && k !== "pairing") d.textContent = s.detail;
        if (d && s.detail && k === "folder" && s.ok) d.textContent = s.detail;
      });
      var st = $("syncStatus");
      var synced = !!(st && st.textContent.trim() && !/not synced/i.test(st.textContent));
      chip("keybinds", synced ? "ok" : "warn", synced ? "Synced ✓" : "Not synced yet");
      if ($("cfgSetupDiscord")) $("cfgSetupDiscord").style.display = (j.steps.discord && j.steps.discord.ok) ? "none" : "";
      // opened on SETUP while something required is red; otherwise go back to the last section used
      if (!picked && !j.any_red && current === "setup") {
        var last = "setup";
        try { last = localStorage.getItem("apexCfgSection") || "setup"; } catch (e) {}
        if (last !== "setup") show(last, false);
      }
    }).catch(function () {});
  }
  var origShow = show;
  show = function (sec, user) {
    origShow(sec, user);
    if (user) { try { localStorage.setItem("apexCfgSection", current); } catch (e) {} }
  };
  window.apexCfgShow = show;

  var cfgBtn = $("cfgBtn");
  if (cfgBtn) cfgBtn.addEventListener("click", function () {
    picked = false;
    show("setup", false);
    refresh();
  });
  show("setup", false);
  plainLabels();
  setTimeout(plainLabels, 1500);

  function plainLabels() {
    if ($("tcOn")) $("tcOn").textContent = "TURN ON TELEMETRY";
    if ($("tcOff")) $("tcOff").textContent = "TURN OFF";
    // the sync button row may have been carried back by its old group; keep it on the SETUP card
    var sb = $("syncBtn");
    var card5 = $("cfgChip_keybinds");
    if (sb && card5) {
      var body = card5.parentNode.parentNode.querySelector(".cfgCardBody");
      if (body && sb.parentNode.parentNode !== body) body.appendChild(sb.parentNode);
      if ($("syncStatus") && $("syncStatus").parentNode !== body) body.appendChild($("syncStatus"));
    }
    // classic dashboard link belongs in ADVANCED
    var links = document.querySelectorAll('#cfgPage_setup a[href="/classic"]');
    Array.prototype.forEach.call(links, function (a) { pages.advanced.appendChild(a.parentNode); });
    if ($("acEn") && $("acEn").closest("#cfgPage_setup")) {
      var row = $("acEn").closest(".cfgrow") || $("acEn").parentNode;
      var holder = $("acEnAdvRow");
      if (!holder) {
        holder = el("div", "cfgrow");
        holder.id = "acEnAdvRow";
        var h = el("div", "h", "<span>TELEMETRY ACTIONS</span>");
        pages.advanced.appendChild(h);
        pages.advanced.appendChild(holder);
      }
      holder.appendChild($("acEn"));
    }
  }

  // plain wording for telemetry status messages
  var tcStat = $("tcStat");
  if (tcStat && window.MutationObserver) {
    new MutationObserver(function () {
      var t = tcStat.textContent || "";
      var n = t.replace(/ in user\.cfg/g, "").replace(/user\.cfg/g, "game settings");
      if (n !== t) tcStat.textContent = n;
    }).observe(tcStat, { childList: true, characterData: true, subtree: true });
  }
})();
