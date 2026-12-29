"""NB-76: MAYDAY follows the org QRF protocol (LOCATION / THREAT / STATUS) + ALL CLEAR follow-up.

All Discord / relay traffic is faked; nothing is posted anywhere.
"""
import asyncio
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import qrf  # noqa: E402

ROLE = "123456789012345678"
NOW = 1_800_000_000.0
SHIP = {"actor.state.player_name": "Ace", "actor.state.locomotion": "SEATED",
        "vehicle.state.name": "MISC_Prospector_123456789", "vehicle.state.shields.level": 0.5}
FOOT = {"actor.state.player_name": "Ace", "actor.state.locomotion": "ON_FOOT", "actor.vitals.health": 80}
VG = {"nearby": [{"name": "Shubin SM0-22", "dist_m": 1200.0}], "spot": {"body_name": "Lyria"}}


def ev(kind, ago=30, **kw):
    return {"kind": kind, "ts_unix": NOW - ago, **kw}


def build(model, vg=VG, combat=None, **kw):
    return qrf.build_embed(model, vg, role_id=ROLE, combat=combat, now=NOW, **kw)


def fields(p):
    return {f["name"]: f["value"] for f in p["embeds"][0]["fields"]}


def test_ship_under_fire_matches_protocol_example():
    p = build(SHIP, combat={"events": [ev("ship_kill", vehicle="Drake_Cutlass_Black_4471203985")]},
              shard={"current": {"friendly_name": "Stanton A", "shard_id": "pub_us_1"}})
    assert p["content"] == (f"<@&{ROLE}> — Under fire at Shubin SM0-22. 1 Cutlass Black. "
                            "I'm in a Prospector, shields at 50%!")
    assert p["allowed_mentions"] == {"parse": [], "roles": [ROLE]}
    f = fields(p)
    assert f["📍 LOCATION"] == "Shubin SM0-22"
    assert f["⚔️ THREAT"] == "1 Cutlass Black"
    assert f["🧍 STATUS"].startswith("In ship: Prospector · Shields 50%")
    assert f["Callsign"] == "Ace" and f["Shard"] == "Stanton A (pub_us_1)"
    assert p["embeds"][0]["footer"]["text"].startswith("Responders: join Scramble/QRF voice")
    assert "_protocol" not in json.dumps({k: v for k, v in p.items() if k != "_protocol"})


def test_on_foot_and_downed():
    p = build(FOOT, {"body": "microTech"}, combat={"events": [ev("shield_hit", ago=10)]})
    assert p["content"] == f"<@&{ROLE}> — Under fire at microTech. Under fire from unknown hostiles. I'm on foot!"
    assert fields(p)["🧍 STATUS"].startswith("On foot")
    p = build(FOOT, combat={"events": [ev("death", ago=20, killer="Griefer", damage_type="incapacitated")]})
    assert p["content"] == f"<@&{ROLE}> — Downed at Shubin SM0-22. Attacked by Griefer. I'm downed!"
    assert fields(p)["🧍 STATUS"] == "Downed"


def test_fallbacks_never_blank_or_none():
    p = qrf.build_embed({}, None, role_id="", combat=None, now=NOW)
    c = p["content"]
    assert c == "Under fire at Unknown location. Unknown hostiles. I'm on foot!"
    assert "None" not in c and "None" not in json.dumps(p["embeds"], ensure_ascii=False)
    for f in p["embeds"][0]["fields"]:
        assert f["value"].strip()
    assert fields(p)["Callsign"] == "Unknown Pilot"
    # far-away nearest POI falls back to the body
    assert qrf.protocol_location({}, {"nearby": [{"name": "Far Port", "dist_m": 90000}], "body": "Hurston"}) == "Hurston"


def test_threat_summary_counts_and_windows():
    c = {"events": [ev("ship_kill", vehicle="Anvil Arrow"), ev("ship_kill", ago=60, vehicle="Anvil_Arrow_9912345"),
                    ev("ship_kill", ago=50, vehicle="Drake Cutlass Black"),
                    ev("ship_kill", ago=400, vehicle="Aegis Gladius"),          # too old
                    ev("nearby", vehicle="Drake Cutlass Red")]}                  # not ours
    assert qrf.summarize_threat(c, NOW) == "2 Arrows, 1 Cutlass Black"
    assert qrf.summarize_threat({"interdicted": {"ts_unix": NOW - 60, "text": "Quantum dampening"}}, NOW) \
        == "Mantis snare (quantum interdiction)"
    assert qrf.summarize_threat({"events": [ev("ship_loss", killer="Pirate")]}, NOW) == "Attacked by Pirate"
    assert qrf.summarize_threat({"events": []}, NOW) == "Unknown hostiles"
    assert qrf.summarize_threat(None, NOW, override="bunker") == "Red bunker"


def test_recovery_lead_after_ship_loss_on_foot():
    p = build(FOOT, combat={"events": [ev("ship_loss", ago=40, killer="Pirate", vehicle="Prospector")]})
    assert p["content"].startswith(f"<@&{ROLE}> — Need recovery at ")


def test_test_alert_never_pings_and_is_labelled():
    p = build(SHIP, test=True)
    assert p["content"].startswith("✅ **APEX DASH QRF TEST**")
    assert "<@&" not in p["content"]
    assert p["allowed_mentions"]["roles"] == []


def test_all_clear_text_has_no_mention():
    p = qrf.build_all_clear("Ace", "Shubin SM0-22")
    assert p["content"] == "✅ All clear — Ace at Shubin SM0-22. Stand down."
    assert "<@" not in p["content"]
    assert p["allowed_mentions"] == {"parse": [], "roles": [], "users": []}


def _mgr(tmp_path, mode="webhook"):
    cfg = {"role_id": ROLE, "callsign": "Ace"}
    if mode == "webhook":
        cfg["webhook_url"] = "https://discord.com/api/webhooks/1234567890/" + "x" * 30
    else:
        cfg.update(relay_url="http://127.0.0.1:9", relay_token="tok")
    path = tmp_path / "qrf.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    return qrf.QrfManager(path)


def test_webhook_flow_mayday_threat_edit_all_clear(tmp_path):
    m = _mgr(tmp_path)
    posts, sends = [], []

    def poster(url, payload):
        posts.append((url, payload))
        return 200, json.dumps({"id": "998877665544332211"})

    def sender(url, payload, method="POST", token=""):
        sends.append((url, payload, method))
        return 200, "{}"
    m.poster, m.sender = poster, sender
    combat = {"events": [{"kind": "missile_lock", "ts_unix": time.time() - 5}]}
    r = asyncio.run(m.send_alert(SHIP, VG, combat=combat))
    assert r["ok"] and r["qrf"]["alert"] == {"open": True, "minimized": False, "can_edit": True, "threat": "",
                                             "chips": list(qrf.THREAT_CHIPS)}
    assert posts[0][1]["content"].startswith(f"<@&{ROLE}> — Under fire at Shubin SM0-22.")
    assert "_protocol" not in posts[0][1]
    r = asyncio.run(m.update_threat("mantis"))
    assert r["ok"]
    url, payload, method = sends[-1]
    assert method == "PATCH" and url.endswith("/messages/998877665544332211")
    assert "Mantis snare" in payload["content"] and payload["allowed_mentions"]["roles"] == []
    assert "_protocol" not in payload
    r = asyncio.run(m.send_all_clear())
    assert r["ok"] and not r["qrf"]["alert"]["open"]
    assert posts[-1][1]["content"] == "✅ All clear — Ace at Shubin SM0-22. Stand down."
    assert posts[-1][1]["allowed_mentions"]["roles"] == [] and "<@" not in posts[-1][1]["content"]
    assert not asyncio.run(m.send_all_clear())["ok"]       # nothing open any more


def test_relay_flow_sends_kind_flags(tmp_path):
    m = _mgr(tmp_path, "relay")
    relay = []

    def relay_poster(url, body, token):
        relay.append((url, body))
        return 200, json.dumps({"ok": True, "message_id": "112233445566778899"})

    def sender(url, body, method="POST", token=""):
        relay.append((url, body))
        return 200, "{}"
    m.relay_poster, m.sender = relay_poster, sender
    assert asyncio.run(m.send_alert(SHIP, VG, combat=None))["ok"]
    body = relay[-1][1]
    assert body["kind"] == "mayday" and body["content"] == \
        "Under fire at Shubin SM0-22. Unknown hostiles. I'm in a Prospector, shields at 50%!"
    assert m.alert_state()["can_edit"]
    assert asyncio.run(m.update_threat("ships"))["ok"]
    assert relay[-1][1]["kind"] == "threat_update" and relay[-1][1]["message_id"] == "112233445566778899"
    assert "Hostile ships" in relay[-1][1]["content"]
    assert asyncio.run(m.send_all_clear())["ok"]
    assert relay[-1][1]["kind"] == "all_clear"
    assert relay[-1][1]["content"] == "✅ All clear — Ace at Shubin SM0-22. Stand down."
    assert "<@" not in json.dumps(relay[-1][1])


def test_no_message_id_means_no_edit_but_all_clear_works(tmp_path):
    m = _mgr(tmp_path)
    m.poster = lambda url, payload: (204, "")
    asyncio.run(m.send_alert(SHIP, VG))
    assert m.alert_state() == {"open": True, "minimized": False, "can_edit": False, "threat": "", "chips": list(qrf.THREAT_CHIPS)}
    assert not asyncio.run(m.update_threat("ships"))["ok"]
    assert asyncio.run(m.send_all_clear())["ok"]


def test_test_send_does_not_open_alert(tmp_path):
    m = _mgr(tmp_path)
    m.poster = lambda url, payload: (200, json.dumps({"id": "123456789012"}))
    assert asyncio.run(m.send_alert(SHIP, VG, test=True))["ok"]
    assert not m.alert_state()["open"]


WORKER_HARNESS = r"""
import worker from "./worker.js";
const sent = [];
globalThis.fetch = async (url, opt) => {
  const u = String(url);
  if (u.includes("/members/")) return new Response(JSON.stringify({ roles: [] }), { status: 200 });
  sent.push({ url: u, method: opt.method, body: JSON.parse(opt.body) });
  return new Response(JSON.stringify({ id: "555666777888999000" }), { status: 200 });
};
const env = { TOKEN_SECRET: "s3cret", DISCORD_GUILD_ID: "1", DISCORD_WEBHOOK_URL: "https://example.invalid/hook",
              QRF_ROLE_ID: "123456789012345678" };
const enc = (o) => Buffer.from(JSON.stringify(o)).toString("base64url");
async function sign(p) {
  const k = await crypto.subtle.importKey("raw", new TextEncoder().encode(env.TOKEN_SECRET), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const b = enc(p);
  const s = await crypto.subtle.sign("HMAC", k, new TextEncoder().encode(b));
  return b + "." + Buffer.from(s).toString("base64url");
}
const tok = await sign({ uid: "42", user: "Ace", iat: Math.floor(Date.now() / 1000) });
async function call(body) {
  const r = await worker.fetch(new Request("https://relay.invalid/alert", { method: "POST",
    headers: { authorization: "Bearer " + tok, "content-type": "application/json" }, body: JSON.stringify(body) }), env);
  return { status: r.status, body: await r.json() };
}
const embed = { title: "t", fields: [{ name: "LOCATION", value: "Grim Hex" }],
                footer: { text: "Responders: join Scramble/QRF voice" } };
const out = {};
out.mayday = await call({ kind: "mayday", embed, content: "Under fire at Grim Hex. 2 Arrows. I'm on foot!" });
out.allclear = await call({ kind: "all_clear", content: "\u2705 All clear \u2014 Ace at Grim Hex. Stand down." });
out.edit = await call({ kind: "threat_update", message_id: "555666777888999000", embed, content: "x <@&123456789012345678> @everyone" });
out.legacy = await call({ embed });
out.test = await call({ test: true, embed, content: "Under fire at Grim Hex." });
out.sent = sent;
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_worker_alert_kinds(tmp_path):
    shutil.copy(ROOT / "qrf-worker" / "worker.js", tmp_path / "worker.js")
    (tmp_path / "package.json").write_text('{"type":"module"}')
    (tmp_path / "h.mjs").write_text(WORKER_HARNESS, encoding="utf-8")
    res = subprocess.run(["node", "h.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    o = json.loads(res.stdout)
    md, ac, ed, lg, ts = o["sent"]
    assert md["body"]["content"] == f"<@&{ROLE}> — Under fire at Grim Hex. 2 Arrows. I'm on foot!"
    assert md["body"]["allowed_mentions"]["roles"] == [ROLE]
    assert md["body"]["embeds"][0]["footer"]["text"].startswith("Responders: join Scramble/QRF voice")
    assert "wait=true" in md["url"] and o["mayday"]["body"]["message_id"] == "555666777888999000"
    assert ac["body"]["content"] == "✅ All clear — Ace at Grim Hex. Stand down."
    assert ac["body"]["allowed_mentions"]["roles"] == [] and "<@" not in ac["body"]["content"]
    assert ed["method"] == "PATCH" and ed["url"].endswith("/messages/555666777888999000")
    assert "<@" not in ed["body"]["content"] and "@everyone" not in ed["body"]["content"]
    assert ed["body"]["allowed_mentions"]["roles"] == []
    assert lg["body"]["content"] == f"<@&{ROLE}> 🚨 **QRF / MAYDAY ALERT**"      # older Dash builds unchanged
    assert "<@" not in ts["body"]["content"] and ts["body"]["content"].startswith("✅ **APEX DASH QRF TEST**")
