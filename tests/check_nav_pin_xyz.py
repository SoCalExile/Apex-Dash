"""NB-98: bare 'x, y, z' pins in the NAV Add POI box (native + web share /api/nav/poi -> VerseGuide.add_poi).

Run:  python3 tests/check_nav_pin_xyz.py
"""
import json
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import verseguide as v  # noqa: E402

NYX_FIX = "Coordinates: x:6468548153.80 y:-3793813014.84 z:-14327.48"   # system-frame fix on Nyx I (from code comments)
A = "-842.841, -350.728, 408.189"
B = "-341.563, -322.204, 882.909"


def nav(body="Nyx I", fix=True):
    d = pathlib.Path(tempfile.mkdtemp())
    vg = v.VerseGuide(d / "verseguide.json", pois_path=d / "nav_pois.json")
    if fix:
        c, how = vg.resolve_frame(v.parse_showlocation(NYX_FIX))
        assert how == "converted", how
        vg.apply_fix(c)
    vg.tele_body = body
    return vg


def main():
    fails = 0

    def check(cond, label):
        nonlocal fails
        print(("PASS " if cond else "FAIL ") + label)
        fails += 0 if cond else 1

    vg = nav()
    print(f"current body: {vg.current_body()} (fix frame {vg.fix.get('frame')})")
    for t in (A, B):
        ok, msg, poi = vg.add_poi({"coords": t})
        snap = vg.snapshot()
        g = snap.get("guide") or {}
        saved = [p for p in json.loads(vg.pois_path.read_text())["pois"] if poi and p["id"] == poi["id"]]
        print(f"\ninput: {t}\n  ok={ok}  reply: {msg}")
        if poi:
            R = v._BODY_TABLE["nyx1"][1]
            r = (poi["x"] ** 2 + poi["y"] ** 2 + poi["z"] ** 2) ** 0.5
            print(f"  pin: body={poi['body']} lat={poi['lat']:.4f} lon={poi['lon']:.4f} "
                  f"local xyz (m)=({poi['x']:.0f}, {poi['y']:.0f}, {poi['z']:.0f}) alt={r - R:.0f} m "
                  f"frame={poi.get('frame')} scar={v.to_scar(poi['lat'], poi['lon'])}")
            row = [q for q in snap["pois"] if q["id"] == poi["id"]][0]
            print(f"  guidance to it: {g.get('mode')} / {g.get('instruction')} / {g.get('distance_text')}; "
                  f"list distance {row.get('distance_text')}")
        check(ok and poi and poi["body"] == "Nyx I" and saved and saved[0].get("frame") == "body:nyx1",
              f"{t} saved as a Nyx I pin")
        check(bool(g.get("distance_text")) and g.get("mode") == "surface", f"{t} guidance + distance shown")

    # variants
    for t in ("-842.841 -350.728 408.189", "(-842.841; -350.728; 408.189)", "x: -842.841, y: -350.728, z: 408.189"):
        ok, msg, poi = nav().add_poi({"coords": t})
        check(ok and abs(poi["lat"] - 24.0910) < 1e-3, f"variant {t!r} -> {msg}")

    # metres typed bare (body-local /showlocation numbers without labels)
    ok, msg, poi = nav().add_poi({"coords": "-842841, -350728, 408189"})
    check(ok and abs(poi["lat"] - 24.0910) < 1e-3 and "in m" in msg, f"bare metres -> {msg}")

    # old formats unchanged
    ok, msg, poi = nav().add_poi({"coords": "-10.3, 93.0"})
    check(ok and poi["lat"] == -10.3 and poi["lon"] == 93.0, f"lat, lon still works -> {msg}")
    ok, msg, poi = nav().add_poi({"coords": "Coordinates: x:-842841 y:-350728 z:408189\nZone: Nyx I"})
    check(ok and abs(poi["lat"] - 24.0910) < 1e-3, f"/showlocation text still works -> {msg}")

    # errors are explicit
    ok, msg, poi = nav().add_poi({"coords": "somewhere nice"})
    check(not ok and "nothing saved" in msg, f"garbage -> {msg}")
    ok, msg, poi = nav().add_poi({"coords": "1, 2, 3"})
    check(not ok and "doesn't fit Nyx I" in msg, f"1, 2, 3 -> {msg}")
    ok, msg, poi = nav(body=None, fix=False).add_poi({"coords": A})
    check(not ok and "PING LOC" in msg, f"no body known -> {msg}")
    vg = nav(body="Daymar")
    vg.apply_fix({"lat": 10.0, "lon": 20.0, "radius_m": 295000.0, "body": "Daymar", "kind": "latlon"})
    ok, msg, poi = vg.add_poi({"coords": A})
    # Daymar radius 295 km: 1000 km from centre is 3.4x radius -> rejected rather than misplaced
    check(not ok, f"triple that doesn't fit the current body -> {msg}")

    print("\nALL PASS" if not fails else f"\n{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
