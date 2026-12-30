"""Web/tablet Betty volume slider uses Web Audio gain and per-device storage."""
from pathlib import Path

HTML = Path(__file__).resolve().parents[1] / "web" / "apex.html"


def test_web_betty_volume_slider_exists():
    html = HTML.read_text(encoding="utf-8")
    assert 'id="cfgBettyVol"' in html
    assert 'id="cfgBettyVolume"' in html
    assert ">VOLUME<" in html
    assert "createGain" in html
    assert "createMediaElementSource" in html
    assert "apexBettyVolume" in html
    assert "localStorage.setItem(BETTY_VOL_KEY" in html
    assert "bettyState().volume" in html
    assert "bettyEnsureGraph()" in html
