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
  for (const k of ["title", "description", "url", "color", "timestamp", "fields"]) if (e[k] !== undefined) out[k] = e[k];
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
  const embed = cleanEmbed(body && (body.embed || (Array.isArray(body.embeds) ? body.embeds[0] : null)));
  if (!embed) return json({ ok: false, error: "Bad alert body (embed required)" }, 400);

  const who = String(tok.user || tok.uid).slice(0, 64);
  embed.author = { name: ("Sent by " + who + " (verified Discord)").slice(0, 256) };
  embed.footer = { text: org(env) + " Flight Dash" };
  const role = String(env.QRF_ROLE_ID || "").trim();
  const ping = !test && /^\d{5,25}$/.test(role);
  const payload = {
    content: (ping ? `<@&${role}> ` : "") + (test ? "\u2705 **APEX DASH QRF TEST**" : "\ud83d\udea8 **QRF / MAYDAY ALERT**"),
    embeds: [embed],
    allowed_mentions: { parse: [], roles: ping ? [role] : [] },
  };
  const r = await fetch(env.DISCORD_WEBHOOK_URL, { method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify(payload) });
  if (!r.ok) return json({ ok: false, error: "Discord did not accept the alert (HTTP " + r.status + ")" }, 502);
  return json({ ok: true, test });
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    try {
      if (req.method === "GET" && url.pathname === "/health") return json({ ok: true, org: org(env) });
      if (req.method === "GET" && url.pathname === "/login") return await login(url, env);
      if (req.method === "GET" && url.pathname === "/callback") return await callback(url, env);
      if (req.method === "POST" && url.pathname === "/alert") return await alert(req, env);
      return json({ ok: false, error: "Not found" }, 404);
    } catch (e) {
      return json({ ok: false, error: "Relay error" }, 500);   // never echo secrets
    }
  },
};
