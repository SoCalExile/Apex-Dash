// Apex Dynamics QRF relay - Cloudflare Worker (zero dependencies, Web Crypto HMAC-SHA256).
// Members sign in with Discord (identify); every alert re-checks live guild membership + org role,
// so anyone who leaves or is kicked loses access instantly. The #qrf webhook never leaves Cloudflare.

const enc = new TextEncoder();
const dec = new TextDecoder();
const STATE_TTL_S = 600;
const DISCORD_API = "https://discord.com/api/v10";

const org = (env) => env.ORG_NAME || "Apex Dynamics";
const json = (obj, status = 200) =>
  new Response(JSON.stringify(obj), { status, headers: { "content-type": "application/json", "cache-control": "no-store" } });
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function page(title, body, status = 200) {
  const html = `<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>${esc(title)}</title><style>body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
background:#070d14;color:#d6e6f5;font:16px/1.5 system-ui,Segoe UI,sans-serif}.c{max-width:520px;padding:32px;border:1px solid #1e3a52;
border-radius:10px;background:#0b1622}h1{margin:0 0 12px;font-size:22px;color:${status < 400 ? "#3dff9a" : "#ff6b6b"}}</style></head>
<body><div class="c"><h1>${esc(title)}</h1><p>${body}</p></div></body></html>`;
  return new Response(html, { status, headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" } });
}

// ---- signing -----------------------------------------------------------------
const b64u = (bytes) => btoa(String.fromCharCode(...new Uint8Array(bytes))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const unb64u = (s) => {
  s = s.replace(/-/g, "+").replace(/_/g, "/");
  while (s.length % 4) s += "=";
  return Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
};
async function hmacKey(secret) {
  return crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
}
async function sign(obj, secret) {
  const body = b64u(enc.encode(JSON.stringify(obj)));
  const sig = await crypto.subtle.sign("HMAC", await hmacKey(secret), enc.encode(body));
  return body + "." + b64u(sig);
}
function safeEqual(a, b) {
  if (a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return d === 0;
}
async function verify(token, secret) {
  if (typeof token !== "string" || token.length > 2048) return null;
  const parts = token.split(".");
  if (parts.length !== 2 || !parts[0] || !parts[1]) return null;
  const sig = await crypto.subtle.sign("HMAC", await hmacKey(secret), enc.encode(parts[0]));
  if (!safeEqual(b64u(sig), parts[1])) return null;
  try { return JSON.parse(dec.decode(unb64u(parts[0]))); } catch { return null; }
}

// ---- Discord -----------------------------------------------------------------
async function isActiveMember(env, uid) {
  const r = await fetch(`${DISCORD_API}/guilds/${env.DISCORD_GUILD_ID}/members/${encodeURIComponent(uid)}`,
    { headers: { Authorization: "Bot " + env.DISCORD_BOT_TOKEN } });
  if (r.status !== 200) return false;
  const m = await r.json().catch(() => null);
  if (!m) return false;
  const need = String(env.REQUIRED_ROLE_ID || "").trim();
  return !need || (Array.isArray(m.roles) && m.roles.includes(need));
}

// ---- routes ------------------------------------------------------------------
async function login(url, env) {
  const portStr = url.searchParams.get("port") || "";
  const nonce = url.searchParams.get("state") || "";
  if (!/^\d{4,5}$/.test(portStr) || +portStr < 1024 || +portStr > 65535)
    return page("Invalid login link", "The port in this link is not valid. Start again from Dash CONFIG &gt; ADD-ONS.", 400);
  if (!/^[A-Za-z0-9_-]{8,128}$/.test(nonce))
    return page("Invalid login link", "This login link is incomplete. Start again from Dash CONFIG &gt; ADD-ONS.", 400);
  const state = await sign({ port: +portStr, nonce, iat: Math.floor(Date.now() / 1000) }, env.TOKEN_SECRET);
  const q = new URLSearchParams({ client_id: env.DISCORD_CLIENT_ID, response_type: "code", scope: "identify",
    redirect_uri: url.origin + "/callback", state });
  return Response.redirect("https://discord.com/oauth2/authorize?" + q, 302);
}

async function callback(url, env) {
  const st = await verify(url.searchParams.get("state") || "", env.TOKEN_SECRET);
  if (st && st.web === 1 && st.pin) return await pinCallback(url, env, st);
  const now = Math.floor(Date.now() / 1000);
  if (!st || typeof st.iat !== "number" || now - st.iat > STATE_TTL_S || st.iat - now > 60)
    return page("Login expired", "This Discord login took too long or was not started by Dash. Tap CONNECT DISCORD again.", 400);
  const code = url.searchParams.get("code");
  if (!code) return page("Login cancelled", "Discord did not return a login code. You can close this tab and try again.", 400);

  const tr = await fetch(`${DISCORD_API}/oauth2/token`, { method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ client_id: env.DISCORD_CLIENT_ID, client_secret: env.DISCORD_CLIENT_SECRET,
      grant_type: "authorization_code", code, redirect_uri: url.origin + "/callback" }) });
  const tok = tr.ok ? await tr.json().catch(() => null) : null;
  if (!tok || !tok.access_token) return page("Discord login failed", "Could not finish the Discord login. Close this tab and tap CONNECT DISCORD again.", 502);

  const ur = await fetch(`${DISCORD_API}/users/@me`, { headers: { Authorization: "Bearer " + tok.access_token } });
  const me = ur.ok ? await ur.json().catch(() => null) : null;
  if (!me || !me.id) return page("Discord login failed", "Could not read your Discord profile. Close this tab and try again.", 502);

  if (!(await isActiveMember(env, me.id)))
    return page("Not an org member", `You must be an active member of ${esc(org(env))} on Discord to use the QRF panic button.`, 403);

  const user = String(me.global_name || me.username || me.id).slice(0, 64);
  const token = await sign({ uid: me.id, user, iat: now }, env.TOKEN_SECRET);
  const q = new URLSearchParams({ token, user, state: st.nonce });
  return Response.redirect(`http://127.0.0.1:${st.port}/api/qrf/callback?${q}`, 302);
}

function cleanEmbed(e) {
  if (!e || typeof e !== "object" || Array.isArray(e)) return null;
  const out = {};
  for (const k of ["title", "description", "url", "color", "timestamp", "fields", "footer"]) if (e[k] !== undefined) out[k] = e[k];
  if (typeof out.title === "string") out.title = out.title.slice(0, 256);
  if (typeof out.description === "string") out.description = out.description.slice(0, 4000);
  if (Array.isArray(out.fields))
    out.fields = out.fields.slice(0, 25).filter((f) => f && typeof f === "object").map((f) => ({
      name: String(f.name ?? "").slice(0, 256) || "\u200b", value: String(f.value ?? "").slice(0, 1024) || "\u200b", inline: !!f.inline }));
  return out;
}

async function alert(req, env) {
  const auth = req.headers.get("authorization") || "";
  const tok = await verify(auth.startsWith("Bearer ") ? auth.slice(7).trim() : "", env.TOKEN_SECRET);
  if (!tok || !tok.uid) return json({ ok: false, error: "Not signed in - tap CONNECT DISCORD in CONFIG > ADD-ONS" }, 401);
  if (!(await isActiveMember(env, tok.uid)))
    return json({ ok: false, error: "Not an active org member", revoked: true }, 403);

  let body;
  try { body = await req.json(); } catch { body = null; }
  const test = !!(body && body.test === true);
  const kind = String((body && body.kind) || "mayday");
  const allClear = kind === "all_clear";
  const threatUpdate = kind === "threat_update";
  // NB-76: a line written by the Dash (org QRF protocol). Mentions inside it are stripped; only the
  // worker itself may add the @QRF role ping, and never for a test, an ALL CLEAR or an edit.
  const line = cleanLine(body && body.content);
  let embed = cleanEmbed(body && (body.embed || (Array.isArray(body.embeds) ? body.embeds[0] : null)));
  if (!embed && !allClear) return json({ ok: false, error: "Bad alert body (embed required)" }, 400);

  const who = String(tok.user || tok.uid).slice(0, 64);
  if (embed) {
    embed.author = { name: ("Sent by " + who + " (verified Discord)").slice(0, 256) };
    const foot = embed.footer && typeof embed.footer.text === "string" ? embed.footer.text : "";
    embed.footer = { text: (foot.indexOf("Scramble/QRF") >= 0 ? foot : org(env) + " Flight Dash").slice(0, 2048) };
  }
  const role = String(env.QRF_ROLE_ID || "").trim();
  const ping = !test && !allClear && !threatUpdate && /^\d{5,25}$/.test(role);
  let text;
  if (allClear) text = line || "\u2705 All clear. Stand down.";
  else if (line) text = (test ? "\u2705 **APEX DASH QRF TEST** \u00b7 " : "") + line;
  else text = test ? "\u2705 **APEX DASH QRF TEST**" : "\ud83d\udea8 **QRF / MAYDAY ALERT**";
  const payload = {
    content: ((ping ? "<@&" + role + ">" + (line ? " \u2014 " : " ") : "") + text).slice(0, 2000),
    embeds: embed ? [embed] : [],
    allowed_mentions: { parse: [], roles: ping ? [role] : [], users: [] },
  };
  let url = env.DISCORD_WEBHOOK_URL;
  let method = "POST";
  if (threatUpdate) {
    const mid = String((body && body.message_id) || "");
    if (!/^\d{5,25}$/.test(mid)) return json({ ok: false, error: "Bad message id" }, 400);
    url = url.replace(/\/+$/, "") + "/messages/" + mid;
    method = "PATCH";
  } else {
    url = url + (url.indexOf("?") >= 0 ? "&" : "?") + "wait=true";
  }
  const r = await fetch(url, { method, headers: { "content-type": "application/json" },
    body: JSON.stringify(payload) });
  if (!r.ok) return json({ ok: false, error: "Discord did not accept the alert (HTTP " + r.status + ")" }, 502);
  let id = "";
  try { const m = await r.json(); id = m && m.id ? String(m.id) : ""; } catch (e) { id = ""; }
  // NB-77: remember the alert position so /pin/<alertId> can drop it on a responder's Dash
  const aid = String((body && body.alert_id) || "");
  if (!allClear && PIN_ID_RE.test(aid)) {
    const pin = cleanPin(body && body.pin);
    if (pin) {
      pin.owner = String(tok.uid);
      // Discord already accepted the alert. A pin-store failure must not turn that into HTTP 500,
      // or the Dash treats the MAYDAY as failed and never opens the popup / ALL CLEAR.
      try { await pinStore(env, "put", { id: aid, pin }); } catch (e) {}
    }
  }
  return json({ ok: true, test, message_id: id });
}

function cleanLine(v) {
  if (typeof v !== "string") return "";
  return v.replace(/<@[!&]?\d+>/g, "").replace(/@(everyone|here)/gi, "(everyone)").replace(/\s+/g, " ").trim().slice(0, 1500);
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    try {
      if (req.method === "GET" && url.pathname === "/health") return json({ ok: true, org: org(env) });
      if (req.method === "GET" && url.pathname === "/login") return await login(url, env);
      if (req.method === "GET" && url.pathname === "/callback") return await callback(url, env);
      if (req.method === "POST" && url.pathname === "/alert") return await alert(req, env);
      if (req.method === "GET" && url.pathname.startsWith("/pin/")) return await pinLink(req, env, url);
      if (url.pathname === "/org" || url.pathname.startsWith("/org/")) return await orgRoute(req, env, url);
      return json({ ok: false, error: "Not found" }, 404);
    } catch (e) {
      return json({ ok: false, error: "Relay error" }, 500);   // never echo secrets
    }
  },
};

// ============================================================================================
// Wave 2 - org relay: player beacons, crowdsourced interdiction alerts, party fleet health, op rosters.
// Same sign-in as QRF: "Authorization: Bearer <personal token>" issued by /callback after Discord login.
// Shared state lives in one Durable Object (binding ORG_RELAY, class OrgRelay). If the binding is not
// configured the Worker falls back to per-isolate memory (fine for a quick test, not durable).
// ============================================================================================
const ORG_BEACON_TYPES = ["MEDICAL", "REINFORCEMENTS", "MINING", "FUEL"];
const ORG_VISIBILITIES = ["ORG", "FRIENDS", "SERVER"];
const ORG_THREATS = ["LOW", "MEDIUM", "HIGH"];
const ORG_ROLES = ["PILOT", "GUNNER", "MEDIC", "ESCORT", "LOGISTICS", "MINING", "QRF"];
const ORG_RATE_TAGS = ["GREAT HELP", "FAST", "FRIENDLY", "LATE", "NO SHOW"];
const ORG_BEACON_TTL_S = 3600;
const ORG_SESSION_TTL_S = 4 * 3600;
const ORG_PARTY_STALE_S = 30;
const ORG_PARTY_IDLE_S = 3600;
const ORG_OP_TTL_S = 48 * 3600;
const ORG_WRITES_PER_MIN = 120;
const ORG_SHARD_TTL_S = 300;
const ORG_BFS_TTL_S = 30;   // Blue-Force Squadron heartbeat expiry
function shardShort(sid) {
  const m = /^(?:[a-z]+_)?([a-z]{2,4}\d[a-z]?)_(\d+)(?:_(\d+))?$/i.exec(String(sid || ""));
  if (!m) return { short: String(sid || ""), region: "" };
  const c = m[1].toLowerCase();
  let region = c.toUpperCase();
  if (c.startsWith("use1") || c.startsWith("use2")) region = "US-E";
  else if (c.startsWith("usw1") || c.startsWith("usw2")) region = "US-W";
  else if (/^eu[cwn]\d/.test(c)) region = "EU";
  else if (c.startsWith("apse2")) region = "AUS";
  else if (c.startsWith("apse1")) region = "SEA";
  else if (c.startsWith("apne") || c.startsWith("aps1")) region = "ASIA";
  const num = m[3] || "";
  return { short: num ? region + " #" + num : region, region };
}
const ORG_MEMBER_RECHECK_S = 300;
const ORG_MAX_BODY = 8192;

const oStr = (v, n = 64) => String(v ?? "").replace(/\s+/g, " ").trim().slice(0, n);
const oNum = (v) => { const x = typeof v === "number" ? v : parseFloat(v); return Number.isFinite(x) ? x : null; };
const oChoice = (v, allowed, dflt) => { const s = oStr(v, 32).toUpperCase(); return allowed.includes(s) ? s : dflt; };
function oPct(v) {
  let x = oNum(v);
  if (x === null) return null;
  if (x >= 0 && x <= 1) x *= 100;
  return Math.round(Math.max(0, Math.min(100, x)));
}
function oFriends(v) {
  if (typeof v === "string") v = v.split(/[,;\n]/);
  const out = [];
  for (const x of Array.isArray(v) ? v : []) {
    const s = oStr(x, 40);
    if (s && !out.some((o) => o.toLowerCase() === s.toLowerCase())) out.push(s);
  }
  return out.slice(0, 50);
}
function oTtlMin(v) {
  const x = oNum(v);
  if (x === null) return 30;
  return Math.max(5, Math.min(240, Math.round(x)));
}
const oPartyCode = (v) => oStr(v, 16).toUpperCase().replace(/[^A-Z0-9-]/g, "").slice(0, 12);
const oNewPartyCode = () => "APEX-" + String(10 + Math.floor(Math.random() * 90));
const oId = () => crypto.randomUUID().replace(/-/g, "").slice(0, 10);

function oLocation(loc) {
  if (typeof loc === "string") return loc.trim() ? { text: oStr(loc, 120) } : {};
  if (!loc || typeof loc !== "object" || Array.isArray(loc)) return {};
  const out = {};
  if (loc.text) out.text = oStr(loc.text, 120);
  if (loc.body) out.body = oStr(loc.body, 60);
  const lat = oNum(loc.lat), lon = oNum(loc.lon);
  if (lat !== null && lon !== null && lat >= -90 && lat <= 90 && lon >= -180 && lon <= 180) {
    out.lat = Math.round(lat * 1e6) / 1e6;
    out.lon = Math.round(lon * 1e6) / 1e6;
  }
  return out;
}
function oDistanceKm(a, b) {
  a = oLocation(a); b = oLocation(b);
  if (a.lat === undefined || b.lat === undefined) return null;
  const ba = (a.body || "").toLowerCase(), bb = (b.body || "").toLowerCase();
  if (ba && bb && ba !== bb) return null;
  const R = 1000000;
  const rad = (d) => (d * Math.PI) / 180;
  const p1 = rad(a.lat), p2 = rad(b.lat), dl = rad(b.lon - a.lon);
  const h = Math.sin((p2 - p1) / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2;
  return (2 * R * Math.asin(Math.min(1, Math.sqrt(h)))) / 1000;
}
function oCorridor(a, b) {
  return [oStr(a, 60).toLowerCase(), oStr(b, 60).toLowerCase()].sort().join("|");
}

class OrgState {
  constructor() {
    this.beacons = {}; this.interdictions = {}; this.parties = {}; this.ops = {}; this.ratings = {}; this.hits = {};
    this.shardPresence = {};   // uid -> active shard heartbeat (TTL ~5 min)
    this.bfs = {};             // uid -> Blue-Force Squadron heartbeat (TTL 30 s)
  }
  static from(d) {
    const s = new OrgState();
    if (d && typeof d === "object") for (const k of ["beacons", "interdictions", "parties", "ops", "ratings", "shardPresence", "bfs"]) if (d[k]) s[k] = d[k];
    return s;
  }
  ratingOf(uid) {
    const r = this.ratings[uid] || {};
    const n = r.count || 0;
    return { rating_avg: n ? Math.round((r.sum / n) * 10) / 10 : null, rating_count: n };
  }
  rateOk(uid, now) {
    const hits = (this.hits[uid] || []).filter((t) => now - t < 60);
    if (hits.length >= ORG_WRITES_PER_MIN) { this.hits[uid] = hits; return false; }
    hits.push(now); this.hits[uid] = hits;
    return true;
  }
  prune(now) {
    for (const [k, b] of Object.entries(this.beacons)) if (now >= (b.expires || 0)) delete this.beacons[k];
    for (const [k, a] of Object.entries(this.interdictions)) if (now >= (a.expires || 0)) delete this.interdictions[k];
    for (const [uid, m] of Object.entries(this.shardPresence)) if (now - (m.updated || 0) > ORG_SHARD_TTL_S) delete this.shardPresence[uid];
    for (const [uid, m] of Object.entries(this.bfs)) if (now - (m.updated || 0) > ORG_BFS_TTL_S) delete this.bfs[uid];
    for (const [code, p] of Object.entries(this.parties)) {
      for (const [uid, m] of Object.entries(p.members)) if (now - (m.updated || 0) > ORG_PARTY_STALE_S) delete p.members[uid];
      if (now - (p.touched || 0) > ORG_PARTY_IDLE_S) delete this.parties[code];
    }
    for (const [k, o] of Object.entries(this.ops)) if (now >= (o.expires || 0)) delete this.ops[k];
  }

  // ---- beacons
  visible(b, me) {
    const cs = me.callsign.toLowerCase();
    if (b.owner_uid === me.uid) return true;
    if (b.session && b.session.responder_uid === me.uid) return true;
    if (b.visibility === "ORG" || b.visibility === "SERVER") return true;
    const aud = (b.audience || []).map((x) => x.toLowerCase());
    const fr = (b.owner_friends || []).map((x) => x.toLowerCase());
    return aud.includes(cs) || fr.includes(cs) || (b.applicants || []).some((a) => a.uid === me.uid);
  }
  beaconView(b, me, now) {
    const owner = b.owner_uid === me.uid;
    const out = {};
    for (const k of ["id", "type", "visibility", "owner_callsign", "ship", "note", "location", "status", "created", "expires"]) out[k] = b[k];
    if (b.shard_id) out.shard_id = b.shard_id;
    out.mine = owner;
    out.age_s = Math.max(0, now - b.created);
    out.owner_rating = this.ratingOf(b.owner_uid);
    const apps = b.applicants || [];
    out.applied = apps.some((a) => a.uid === me.uid);
    if (owner) out.applicants = apps.map((a) => ({ ...a, ...this.ratingOf(a.uid) }));
    else out.applicants_count = apps.length;
    const s = b.session;
    if (s && (owner || s.responder_uid === me.uid)) {
      const pos = s.positions || {};
      const other = owner ? s.responder_uid : b.owner_uid;
      out.session = {
        responder_callsign: s.responder_callsign,
        partner_callsign: owner ? s.responder_callsign : b.owner_callsign,
        partner_ship: (pos[other] || {}).ship || "",
        partner_location: (pos[other] || {}).location || {},
        distance_km: oDistanceKm((pos[me.uid] || {}).location, (pos[other] || {}).location),
        role: owner ? "requester" : "responder",
      };
    }
    return out;
  }
  beaconCreate(me, body, now) {
    const t = oChoice(body.type, ORG_BEACON_TYPES, "");
    if (!t) return [400, { ok: false, error: "Pick a beacon type" }];
    let ttl = oNum(body.ttl_s) || ORG_BEACON_TTL_S;
    ttl = Math.max(60, Math.min(6 * 3600, ttl));
    const b = {
      id: oId(), type: t, visibility: oChoice(body.visibility, ORG_VISIBILITIES, "ORG"),
      owner_uid: me.uid, owner_callsign: oStr(body.callsign, 40) || me.callsign,
      owner_friends: oFriends(body.friends), audience: oFriends(body.audience),
      ship: oStr(body.ship, 40), note: oStr(body.note, 140), location: oLocation(body.location),
      shard_id: oChoice(body.visibility, ORG_VISIBILITIES, "ORG") === "SERVER" ? oStr(body.shard_id, 80) : "",
      status: "open", created: now, expires: now + ttl, applicants: [], session: null,
    };
    this.beacons[b.id] = b;
    return [200, { ok: true, beacon: this.beaconView(b, me, now) }];
  }
  beaconList(me, now) {
    const rows = Object.values(this.beacons).filter((b) => b.status !== "closed" && this.visible(b, me))
      .map((b) => this.beaconView(b, me, now)).sort((x, y) => y.created - x.created);
    return [200, { ok: true, beacons: rows }];
  }
  beaconApply(me, id, body, now) {
    const b = this.beacons[id];
    if (!b || b.status === "closed") return [404, { ok: false, error: "Beacon not found or expired" }];
    if (!this.visible(b, me)) return [403, { ok: false, error: "Beacon not visible" }];
    if (b.owner_uid === me.uid) return [400, { ok: false, error: "That is your own beacon" }];
    if (b.status !== "open") return [409, { ok: false, error: "Beacon already has a responder" }];
    const rec = { uid: me.uid, callsign: oStr(body.callsign, 40) || me.callsign, ship: oStr(body.ship, 40),
      location: oLocation(body.location), ts: now };
    const a = b.applicants.find((x) => x.uid === me.uid);
    if (a) Object.assign(a, rec); else b.applicants.push(rec);
    return [200, { ok: true, beacon: this.beaconView(b, me, now) }];
  }
  beaconAccept(me, id, body, now) {
    const b = this.beacons[id];
    if (!b) return [404, { ok: false, error: "Beacon not found or expired" }];
    if (b.owner_uid !== me.uid) return [403, { ok: false, error: "Only the pilot who sent the beacon can accept" }];
    if (b.status !== "open") return [409, { ok: false, error: "Beacon already has a responder" }];
    const want = oStr(body.applicant_uid || body.applicant, 64);
    const a = b.applicants.find((x) => x.uid === want || x.callsign.toLowerCase() === want.toLowerCase());
    if (!a) return [404, { ok: false, error: "Applicant not found" }];
    b.status = "active";
    b.expires = now + ORG_SESSION_TTL_S;
    b.session = { responder_uid: a.uid, responder_callsign: a.callsign, started: now, positions: {
      [b.owner_uid]: { location: b.location, ship: b.ship, ts: now },
      [a.uid]: { location: a.location || {}, ship: a.ship || "", ts: now } } };
    return [200, { ok: true, beacon: this.beaconView(b, me, now) }];
  }
  beaconTelemetry(me, id, body, now) {
    const b = this.beacons[id];
    if (!b || !b.session) return [404, { ok: false, error: "No active session" }];
    const s = b.session;
    if (me.uid !== b.owner_uid && me.uid !== s.responder_uid) return [403, { ok: false, error: "Not part of this session" }];
    const pos = s.positions[me.uid] || (s.positions[me.uid] = {});
    const loc = oLocation(body.location);
    if (Object.keys(loc).length) pos.location = loc;
    if (body.ship) pos.ship = oStr(body.ship, 40);
    pos.ts = now;
    return [200, { ok: true, beacon: this.beaconView(b, me, now) }];
  }
  beaconClose(me, id, body) {
    const b = this.beacons[id];
    if (!b) return [404, { ok: false, error: "Beacon not found or expired" }];
    const s = b.session;
    if (me.uid !== b.owner_uid && !(s && me.uid === s.responder_uid)) return [403, { ok: false, error: "Not part of this beacon" }];
    let rated = null;
    let stars = oNum(body.stars);
    if (s && stars !== null) {
      stars = Math.max(1, Math.min(5, Math.round(stars)));
      const other = me.uid === b.owner_uid ? s.responder_uid : b.owner_uid;
      const r = this.ratings[other] || (this.ratings[other] = { sum: 0, count: 0, tags: {} });
      r.sum += stars; r.count += 1;
      const tag = oChoice(body.tag, ORG_RATE_TAGS, "");
      if (tag) r.tags[tag] = (r.tags[tag] || 0) + 1;
      rated = { stars, tag };
    }
    delete this.beacons[id];
    return [200, { ok: true, closed: id, rated }];
  }

  // ---- interdictions
  alertView(a, now) {
    const out = {};
    for (const k of ["id", "from", "to", "threat", "note", "created", "expires", "reports", "by", "live"]) out[k] = a[k];
    if (a.shard_id) out.shard_id = a.shard_id;
    out.age_s = Math.max(0, now - a.created);
    out.expires_in_s = Math.max(0, a.expires - now);
    return out;
  }
  interdictionFlag(me, body, now) {
    const a = oStr(body.from, 60), z = oStr(body.to, 60);
    if (!a || !z) return [400, { ok: false, error: "Enter both QT points (FROM and TO)" }];
    if (a.toLowerCase() === z.toLowerCase()) return [400, { ok: false, error: "FROM and TO must be different" }];
    const ttl = oTtlMin(body.ttl_min ?? 30) * 60;
    const key = oCorridor(a, z);
    const threat = oChoice(body.threat, ORG_THREATS, "MEDIUM");
    const cur = this.interdictions[key];
    if (cur) {
      cur.reports = (cur.reports || 1) + 1;
      cur.created = now; cur.expires = now + ttl;
      if (ORG_THREATS.indexOf(threat) > ORG_THREATS.indexOf(cur.threat || "LOW")) cur.threat = threat;
      if (body.note) cur.note = oStr(body.note, 140);
      cur.reporters = cur.reporters || [];
      if (!cur.reporters.includes(me.uid)) cur.reporters.push(me.uid);
      return [200, { ok: true, alert: this.alertView(cur, now), deduplicated: true }];
    }
    const al = { id: oId(), key, from: a, to: z, threat, note: oStr(body.note, 140), created: now, expires: now + ttl,
      reports: 1, by: oStr(body.callsign, 40) || me.callsign, reporters: [me.uid], live: !!body.live, shard_id: oStr(body.shard_id, 80) };
    this.interdictions[key] = al;
    return [200, { ok: true, alert: this.alertView(al, now), deduplicated: false }];
  }
  interdictionList(now) {
    const rows = Object.values(this.interdictions).map((a) => this.alertView(a, now)).sort((x, y) => y.created - x.created);
    return [200, { ok: true, alerts: rows }];
  }
  interdictionClear(me, id) {
    for (const [k, a] of Object.entries(this.interdictions)) {
      if (a.id === id) {
        if (!(a.reporters || []).includes(me.uid)) return [403, { ok: false, error: "Only a pilot who flagged it can clear it" }];
        delete this.interdictions[k];
        return [200, { ok: true }];
      }
    }
    return [404, { ok: false, error: "Alert not found" }];
  }

  // ---- party fleet health
  partyView(p, me, now) {
    const ms = Object.entries(p.members).map(([uid, m]) => {
      const o = {};
      for (const k of ["callsign", "ship", "shields", "hull", "mode", "location"]) o[k] = m[k] ?? null;
      o.me = uid === me.uid;
      o.age_s = Math.max(0, now - (m.updated || now));
      return o;
    });
    ms.sort((x, y) => (x.me === y.me ? String(x.callsign || "").toLowerCase().localeCompare(String(y.callsign || "").toLowerCase()) : x.me ? -1 : 1));
    return { code: p.code, members: ms };
  }
  partyJoin(me, body, now) {
    const code = oPartyCode(body.code);
    if (!code) return [400, { ok: false, error: "Enter a party code" }];
    const p = this.parties[code] || (this.parties[code] = { code, members: {}, touched: now, owner: me.uid });
    p.touched = now;
    if (!p.members[me.uid]) p.members[me.uid] = { callsign: me.callsign, updated: now };
    return [200, { ok: true, party: this.partyView(p, me, now) }];
  }
  partyCreate(me, body, now) {
    let code = oPartyCode(body.code);
    if (code && this.parties[code]) return this.partyJoin(me, { code }, now);
    for (let i = 0; i < 50 && (!code || this.parties[code]); i++) code = oNewPartyCode();
    this.parties[code] = { code, members: {}, touched: now, owner: me.uid };
    return this.partyJoin(me, { code }, now);
  }
  partyPush(me, body, now) {
    const p = this.parties[oPartyCode(body.code)];
    if (!p) return [404, { ok: false, error: "Party not found" }];
    p.members[me.uid] = { callsign: oStr(body.callsign, 40) || me.callsign, ship: oStr(body.ship, 40),
      shields: oPct(body.shields), hull: oPct(body.hull), mode: oStr(body.mode, 16).toUpperCase(),
      location: oLocation(body.location), updated: now };
    p.touched = now;
    this.prune(now);
    return [200, { ok: true, party: this.partyView(p, me, now) }];
  }
  partyGet(me, code, now) {
    const p = this.parties[oPartyCode(code)];
    if (!p) return [404, { ok: false, error: "Party not found" }];
    return [200, { ok: true, party: this.partyView(p, me, now) }];
  }
  partyLeave(me, body) {
    const p = this.parties[oPartyCode(body.code)];
    if (p) {
      delete p.members[me.uid];
      if (!Object.keys(p.members).length) delete this.parties[p.code];
    }
    return [200, { ok: true }];
  }

  // ---- ops
  opView(o, me) {
    const out = {};
    for (const k of ["id", "title", "time", "rally", "leader", "created"]) out[k] = o[k];
    out.members = o.members.map((m) => { const c = { ...m, me: m.uid === me.uid }; delete c.uid; return c; });
    out.mine = o.leader_uid === me.uid;
    return out;
  }
  opCreate(me, body, now) {
    const title = oStr(body.title, 60);
    if (!title) return [400, { ok: false, error: "Give the op a title" }];
    const o = { id: oId(), title, time: oStr(body.time, 40), rally: oStr(body.rally, 60),
      leader: oStr(body.leader, 40) || me.callsign, leader_uid: me.uid, created: now, expires: now + ORG_OP_TTL_S, members: [] };
    this.ops[o.id] = o;
    const role = oChoice(body.role, ORG_ROLES, "");
    if (role) this.opJoin(me, o.id, { role, ship: body.ship, callsign: body.callsign });
    return [200, { ok: true, op: this.opView(o, me) }];
  }
  opList(me) {
    return [200, { ok: true, ops: Object.values(this.ops).map((o) => this.opView(o, me)).sort((x, y) => y.created - x.created) }];
  }
  opJoin(me, id, body) {
    const o = this.ops[id];
    if (!o) return [404, { ok: false, error: "Op not found" }];
    let m = o.members.find((x) => x.uid === me.uid);
    if (!m) { m = { uid: me.uid, ready: false }; o.members.push(m); }
    m.callsign = oStr(body.callsign, 40) || me.callsign;
    m.role = oChoice(body.role, ORG_ROLES, "PILOT");
    if ("ship" in body) m.ship = oStr(body.ship, 40);
    if (m.ship === undefined) m.ship = "";
    if ("ready" in body) m.ready = !!body.ready;
    return [200, { ok: true, op: this.opView(o, me) }];
  }
  opReady(me, id, body) {
    const o = this.ops[id];
    if (!o) return [404, { ok: false, error: "Op not found" }];
    const m = o.members.find((x) => x.uid === me.uid);
    if (!m) return [400, { ok: false, error: "Join the op first" }];
    m.ready = "ready" in body ? !!body.ready : !m.ready;
    return [200, { ok: true, op: this.opView(o, me) }];
  }
  opLeave(me, id) {
    const o = this.ops[id];
    if (!o) return [404, { ok: false, error: "Op not found" }];
    o.members = o.members.filter((x) => x.uid !== me.uid);
    return [200, { ok: true, op: this.opView(o, me) }];
  }
  opDelete(me, id) {
    const o = this.ops[id];
    if (!o) return [404, { ok: false, error: "Op not found" }];
    if (o.leader_uid !== me.uid) return [403, { ok: false, error: "Only the op leader can remove it" }];
    delete this.ops[id];
    return [200, { ok: true }];
  }

  // ---- router (same paths as org_relay.py OrgStore.handle)
  // -- active org shards (presence heartbeat, TTL ~5 min)
  shardHeartbeat(me, body, now) {
    const sid = oStr(body.shard_id, 80);
    if (!sid || sid.toLowerCase().startsWith("local")) { delete this.shardPresence[me.uid]; return [200, { ok: true, left: true }]; }
    const info = shardShort(sid);
    this.shardPresence[me.uid] = { shard_id: sid, short: oStr(body.short, 24) || info.short, region: oStr(body.region, 12) || info.region,
      ship: oStr(body.ship, 40), location: oLocation(body.location), callsign: oStr(body.callsign, 40) || me.callsign, updated: now };
    return [200, { ok: true, ttl_s: ORG_SHARD_TTL_S }];
  }
  shardList(me, now) {
    const groups = {};
    for (const [uid, m] of Object.entries(this.shardPresence)) {
      const g = groups[m.shard_id] || (groups[m.shard_id] = { shard_id: m.shard_id, short: m.short, region: m.region, members: [] });
      g.members.push({ callsign: m.callsign, ship: m.ship, location: m.location, age_s: Math.max(0, now - m.updated), mine: uid === me.uid });
    }
    const out = Object.values(groups).sort((a, b) => (b.members.length - a.members.length) || a.short.localeCompare(b.short));
    for (const g of out) { g.members.sort((a, b) => a.callsign.toLowerCase().localeCompare(b.callsign.toLowerCase())); g.count = g.members.length; }
    return [200, { ok: true, shards: out, ttl_s: ORG_SHARD_TTL_S }];
  }

  // -- Blue-Force Squadron (wingman telemetry heartbeat, TTL 30 s)
  bfsHeartbeat(me, body, now) {
    if (body.leave) { delete this.bfs[me.uid]; return [200, { ok: true, left: true }]; }
    const num = (v) => { if (v === null || v === undefined || typeof v === "boolean" || v === "") return null; const f = Number(v); return Number.isFinite(f) ? f : null; };
    const pct = (v) => { const f = num(v); return f === null ? null : Math.max(0, Math.min(100, f)); };
    let pos = body.pos;
    if (pos && typeof pos === "object" && !Array.isArray(pos)) pos = [pos.x, pos.y, pos.z];
    if (Array.isArray(pos) && pos.length >= 3) { pos = pos.slice(0, 3).map(num); if (pos.some((c) => c === null)) pos = null; } else pos = null;
    const lat = num(body.lat), lon = num(body.lon), hdg = num(body.hdg);
    this.bfs[me.uid] = {
      callsign: oStr(body.callsign, 40) || me.callsign, ship: oStr(body.ship, 40), pos,
      lat: lat !== null && lat >= -90 && lat <= 90 ? lat : null,
      lon: lon !== null && lon >= -180 && lon <= 180 ? lon : null,
      alt_m: num(body.alt_m), body: oStr(body.body, 60),
      hdg: hdg === null ? null : ((hdg % 360) + 360) % 360,
      shields_pct: pct(body.shields_pct), hull_pct: pct(body.hull_pct),
      mode: oStr(body.mode, 12).toUpperCase().replace("VEHICLE_MASTER_MODE_", ""),
      locked: !!body.locked, downed: !!body.downed, updated: now,
    };
    return [200, { ok: true, ttl_s: ORG_BFS_TTL_S }];
  }
  bfsList(me, now) {
    const out = []; let own = null;
    for (const [uid, m] of Object.entries(this.bfs)) {
      const v = {};
      for (const k of ["callsign", "ship", "pos", "lat", "lon", "alt_m", "body", "hdg", "shields_pct", "hull_pct", "mode", "locked", "downed"]) v[k] = m[k] ?? null;
      v.age_s = Math.round(Math.max(0, now - (m.updated || 0)) * 10) / 10;
      v.mine = uid === me.uid;
      if (v.mine) own = v; else out.push(v);
    }
    out.sort((a, b) => a.callsign.toLowerCase().localeCompare(b.callsign.toLowerCase()));
    return [200, { ok: true, members: out, own, ttl_s: ORG_BFS_TTL_S }];
  }

  handle(me, method, pathname, body, query, now) {
    this.prune(now);
    const M = method.toUpperCase();
    if (M !== "GET" && !this.rateOk(me.uid, now)) return [429, { ok: false, error: "Too many requests - slow down" }];
    const parts = pathname.split("/").filter(Boolean);
    if (parts[0] !== "org") return [404, { ok: false, error: "Not found" }];
    const p = parts.slice(1);
    body = body && typeof body === "object" && !Array.isArray(body) ? body : {};
    if (p.length === 1 && p[0] === "health" && M === "GET") return [200, { ok: true, org_relay: 1 }];
    if (p.length === 2 && p[0] === "shards" && p[1] === "heartbeat" && M === "POST") return this.shardHeartbeat(me, body, now);
    if (p.length === 1 && p[0] === "shards" && M === "GET") return this.shardList(me, now);
    if (p.length === 2 && p[0] === "bfs" && p[1] === "heartbeat" && M === "POST") return this.bfsHeartbeat(me, body, now);
    if (p.length === 1 && p[0] === "bfs" && M === "GET") return this.bfsList(me, now);
    if (p.length === 1 && p[0] === "beacons") {
      if (M === "GET") return this.beaconList(me, now);
      if (M === "POST") return this.beaconCreate(me, body, now);
    }
    if (p.length === 3 && p[0] === "beacons" && M === "POST") {
      if (p[2] === "apply") return this.beaconApply(me, p[1], body, now);
      if (p[2] === "accept") return this.beaconAccept(me, p[1], body, now);
      if (p[2] === "telemetry") return this.beaconTelemetry(me, p[1], body, now);
      if (p[2] === "close") return this.beaconClose(me, p[1], body);
    }
    if (p.length === 1 && p[0] === "interdictions") {
      if (M === "GET") return this.interdictionList(now);
      if (M === "POST") return this.interdictionFlag(me, body, now);
    }
    if (p.length === 3 && p[0] === "interdictions" && p[2] === "clear" && M === "POST") return this.interdictionClear(me, p[1]);
    if (p.length === 2 && p[0] === "party" && M === "POST") {
      if (p[1] === "create") return this.partyCreate(me, body, now);
      if (p[1] === "join") return this.partyJoin(me, body, now);
      if (p[1] === "push") return this.partyPush(me, body, now);
      if (p[1] === "leave") return this.partyLeave(me, body);
    }
    if (p.length === 1 && p[0] === "party" && M === "GET") return this.partyGet(me, query.get("code"), now);
    if (p.length === 1 && p[0] === "ops") {
      if (M === "GET") return this.opList(me);
      if (M === "POST") return this.opCreate(me, body, now);
    }
    if (p.length === 3 && p[0] === "ops" && M === "POST") {
      if (p[2] === "join") return this.opJoin(me, p[1], body);
      if (p[2] === "ready") return this.opReady(me, p[1], body);
      if (p[2] === "leave") return this.opLeave(me, p[1]);
      if (p[2] === "delete") return this.opDelete(me, p[1]);
    }
    return [404, { ok: false, error: "Not found" }];
  }
}

const ORG_CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-methods": "GET, POST, OPTIONS",
  "access-control-allow-headers": "authorization, content-type",
  "access-control-max-age": "86400",
};
function orgJson(obj, status = 200) {
  return new Response(JSON.stringify(obj), { status, headers: { "content-type": "application/json", "cache-control": "no-store", ...ORG_CORS } });
}

async function orgReadBody(req) {
  if (req.method === "GET") return {};
  const txt = await req.text();
  if (txt.length > ORG_MAX_BODY) return null;
  if (!txt) return {};
  try { const b = JSON.parse(txt); return b && typeof b === "object" ? b : {}; } catch { return {}; }
}

// Durable Object holding the shared org state.
export class OrgRelay {
  constructor(ctx, env) {
    this.ctx = ctx;
    this.env = env;
    this.state = null;
  }
  async fetch(req) {
    if (!this.state) this.state = OrgState.from(await this.ctx.storage.get("org"));
    const url = new URL(req.url);
    const purl = new URL(req.url);
    if (purl.pathname === "/pin-store" && req.method === "POST") {
      // NB-77 pin links (internal calls from this Worker only; the DO is not publicly reachable)
      const op = req.headers.get("x-pin-op") || "";
      const d = await req.json().catch(() => ({}));
      const store = { alerts: (await this.ctx.storage.get("pinAlerts")) || {}, queue: (await this.ctx.storage.get("pinQueue")) || {},
                      seen: (await this.ctx.storage.get("pinSeen")) || {} };
      const out = pinMemHandle(store, op, d || {}, Date.now() / 1000);
      if (op !== "get") {
        await this.ctx.storage.put("pinAlerts", store.alerts);
        await this.ctx.storage.put("pinQueue", store.queue);
        await this.ctx.storage.put("pinSeen", store.seen);
      }
      return orgJson(out);
    }
    const me = { uid: req.headers.get("x-org-uid") || "", callsign: req.headers.get("x-org-user") || "Pilot" };
    if (!me.uid) return orgJson({ ok: false, error: "Not signed in" }, 401);
    const body = await orgReadBody(req);
    if (body === null) return orgJson({ ok: false, error: "Request too large" }, 413);
    const now = Date.now() / 1000;
    const [status, out] = this.state.handle(me, req.method, url.pathname, body, url.searchParams, now);
    if (req.method !== "GET") await this.ctx.storage.put("org", {
      beacons: this.state.beacons, interdictions: this.state.interdictions, parties: this.state.parties,
      ops: this.state.ops, ratings: this.state.ratings,
      shardPresence: this.state.shardPresence, bfs: this.state.bfs });
    return orgJson(out, status);
  }
}

const orgMemory = new OrgState();          // fallback when no Durable Object binding is configured
const orgMemberCache = new Map();          // uid -> last successful membership check (seconds)

async function orgMemberOk(env, uid) {
  const now = Date.now() / 1000;
  const last = orgMemberCache.get(uid) || 0;
  if (now - last < ORG_MEMBER_RECHECK_S) return true;
  const ok = await isActiveMember(env, uid);
  if (ok) orgMemberCache.set(uid, now); else orgMemberCache.delete(uid);
  return ok;
}

async function orgRoute(req, env, url) {
  if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: ORG_CORS });
  if (req.method !== "GET" && req.method !== "POST") return orgJson({ ok: false, error: "Method not allowed" }, 405);
  const auth = req.headers.get("authorization") || "";
  const tok = await verify(auth.startsWith("Bearer ") ? auth.slice(7).trim() : "", env.TOKEN_SECRET);
  if (!tok || !tok.uid) return orgJson({ ok: false, error: "Not signed in - tap CONNECT DISCORD in CONFIG > ADD-ONS" }, 401);
  if (!(await orgMemberOk(env, tok.uid))) return orgJson({ ok: false, error: "Not an active org member", revoked: true }, 403);
  const me = { uid: String(tok.uid), callsign: oStr(tok.user || tok.uid, 40) };
  if (req.method === "GET" && url.pathname === "/org/pin-inbox") {
    const out = await pinStore(env, "inbox", { uid: me.uid });
    return orgJson({ ok: true, pins: out.pins || [] });
  }
  await pinStore(env, "seen", { uid: me.uid });   // NB-77: any Dash relay poll counts as "Dash connected"
  if (env.ORG_RELAY) {
    const stub = env.ORG_RELAY.get(env.ORG_RELAY.idFromName("apex-org"));
    const h = new Headers(req.headers);
    h.set("x-org-uid", me.uid);
    h.set("x-org-user", me.callsign);
    return stub.fetch(new Request(req.url, { method: req.method, headers: h, body: req.method === "GET" ? undefined : await req.text() }));
  }
  const body = await orgReadBody(req);
  if (body === null) return orgJson({ ok: false, error: "Request too large" }, 413);
  const [status, out] = orgMemory.handle(me, req.method, url.pathname, body, url.searchParams, Date.now() / 1000);
  return orgJson(out, status);
}


// ============================================================================================
// NB-77 - QRF pin links: https://<relay>/pin/<alertId>
// Opening the link signs the clicker in with Discord (same OAuth app + /callback redirect URI as
// CONNECT DISCORD, web-session variant), checks org membership, and queues the alert position for
// that Discord user. Their Dash collects queued pins with GET /org/pin-inbox (Bearer token).
// Stored in the ORG_RELAY Durable Object (or per-isolate memory without the binding), kept 2 h.
// ============================================================================================
const PIN_ID_RE = /^[A-Za-z0-9_-]{8,40}$/;
const PIN_TTL_S = 2 * 3600;
const PIN_SESSION_S = 15 * 60;
const PIN_QUEUE_TTL_S = 30 * 60;
const PIN_DASH_SEEN_S = 10 * 60;
const pinMemory = { alerts: {}, queue: {}, seen: {} };

function pinNum(v, lo, hi) {
  if (v === null || v === undefined || v === "") return null;
  const f = Number(v);
  return Number.isFinite(f) && f >= lo && f <= hi ? f : NaN;
}
function pinTxt(v, n) {
  return String(v ?? "").slice(0, 200).replace(/[^\p{L}\p{N} \-'.,:/()#+&]/gu, "").trim().slice(0, n);
}
function cleanPin(p) {
  if (!p || typeof p !== "object" || Array.isArray(p)) return null;
  const lat = pinNum(p.lat, -90, 90), lon = pinNum(p.lon, -180, 180);
  if (lat === null || lon === null || Number.isNaN(lat) || Number.isNaN(lon)) return null;
  const out = { lat, lon, body: pinTxt(p.body, 60), poi: pinTxt(p.poi, 60), cs: pinTxt(p.cs, 40) || "Pilot",
                ship: pinTxt(p.ship, 40), ts: Math.floor(pinNum(p.ts, 0, 4102444800) || Date.now() / 1000) };
  for (const k of ["x", "y", "z"]) { const v = pinNum(p[k], -1e12, 1e12); if (v !== null && !Number.isNaN(v)) out[k] = v; }
  return out;
}

function pinMemHandle(st, op, d, now) {
  for (const [k, a] of Object.entries(st.alerts)) if (now - a.at > PIN_TTL_S) delete st.alerts[k];
  for (const uid of Object.keys(st.queue)) {
    st.queue[uid] = st.queue[uid].filter((q) => now - q.at <= PIN_QUEUE_TTL_S);
    if (!st.queue[uid].length) delete st.queue[uid];
  }
  if (op === "put") { st.alerts[d.id] = { pin: d.pin, at: now }; return { ok: true }; }
  if (op === "get") { const a = st.alerts[d.id]; return { ok: !!a, pin: a ? a.pin : null }; }
  if (op === "queue") {
    const a = st.alerts[d.id];
    if (!a) return { ok: false, missing: true };
    const list = st.queue[d.uid] || (st.queue[d.uid] = []);
    const qid = d.id + "-" + Math.floor(now);
    if (!list.some((q) => q.alert === d.id)) list.push({ ...a.pin, id: qid, alert: d.id, at: now });
    const seen = st.seen[d.uid] || 0;
    return { ok: true, pin: a.pin, dash_connected: now - seen <= PIN_DASH_SEEN_S };
  }
  if (op === "inbox") {
    st.seen[d.uid] = now;
    const list = st.queue[d.uid] || [];
    delete st.queue[d.uid];
    return { ok: true, pins: list };
  }
  if (op === "seen") { st.seen[d.uid] = now; return { ok: true }; }
  return { ok: false };
}

async function pinStore(env, op, d) {
  if (env.ORG_RELAY) {
    const stub = env.ORG_RELAY.get(env.ORG_RELAY.idFromName("apex-org"));
    const r = await stub.fetch(new Request("https://org.internal/pin-store", { method: "POST",
      headers: { "content-type": "application/json", "x-pin-op": op }, body: JSON.stringify(d || {}) }));
    return await r.json().catch(() => ({ ok: false }));
  }
  return pinMemHandle(pinMemory, op, d || {}, Date.now() / 1000);
}

function cookieVal(req, name) {
  const c = req.headers.get("cookie") || "";
  for (const part of c.split(";")) {
    const i = part.indexOf("=");
    if (i > 0 && part.slice(0, i).trim() === name) return part.slice(i + 1).trim();
  }
  return "";
}

function pinResultPage(res) {
  const p = res.pin || {};
  const who = esc(p.cs || "Pilot");
  const where = esc(p.poi || p.body || (Number(p.lat).toFixed(4) + ", " + Number(p.lon).toFixed(4)));
  if (res.dash_connected)
    return page("Pin sent to your Dash", "QRF pin for <b>" + who + "</b> at <b>" + where + "</b> is on its way to your Dash NAV (within a few seconds). You can close this tab.");
  return page("No Dash connected", "No Dash is connected for your Discord account right now. The pin is saved for 30 minutes: start Apex Dash and make sure it is signed in with Connect Discord.", 200);
}

async function pinLink(req, env, url) {
  const id = decodeURIComponent(url.pathname.slice("/pin/".length));
  if (!PIN_ID_RE.test(id)) return page("Bad pin link", "This pin link is not valid.", 400);
  const sess = await verify(cookieVal(req, "apex_pin"), env.TOKEN_SECRET);
  const now = Math.floor(Date.now() / 1000);
  if (sess && sess.pin === 1 && sess.uid && typeof sess.iat === "number" && now - sess.iat <= PIN_SESSION_S) {
    if (!(await isActiveMember(env, sess.uid)))
      return page("Not an org member", "You must be an active member of " + esc(org(env)) + " on Discord to use QRF pin links.", 403);
    const res = await pinStore(env, "queue", { id, uid: String(sess.uid) });
    if (!res.ok) return page("Pin link expired", "This MAYDAY pin is no longer available (links last 2 hours).", 404);
    return pinResultPage(res);
  }
  const state = await sign({ pin: id, web: 1, iat: now }, env.TOKEN_SECRET);
  const q = new URLSearchParams({ client_id: env.DISCORD_CLIENT_ID, response_type: "code", scope: "identify",
    redirect_uri: url.origin + "/callback", state });
  return Response.redirect("https://discord.com/oauth2/authorize?" + q, 302);
}

async function pinCallback(url, env, st) {
  const now = Math.floor(Date.now() / 1000);
  if (typeof st.iat !== "number" || now - st.iat > STATE_TTL_S || st.iat - now > 60)
    return page("Login expired", "This Discord login took too long. Open the pin link again.", 400);
  const id = String(st.pin || "");
  if (!PIN_ID_RE.test(id)) return page("Bad pin link", "This pin link is not valid.", 400);
  const code = url.searchParams.get("code");
  if (!code) return page("Login cancelled", "Discord did not return a login code. You can close this tab.", 400);
  const tr = await fetch(DISCORD_API + "/oauth2/token", { method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ client_id: env.DISCORD_CLIENT_ID, client_secret: env.DISCORD_CLIENT_SECRET,
      grant_type: "authorization_code", code, redirect_uri: url.origin + "/callback" }) });
  const tok = tr.ok ? await tr.json().catch(() => null) : null;
  if (!tok || !tok.access_token) return page("Discord login failed", "Could not finish the Discord login.", 502);
  const ur = await fetch(DISCORD_API + "/users/@me", { headers: { Authorization: "Bearer " + tok.access_token } });
  const me = ur.ok ? await ur.json().catch(() => null) : null;
  if (!me || !me.id) return page("Discord login failed", "Could not read your Discord profile.", 502);
  if (!(await isActiveMember(env, me.id)))
    return page("Not an org member", "You must be an active member of " + esc(org(env)) + " on Discord to use QRF pin links.", 403);
  const cookie = await sign({ pin: 1, uid: String(me.id), iat: now }, env.TOKEN_SECRET);
  return new Response(null, { status: 302, headers: { location: "/pin/" + id,
    "set-cookie": "apex_pin=" + cookie + "; Max-Age=" + PIN_SESSION_S + "; Path=/; HttpOnly; Secure; SameSite=Lax",
    "cache-control": "no-store" } });
}
