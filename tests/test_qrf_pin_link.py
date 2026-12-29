"""NB-77: MAYDAY embed pin link -> flashing QRF pin on the clicker's NAV.

All Discord / relay traffic is faked; nothing is posted anywhere.
"""
import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import qrf  # noqa: E402

ROLE = "123456789012345678"
SHIP = {"actor.state.player_name": "Ace", "actor.state.locomotion": "SEATED",
        "vehicle.state.name": "MISC_Prospector_123456789", "vehicle.state.shields.level": 0.5}
VG = {"nearby": [{"name": "Shubin SM0-22", "dist_m": 1200.0}],
      "spot": {"body_name": "Lyria", "lat_deg": -12.3456, "lon_deg": 45.6789}}


def _mgr(tmp_path, mode="webhook"):
    cfg = {"role_id": ROLE, "callsign": "Ace"}
    if mode == "webhook":
        cfg["webhook_url"] = "https://discord.com/api/webhooks/1234567890/" + "x" * 30
    else:
        cfg.update(relay_url="https://relay.example.invalid", relay_token="tok")
    path = tmp_path / "qrf.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    return qrf.QrfManager(path)


def _pin_field(payload):
    for f in payload["embeds"][0]["fields"]:
        if "PIN ON MY DASH" in f["name"]:
            return f
    return None


def test_embed_local_link_when_no_relay(tmp_path):
    m = _mgr(tmp_path)
    posts = []
    m.poster = lambda url, payload: (posts.append(payload), (200, json.dumps({"id": "998877665544332211"})))[1]
    assert asyncio.run(m.send_alert(SHIP, VG))["ok"]
    p = posts[0]
    assert "pin" not in p                                   # never sent to Discord
    f = _pin_field(p)
    assert f is not None
    assert "](http://127.0.0.1:8765/pin?" in f["value"]
    q = parse_qs(urlparse(f["value"].split("](", 1)[1].split(")", 1)[0]).query)
    assert q["body"] == ["Lyria"] and q["poi"] == ["Shubin SM0-22"] and q["cs"] == ["Ace"]
    assert float(q["lat"][0]) == pytest.approx(-12.3456) and float(q["lon"][0]) == pytest.approx(45.6789)
    assert "Prospector" in q["ship"][0] and q["ts"]
    assert "127.0.0.1" not in p["content"] and "/pin" not in p["content"]
    assert p["content"].startswith(f"<@&{ROLE}> — Under fire at Shubin SM0-22.")
    assert p["allowed_mentions"]["roles"] == [ROLE]


def test_embed_relay_link_when_relay_configured(tmp_path):
    m = _mgr(tmp_path, "relay")
    sent = []

    def relay_poster(url, body, token):
        sent.append(body)
        return 200, json.dumps({"ok": True, "message_id": "112233445566778899"})
    m.relay_poster = relay_poster
    m.sender = lambda url, body, method="POST", token="": (sent.append(body), (200, "{}"))[1]
    assert asyncio.run(m.send_alert(SHIP, VG))["ok"]
    body = sent[-1]
    aid = body["alert_id"]
    assert qrf.re.fullmatch(r"[A-Za-z0-9_-]{8,40}", aid) or __import__("re").fullmatch(r"[A-Za-z0-9_-]{8,40}", aid)
    assert body["pin"]["lat"] == pytest.approx(-12.3456) and body["pin"]["cs"] == "Ace"
    f = _pin_field({"embeds": [body["embed"]]})
    assert f is not None and f"](https://relay.example.invalid/pin/{aid})" in f["value"]
    assert "127.0.0.1" not in f["value"]
    assert "/pin" not in body["content"]
    assert asyncio.run(m.update_threat("ships"))["ok"]
    f2 = _pin_field({"embeds": [sent[-1]["embed"]]})
    assert f"](https://relay.example.invalid/pin/{aid})" in f2["value"]      # same link after a threat edit
    assert sent[-1]["alert_id"] == aid


def test_no_position_means_no_link(tmp_path):
    m = _mgr(tmp_path)
    p = m.build_embed(SHIP, {"spot": {"body_name": "Lyria"}})
    assert _pin_field(p) is None


@pytest.mark.parametrize("q", [
    {"lat": "91", "lon": "0"}, {"lat": "0", "lon": "181"}, {"lat": "nan", "lon": "0"},
    {"lat": "inf", "lon": "0"}, {"lat": "abc", "lon": "0"}, {"lon": "5"},
    {"lat": "1e999", "lon": "0"},
])
def test_clean_pin_params_rejects_bad_numbers(q):
    pin, err = qrf.clean_pin_params(q)
    assert pin is None and err


def test_clean_pin_params_sanitizes_text_and_ignores_unknown():
    pin, err = qrf.clean_pin_params({"lat": "1.5", "lon": "-2.5", "cs": "<script>alert(1)</script>",
                                     "poi": "Port \"><img src=x onerror=alert(1)>", "body": "Lyria",
                                     "evil": "<script>", "ship": "A" * 300})
    assert err == "" and pin["lat"] == 1.5 and pin["lon"] == -2.5
    for k in ("cs", "poi", "body", "ship"):
        assert "<" not in pin[k] and ">" not in pin[k] and '"' not in pin[k]
    assert "evil" not in pin and len(pin["ship"]) <= 40
    assert "script" in pin["cs"]          # letters kept, markup stripped


def _client_run(tmp_path, fn):
    import bridge
    from aiohttp.test_utils import TestClient, TestServer

    async def run():
        hub = bridge.Hub()
        hub.qrf = qrf.QrfManager(tmp_path / "qrf.json")
        async with TestClient(TestServer(bridge.make_app(hub))) as c:
            await fn(c, hub)
    asyncio.run(run())


def test_pin_route_drops_pin_into_nav_store(tmp_path):
    async def fn(c, hub):
        r = await c.get("/pin?lat=-12.3456&lon=45.6789&body=Lyria&poi=Shubin%20SM0-22&cs=Ace&ship=Prospector&ts=1800000000")
        assert r.status == 200
        html = await r.text()
        assert "QRF pin dropped on your NAV: Ace at Shubin SM0-22" in html
        assert "window.close()" in html and "You can close this tab." in html
        pins = hub.qrf.active_local_pins()
        assert len(pins) == 1
        p = pins[0]
        assert p["lat"] == pytest.approx(-12.3456) and p["lon"] == pytest.approx(45.6789)
        assert p["callsign"] == "Ace" and p["label"] == "QRF: Ace" and p["body"] == "Lyria"
        assert 29 * 60 < p["expires"] - p["created"] <= 30 * 60 + 1
        snap = hub.qrf_pins
        assert snap and any(q["id"] == p["id"] for q in snap["pins"])
        # injection is stripped before it reaches the page or the store
        r = await c.get("/pin?lat=1&lon=2&cs=%3Cscript%3Ealert(1)%3C%2Fscript%3E")
        html = await r.text()
        assert r.status == 200 and "<script>alert" not in html and "&lt;script" not in html
        assert all("<" not in q["callsign"] for q in hub.qrf.active_local_pins())
    _client_run(tmp_path, fn)


def test_pin_route_rejects_bad_input(tmp_path):
    async def fn(c, hub):
        for qs in ("lat=91&lon=0", "lat=0&lon=200", "lat=abc&lon=1", "lon=1", "lat=nan&lon=1"):
            r = await c.get("/pin?" + qs)
            assert r.status == 400, qs
            assert "QRF pin not dropped" in await r.text()
        assert hub.qrf.active_local_pins() == []
        r = await c.post("/pin?lat=1&lon=1")
        assert r.status in (404, 405)
    _client_run(tmp_path, fn)


def test_pin_route_rate_limit(tmp_path):
    async def fn(c, hub):
        codes = []
        for i in range(12):
            r = await c.get(f"/pin?lat=1&lon={i}")
            codes.append(r.status)
        assert codes[:10] == [200] * 10 and codes[10:] == [429, 429]
        assert len(hub.qrf.active_local_pins()) == 10
    _client_run(tmp_path, fn)


WORKER_HARNESS = r"""
import worker from "./worker.js";
const members = new Set(["42", "77"]);
const discord = [];
globalThis.fetch = async (url, opt = {}) => {
  const u = String(url);
  discord.push(u);
  if (u.includes("/members/")) { const uid = u.split("/members/")[1]; return new Response(JSON.stringify({ roles: [] }), { status: members.has(uid) ? 200 : 404 }); }
  if (u.includes("/oauth2/token")) return new Response(JSON.stringify({ access_token: "fake-access" }), { status: 200 });
  if (u.includes("/users/@me")) { const uid = globalThis.__who || "77"; return new Response(JSON.stringify({ id: uid, username: "Resp" + uid }), { status: 200 }); }
  if (u.includes("example.invalid/hook")) return new Response(JSON.stringify({ id: "555666777888999000" }), { status: 200 });
  return new Response("{}", { status: 404 });
};
// fake Durable Object
const kv = new Map();
const doObj = { storage: { get: async (k) => kv.get(k), put: async (k, v) => { kv.set(k, JSON.parse(JSON.stringify(v))); } } };
const { OrgRelay } = await import("./worker.js");
const inst = new OrgRelay({ storage: doObj.storage }, {});
const env = { TOKEN_SECRET: "s3cret", DISCORD_GUILD_ID: "1", DISCORD_WEBHOOK_URL: "https://example.invalid/hook",
  DISCORD_CLIENT_ID: "cid", DISCORD_CLIENT_SECRET: "cs", DISCORD_BOT_TOKEN: "bot",
  ORG_RELAY: { idFromName: (n) => n, get: () => ({ fetch: (r) => inst.fetch(r) }) } };
const enc = (o) => Buffer.from(JSON.stringify(o)).toString("base64url");
async function sign(p) {
  const k = await crypto.subtle.importKey("raw", new TextEncoder().encode(env.TOKEN_SECRET), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const b = enc(p);
  const s = await crypto.subtle.sign("HMAC", k, new TextEncoder().encode(b));
  return b + "." + Buffer.from(s).toString("base64url");
}
const caller = await sign({ uid: "42", user: "Ace", iat: Math.floor(Date.now() / 1000) });
const resp = await sign({ uid: "77", user: "Resp", iat: Math.floor(Date.now() / 1000) });
const out = {};
const embed = { title: "t", fields: [{ name: "LOCATION", value: "Grim Hex" }] };
let r = await worker.fetch(new Request("https://relay.invalid/alert", { method: "POST",
  headers: { authorization: "Bearer " + caller, "content-type": "application/json" },
  body: JSON.stringify({ kind: "mayday", embed, content: "Under fire at Grim Hex.", alert_id: "Alert_abc123",
    pin: { lat: -12.3, lon: 45.6, body: "Lyria", poi: "Shubin <b>SM0</b>", cs: "Ace", ship: "Prospector", ts: 1800000000 } }) }), env);
out.alert = r.status;
r = await worker.fetch(new Request("https://relay.invalid/pin/Alert_abc123"), env);
out.first = { status: r.status, loc: r.headers.get("location") };
const st = new URL(out.first.loc).searchParams.get("state");
r = await worker.fetch(new Request("https://relay.invalid/callback?code=abc&state=" + encodeURIComponent(st)), env);
out.cb = { status: r.status, loc: r.headers.get("location"), cookie: r.headers.get("set-cookie") };
const cookie = (out.cb.cookie || "").split(";")[0];
r = await worker.fetch(new Request("https://relay.invalid/pin/Alert_abc123", { headers: { cookie } }), env);
out.nodash = { status: r.status, html: await r.text() };
r = await worker.fetch(new Request("https://relay.invalid/org/pin-inbox", { headers: { authorization: "Bearer " + resp } }), env);
out.inbox1 = await r.json();
r = await worker.fetch(new Request("https://relay.invalid/org/pin-inbox", { headers: { authorization: "Bearer " + resp } }), env);
out.inbox2 = await r.json();
// dash connected now (it just polled) -> click again
r = await worker.fetch(new Request("https://relay.invalid/pin/Alert_abc123", { headers: { cookie } }), env);
out.dash = { status: r.status, html: await r.text() };
r = await worker.fetch(new Request("https://relay.invalid/org/pin-inbox", { headers: { authorization: "Bearer " + resp } }), env);
out.inbox3 = await r.json();
r = await worker.fetch(new Request("https://relay.invalid/pin/nope!"), env);
out.bad = r.status;
r = await worker.fetch(new Request("https://relay.invalid/pin/Unknown_12345", { headers: { cookie } }), env);
out.missing = r.status;
// non-member
globalThis.__who = "99";
r = await worker.fetch(new Request("https://relay.invalid/pin/Alert_abc123"), env);
const st2 = new URL(r.headers.get("location")).searchParams.get("state");
r = await worker.fetch(new Request("https://relay.invalid/callback?code=abc&state=" + encodeURIComponent(st2)), env);
out.nonmember = r.status;
// tampered cookie falls back to OAuth
r = await worker.fetch(new Request("https://relay.invalid/pin/Alert_abc123", { headers: { cookie: cookie.slice(0, -2) + "xx" } }), env);
out.tampered = r.status;
// legacy dash login callback still redirects to the local dash
globalThis.__who = "42";
const lst = await sign({ port: 8765, nonce: "abcdefgh1234", iat: Math.floor(Date.now() / 1000) });
r = await worker.fetch(new Request("https://relay.invalid/callback?code=abc&state=" + encodeURIComponent(lst)), env);
out.legacy = { status: r.status, loc: r.headers.get("location") };
// unauthenticated inbox
r = await worker.fetch(new Request("https://relay.invalid/org/pin-inbox"), env);
out.noauth = r.status;
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_worker_pin_flow(tmp_path):
    shutil.copy(ROOT / "qrf-worker" / "worker.js", tmp_path / "worker.js")
    (tmp_path / "package.json").write_text('{"type":"module"}')
    (tmp_path / "h.mjs").write_text(WORKER_HARNESS, encoding="utf-8")
    res = subprocess.run(["node", "h.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    o = json.loads(res.stdout)
    assert o["alert"] == 200
    assert o["first"]["status"] == 302 and o["first"]["loc"].startswith("https://discord.com/oauth2/authorize?")
    assert o["cb"]["status"] == 302 and o["cb"]["loc"] == "/pin/Alert_abc123"
    assert "apex_pin=" in o["cb"]["cookie"] and "HttpOnly" in o["cb"]["cookie"] and "Secure" in o["cb"]["cookie"]
    assert o["nodash"]["status"] == 200 and "No Dash connected" in o["nodash"]["html"]
    pins = o["inbox1"]["pins"]
    assert len(pins) == 1 and pins[0]["cs"] == "Ace" and pins[0]["lat"] == pytest.approx(-12.3)
    assert "<" not in pins[0]["poi"] and ">" not in pins[0]["poi"]
    assert o["inbox2"]["pins"] == []                      # delivered once
    assert "Pin sent to your Dash" in o["dash"]["html"]
    assert len(o["inbox3"]["pins"]) == 1
    assert o["bad"] == 400 and o["missing"] == 404
    assert o["nonmember"] == 403
    assert o["tampered"] == 302
    assert o["legacy"]["status"] == 302 and o["legacy"]["loc"].startswith("http://127.0.0.1:8765/api/qrf/callback?")
    assert o["noauth"] == 401


def test_locales_have_pin_strings():
    keys = ["qrf.pin_label", "qrf.pin_local_note", "qrf.pin_dropped_title", "qrf.pin_dropped", "qrf.pin_not_dropped",
            "qrf.pin_pc_only", "qrf.pin_rate", "qrf.pin_bad", "qrf.pin_bad_coords", "qrf.pin_no_pos", "qrf.pin_close"]
    for lang in ("en", "de", "es", "fr", "el"):
        d = json.loads((ROOT / "locales" / f"{lang}.json").read_text(encoding="utf-8"))
        for k in keys:
            assert d.get(k), (lang, k)
        assert "{cs}" in d["qrf.pin_dropped"] and "{where}" in d["qrf.pin_dropped"]
