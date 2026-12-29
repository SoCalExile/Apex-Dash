"""FPS revision 3: in-game minimap overlay (window flags, layout persistence, toggle endpoint) and
PILOT VITALS bottom band (CrimeStat + aUEC instead of the duplicate body temp / heart rate)."""
import asyncio
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_layout_keeps_fpsmap_and_auto_foot(tmp_path):
    _app()
    import overlays as ov
    assert "fpsmap" in ov.KINDS
    lay = ov.default_layout()
    assert lay["overlays"]["fpsmap"]["enabled"] is False
    assert lay["fps_map_auto_foot"] is False
    lay["overlays"]["fpsmap"].update({"enabled": True, "x": 100, "y": 80, "w": 360, "h": 380})
    lay["fps_map_auto_foot"] = True
    path = tmp_path / "overlay_layout.json"
    assert ov.save_layout(lay, path)
    back = ov.load_layout(path)
    assert back["overlays"]["fpsmap"]["enabled"] is True
    assert back["fps_map_auto_foot"] is True
    assert back["overlays"]["fpsmap"]["w"] == 360
    # old layout files without the new keys still load
    old = {"schema": ov.SCHEMA, "overlays": {"nav": {"enabled": True}}}
    path.write_text(json.dumps(old))
    back = ov.load_layout(path)
    assert back["overlays"]["nav"]["enabled"] is True and back["fps_map_auto_foot"] is False


def test_overlay_window_flags_and_lock(tmp_path):
    from PySide6.QtCore import Qt
    _app()
    import overlays as ov
    mgr = ov.OverlayManager(tmp_path / "overlay_layout.json")
    w = mgr.window("fpsmap")
    fl = w.windowFlags()
    assert fl & Qt.FramelessWindowHint
    assert fl & Qt.WindowStaysOnTopHint
    assert fl & Qt.WindowDoesNotAcceptFocus
    assert w.testAttribute(Qt.WA_ShowWithoutActivating)
    assert w.testAttribute(Qt.WA_TranslucentBackground)
    assert w.map is not None and w.map.isHidden()
    w.set_locked(True)
    assert w.windowFlags() & Qt.WindowTransparentForInput
    w.set_locked(False)
    assert not (w.windowFlags() & Qt.WindowTransparentForInput)
    mgr.close_all()


def test_pilot_vitals_bottom_band_shows_crimestat_and_auec():
    _app()
    import nativedash as nd
    vp = nd.VitalsPanel()
    vp.set_law(2, 1284500)
    assert vp.crime == 2 and vp.uec == 1284500
    src = Path(nd.__file__).read_text(encoding="utf-8")
    start = src.index("class VitalsPanel")
    end = src.index("class EnvPanel")
    body = src[start:end]
    assert '"CRIMESTAT"' in body and '"aUEC"' in body
    assert '"BODY TEMP"' not in body and '"HEART RATE"' not in body
    assert "self.fpsCsChip" not in src and "self.fpsUecChip" not in src
    html = (ROOT / "web" / "apex.html").read_text(encoding="utf-8")
    assert 'id="fpsJurCs"' not in html and 'id="fpsUecChip"' not in html
    assert 'id="fpsMapOv"' not in html
    assert "/api/fps/map-overlay" in html


def test_bridge_overlay_endpoint_relays_to_native_dash():
    src = (ROOT / "bridge.py").read_text(encoding="utf-8")
    assert 'app.router.add_post("/api/fps/map-overlay", fps_map_overlay_post)' in src
    assert 'app.router.add_get("/api/fps/map-overlay", fps_map_overlay_get)' in src
    assert '"fps_map_overlay_state"' in src
    nd = (ROOT / "nativedash.py").read_text(encoding="utf-8")
    assert 'm.get("type") == "fps_map_overlay"' in nd
    assert "MAP OVERLAY ON" in nd and "MAP OVERLAY OFF" in nd
    assert "fpsMapOverlay" not in nd          # the in-dash big map overlay is gone
