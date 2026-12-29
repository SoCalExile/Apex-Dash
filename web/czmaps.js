/* Apex Dash - CONTESTED ZONE MAPS panel for the Kindle / browser dash.
   Self-contained: adds a "CZ MAPS" button to the top bar and a full-screen viewer.
   Map list comes from /static/cz/index.json (mirror of maps/cz/index.json). */
(function () {
  "use strict";
  if (window.__apexCzMaps) return;
  window.__apexCzMaps = true;

  var INDEX_URL = "/static/cz/index.json";
  var IMG_BASE = "/static/cz/";
  var data = null, zi = 0, fi = 0;
  var view = { s: 1, x: 0, y: 0, fit: 1 };
  var ptrs = {}, pinch = null, drag = null, lastTap = 0;

  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }

  var css = ""
    + "#czBtn{height:34px;min-width:78px;font-size:12px;padding:0 8px}"
    + "#czPanel{position:fixed;inset:0;z-index:1200;display:none;background:#04080f;color:#cfe7ff;font-family:'Segoe UI',Roboto,Arial,sans-serif;flex-direction:column}"
    + "#czPanel.open{display:flex}"
    + "#czHead{flex:0 0 auto;display:flex;align-items:center;gap:8px;padding:6px 8px;background:#06111e;border-bottom:1px solid #153a54}"
    + "#czHead .czTitle{font-weight:900;letter-spacing:.14em;color:#8fe3ff;font-size:18px;white-space:nowrap}"
    + "#czHead .czSub{color:#6f9fc4;font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;flex:1;min-width:0}"
    + "#czPanel button{font-family:inherit;color:#c6e8ff;background:linear-gradient(#0c2236,#071625);border:1px solid #1f4a6b;font-weight:800;letter-spacing:.06em;cursor:pointer;padding:0 10px;clip-path:polygon(7px 0,100% 0,100% calc(100% - 7px),calc(100% - 7px) 100%,0 100%,0 7px)}"
    + "#czPanel button:active{filter:brightness(1.5)}"
    + "#czPanel button.sel{background:#0d3a55;color:#e8fbff;border-color:#3fd8ff;box-shadow:0 0 8px rgba(63,216,255,.35) inset}"
    + "#czHead button{height:44px;min-width:56px;font-size:16px}"
    + "#czBody{flex:1;display:flex;min-height:0}"
    + "#czZones{flex:0 0 210px;display:flex;flex-direction:column;gap:6px;padding:6px;background:#06111e;border-right:1px solid #153a54;overflow:auto}"
    + "#czZones .czLbl{font-size:11px;font-weight:800;letter-spacing:.16em;color:#6f9fc4;padding:2px 4px}"
    + "#czZones button{flex:1 1 0;min-height:56px;display:flex;flex-direction:column;align-items:flex-start;justify-content:center;text-align:left;padding:4px 12px}"
    + "#czZones button .n{font-size:18px;font-weight:900}"
    + "#czZones button .s{font-size:11px;color:#8fd3ff;font-weight:600;letter-spacing:.02em;margin-top:2px}"
    + "#czMain{flex:1;display:flex;flex-direction:column;min-width:0;min-height:0}"
    + "#czFloors{flex:0 0 auto;display:flex;align-items:center;gap:6px;padding:6px}"
    + "#czFloors button{height:46px;font-size:15px}"
    + "#czFloors .czFloor{flex:1 1 0;min-width:0}"
    + "#czFloors .czNav{flex:0 0 64px;font-size:22px}"
    + "#czStage{flex:1;position:relative;overflow:hidden;background:#02050a;touch-action:none;min-height:0}"
    + "#czImg{position:absolute;left:0;top:0;transform-origin:0 0;will-change:transform;-webkit-user-drag:none;user-select:none;pointer-events:none}"
    + "#czHint{position:absolute;left:8px;bottom:6px;font-size:12px;color:#6f9fc4;background:rgba(4,8,15,.7);padding:2px 6px;pointer-events:none}"
    + "#czFoot{flex:0 0 auto;display:flex;align-items:center;gap:8px;padding:4px 8px;font-size:12px;color:#6f9fc4;border-top:1px solid #153a54;background:#06111e}"
    + "#czFoot .czCredit{flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}"
    + "#czFoot button{height:36px;font-size:13px}"
    + "#czNotes{position:absolute;right:10px;top:10px;width:min(460px,80%);max-height:80%;overflow:auto;display:none;background:rgba(4,12,22,.95);border:2px solid #28e0ff;padding:10px 14px;font-size:15px;line-height:1.45;z-index:3}"
    + "#czNotes.open{display:block}"
    + "#czNotes h4{margin:0 0 6px;color:#8fe3ff;letter-spacing:.12em}"
    + "#czNotes li{margin:3px 0}"
    + "#czMsg{position:absolute;inset:0;display:none;align-items:center;justify-content:center;font-size:18px;color:#ffb62e;text-align:center;padding:20px}"
    + "@media (max-width:900px),(max-height:560px){#czBody{flex-direction:column}#czZones{flex:0 0 auto;flex-direction:row;border-right:0;border-bottom:1px solid #153a54;overflow-x:auto}#czZones .czLbl{display:none}#czZones button{flex:1 0 auto;min-height:48px}#czZones button .n{font-size:15px}#czZones button .s{display:none}}";

  var panel, stage, img, zonesBox, floorsBox, titleEl, subEl, creditEl, notesBox, msgEl, hintEl;

  function build() {
    var st = el("style"); st.textContent = css; document.head.appendChild(st);
    var btn = el("button", "tbtn", "CZ MAPS"); btn.id = "czBtn"; btn.title = "Contested Zone maps: Checkmate, Orbituary, Ruin Station, Supervisor, Executive Hangar";
    btn.onclick = open;
    var views = document.getElementById("views");
    if (views && views.parentNode) views.parentNode.insertBefore(btn, views.nextSibling);
    else document.body.appendChild(btn);

    panel = el("div"); panel.id = "czPanel";
    var head = el("div"); head.id = "czHead";
    titleEl = el("span", "czTitle", "CONTESTED ZONE MAPS");
    subEl = el("span", "czSub", "");
    head.appendChild(titleEl); head.appendChild(subEl);
    [["−", function () { zoomAt(1 / 1.4); }], ["+", function () { zoomAt(1.4); }], ["FIT", fit]].forEach(function (b) {
      var x = el("button", "", b[0]); x.onclick = b[1]; x.setAttribute("aria-label", b[0] === "FIT" ? "Fit map" : "Zoom " + b[0]); head.appendChild(x);
    });
    var nb = el("button", "", "TIPS"); nb.onclick = function () { notesBox.classList.toggle("open"); }; head.appendChild(nb);
    var cb = el("button", "", "✕ CLOSE"); cb.onclick = close; head.appendChild(cb);
    panel.appendChild(head);

    var body = el("div"); body.id = "czBody";
    zonesBox = el("div"); zonesBox.id = "czZones";
    body.appendChild(zonesBox);
    var main = el("div"); main.id = "czMain";
    floorsBox = el("div"); floorsBox.id = "czFloors";
    main.appendChild(floorsBox);
    stage = el("div"); stage.id = "czStage";
    img = el("img"); img.id = "czImg"; img.alt = "Contested zone map"; img.draggable = false;
    stage.appendChild(img);
    hintEl = el("div", "", "Pinch or double-tap to zoom · drag to move"); hintEl.id = "czHint";
    stage.appendChild(hintEl);
    notesBox = el("div"); notesBox.id = "czNotes"; stage.appendChild(notesBox);
    msgEl = el("div"); msgEl.id = "czMsg"; stage.appendChild(msgEl);
    main.appendChild(stage);
    var foot = el("div"); foot.id = "czFoot";
    creditEl = el("span", "czCredit", ""); foot.appendChild(creditEl);
    main.appendChild(foot);
    body.appendChild(main);
    panel.appendChild(body);
    document.body.appendChild(panel);

    img.onload = function () { msgEl.style.display = "none"; fit(); };
    img.onerror = function () { msgEl.textContent = "Map image not found on the Dash PC."; msgEl.style.display = "flex"; };
    bindGestures();
    window.addEventListener("resize", function () { if (panel.classList.contains("open")) fit(); });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && panel.classList.contains("open")) close(); });
  }

  function loadIndex(cb) {
    if (data) { cb(); return; }
    fetch(INDEX_URL, { cache: "no-cache" }).then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (j) { data = j; cb(); })
      .catch(function () { data = null; msgEl.textContent = "Contested Zone map list not found (web/cz/index.json)."; msgEl.style.display = "flex"; cb(); });
  }

  function open() {
    panel.classList.add("open");
    loadIndex(function () { renderZones(); show(zi, fi); });
  }
  function close() { panel.classList.remove("open"); notesBox.classList.remove("open"); }

  function zones() { return (data && data.zones) || []; }

  function renderZones() {
    zonesBox.innerHTML = "";
    zonesBox.appendChild(el("div", "czLbl", "PICK A ZONE"));
    zones().forEach(function (z, i) {
      var b = el("button"); b.setAttribute("data-zone", z.id);
      b.appendChild(el("span", "n", z.name));
      b.appendChild(el("span", "s", z.subtitle || ""));
      b.onclick = function () { show(i, 0); };
      zonesBox.appendChild(b);
    });
  }

  function renderFloors() {
    floorsBox.innerHTML = "";
    var z = zones()[zi]; if (!z) return;
    var fl = z.floors || [];
    var prev = el("button", "czNav", "◀"); prev.onclick = function () { show(zi, (fi - 1 + fl.length) % fl.length); };
    var next = el("button", "czNav", "▶"); next.onclick = function () { show(zi, (fi + 1) % fl.length); };
    if (fl.length > 1) floorsBox.appendChild(prev);
    fl.forEach(function (f, i) {
      var b = el("button", "czFloor" + (i === fi ? " sel" : ""), f.name + (fl.length > 1 ? "  (" + (i + 1) + "/" + fl.length + ")" : ""));
      b.setAttribute("data-floor", String(i));
      b.onclick = function () { show(zi, i); };
      floorsBox.appendChild(b);
    });
    if (fl.length > 1) floorsBox.appendChild(next);
  }

  function show(z, f) {
    var zs = zones(); if (!zs.length) return;
    zi = Math.max(0, Math.min(z, zs.length - 1));
    var zone = zs[zi];
    fi = Math.max(0, Math.min(f, (zone.floors || []).length - 1));
    var floor = (zone.floors || [])[fi] || {};
    Array.prototype.forEach.call(zonesBox.querySelectorAll("button"), function (b, i) { b.classList.toggle("sel", i === zi); });
    renderFloors();
    titleEl.textContent = zone.name;
    subEl.textContent = zone.subtitle || "";
    creditEl.textContent = (floor.credit || "") + (data && data.game_version ? "  ·  " + data.game_version : "");
    notesBox.innerHTML = "";
    notesBox.appendChild(el("h4", "", zone.name + " TIPS"));
    var ul = el("ul");
    (zone.notes || []).forEach(function (n) { ul.appendChild(el("li", "", n)); });
    notesBox.appendChild(ul);
    var src = IMG_BASE + floor.file;
    if (img.getAttribute("src") !== src) { msgEl.style.display = "none"; img.setAttribute("src", src); }
    else fit();
  }

  function apply() { img.style.transform = "translate(" + view.x + "px," + view.y + "px) scale(" + view.s + ")"; }
  function clamp() {
    var sw = stage.clientWidth, sh = stage.clientHeight;
    var iw = img.naturalWidth * view.s, ih = img.naturalHeight * view.s;
    if (iw <= sw) view.x = (sw - iw) / 2; else view.x = Math.min(0, Math.max(sw - iw, view.x));
    if (ih <= sh) view.y = (sh - ih) / 2; else view.y = Math.min(0, Math.max(sh - ih, view.y));
  }
  function fit() {
    if (!img.naturalWidth) return;
    var sw = stage.clientWidth, sh = stage.clientHeight;
    view.fit = Math.min(sw / img.naturalWidth, sh / img.naturalHeight);
    view.s = view.fit; view.x = 0; view.y = 0; clamp(); apply();
  }
  function zoomAt(k, cx, cy) {
    if (!img.naturalWidth) return;
    if (cx == null) { cx = stage.clientWidth / 2; cy = stage.clientHeight / 2; }
    var ns = Math.max(view.fit, Math.min(view.fit * 12, view.s * k));
    var r = ns / view.s;
    view.x = cx - (cx - view.x) * r; view.y = cy - (cy - view.y) * r;
    view.s = ns; clamp(); apply();
  }
  function local(e) { var r = stage.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top }; }
  function pts() { return Object.keys(ptrs).map(function (k) { return ptrs[k]; }); }

  function bindGestures() {
    stage.addEventListener("pointerdown", function (e) {
      stage.setPointerCapture && stage.setPointerCapture(e.pointerId);
      ptrs[e.pointerId] = local(e);
      var p = pts();
      if (p.length === 1) {
        drag = { x: p[0].x, y: p[0].y, vx: view.x, vy: view.y };
        var now = Date.now();
        if (now - lastTap < 320) { if (view.s > view.fit * 1.05) fit(); else zoomAt(3, p[0].x, p[0].y); lastTap = 0; }
        else lastTap = now;
      } else if (p.length === 2) {
        drag = null;
        pinch = { d: dist(p[0], p[1]), s: view.s };
      }
      e.preventDefault();
    });
    stage.addEventListener("pointermove", function (e) {
      if (!(e.pointerId in ptrs)) return;
      ptrs[e.pointerId] = local(e);
      var p = pts();
      if (p.length >= 2 && pinch) {
        var d = dist(p[0], p[1]);
        var cx = (p[0].x + p[1].x) / 2, cy = (p[0].y + p[1].y) / 2;
        if (pinch.d > 0) zoomAt((pinch.s * d / pinch.d) / view.s, cx, cy);
      } else if (p.length === 1 && drag) {
        view.x = drag.vx + (p[0].x - drag.x); view.y = drag.vy + (p[0].y - drag.y); clamp(); apply();
      }
    });
    function up(e) {
      delete ptrs[e.pointerId];
      var p = pts();
      pinch = null;
      drag = p.length === 1 ? { x: p[0].x, y: p[0].y, vx: view.x, vy: view.y } : null;
    }
    stage.addEventListener("pointerup", up);
    stage.addEventListener("pointercancel", up);
    stage.addEventListener("wheel", function (e) { var l = local(e); zoomAt(e.deltaY < 0 ? 1.2 : 1 / 1.2, l.x, l.y); e.preventDefault(); }, { passive: false });
    stage.addEventListener("dblclick", function (e) { /* handled by double-tap timing */ e.preventDefault(); });
  }
  function dist(a, b) { var dx = a.x - b.x, dy = a.y - b.y; return Math.sqrt(dx * dx + dy * dy); }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", build); else build();
})();
