"""ALL tab stays readable on iPad-sized web Dash viewports."""
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "web" / "apex.html"


def test_tablet_all_layout_rules_are_present():
    css = HTML.read_text(encoding="utf-8")
    assert "iPad / tablet ALL" in css
    assert "#app.V-ALL #right{min-height:980px}" in css
    assert "min-height:44px" in css
    assert "(orientation:landscape) and (min-width:1025px) and (max-width:1199px)" in css
    assert "(orientation:landscape) and (min-width:1300px) and (max-width:1400px)" in css
    assert "Landscape iPad SYSTEMS tab" in css
    # Kindle Fire landscape is 1280px and must stay outside the iPad landscape rules.
    tail = css.split("iPad / tablet ALL", 1)[1]
    assert "max-width:1280px" not in tail
    assert "min-width:1280px" not in tail


def test_preset_buttons_stay_labeled_123():
    html = HTML.read_text(encoding="utf-8")
    assert ">1<" in html and ">2<" in html and ">3<" in html


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _layout(page):
    return page.evaluate(
        """() => {
          const box = (id) => {
            const r = document.getElementById(id).getBoundingClientRect();
            return {x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height)};
          };
          const main = getComputedStyle(document.querySelector('.main'));
          const sys = [];
          for (const b of document.querySelectorAll('#app.V-ALL #right button, #app.V-RIGHT #shipBank button')) {
            const r = b.getBoundingClientRect();
            if (r.width > 2 && r.height > 2) sys.push(Math.round(r.height));
          }
          return {
            display: main.display,
            dir: main.flexDirection,
            left: box('left'),
            center: box('center'),
            right: box('right'),
            sysMin: sys.length ? Math.min(...sys) : null,
          };
        }"""
    )


@pytest.fixture(scope="module")
def demo_bridge():
    pytest.importorskip("playwright.sync_api")
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "bridge.py"), "--demo", "--port", str(port), "--host", "127.0.0.1"],
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    url = f"http://127.0.0.1:{port}/api/whoami"
    ok = False
    for _ in range(50):
        if proc.poll() is not None:
            break
        try:
            urllib.request.urlopen(url, timeout=1).read()
            ok = True
            break
        except Exception:
            time.sleep(0.2)
    if not ok:
        out = proc.stdout.read() if proc.stdout else ""
        proc.kill()
        pytest.skip(f"demo bridge did not start: {out[-300:]}")
    yield port
    proc.terminate()
    try:
        proc.wait(8)
    except subprocess.TimeoutExpired:
        proc.kill()


def _open(browser, port, w, h, view):
    ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=2, has_touch=True)
    page = ctx.new_page()
    page.goto(f"http://127.0.0.1:{port}/?view={view}", wait_until="domcontentloaded")
    page.wait_for_timeout(800)
    return ctx, page


def test_ipad_all_layout_in_chromium(demo_bridge):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            # Portrait iPad mini: ALL stacks, and SYSTEMS buttons are not crushed.
            ctx, page = _open(browser, demo_bridge, 744, 1133, "ALL")
            d = _layout(page)
            assert d["dir"] == "column"
            assert d["left"]["w"] > 680
            assert d["center"]["y"] > d["left"]["y"]
            assert d["right"]["y"] > d["center"]["y"]
            assert d["sysMin"] >= 44
            ctx.close()

            # Landscape iPad mini: POWER beside FLIGHT, SYSTEMS underneath.
            ctx, page = _open(browser, demo_bridge, 1133, 744, "ALL")
            d = _layout(page)
            assert d["display"] == "grid"
            assert d["center"]["x"] > d["left"]["x"] + 200
            assert abs(d["center"]["y"] - d["left"]["y"]) < 8
            assert d["right"]["y"] > d["left"]["y"] + 200
            assert d["right"]["w"] > 1000
            assert d["sysMin"] >= 44
            ctx.close()

            # iPad Pro 12.9 landscape uses the same two-column ALL layout.
            ctx, page = _open(browser, demo_bridge, 1366, 1024, "ALL")
            d = _layout(page)
            assert d["display"] == "grid"
            assert d["center"]["x"] > d["left"]["x"] + 200
            assert d["right"]["y"] > d["left"]["y"] + 200
            assert d["sysMin"] >= 44
            ctx.close()

            # Kindle Fire HD 10 landscape keeps the three-column ALL layout.
            ctx, page = _open(browser, demo_bridge, 1280, 800, "ALL")
            d = _layout(page)
            assert d["display"] != "grid"
            assert d["dir"] == "row"
            assert d["center"]["x"] > d["left"]["x"] + 100
            assert d["right"]["x"] > d["center"]["x"] + 100
            assert abs(d["right"]["y"] - d["left"]["y"]) < 8
            ctx.close()

            # Landscape iPad mini SYSTEMS tab: utility buttons stay tall enough to read.
            ctx, page = _open(browser, demo_bridge, 1133, 744, "RIGHT")
            heights = page.evaluate(
                """() => ['ub0','ub1','ub2','ub3','ub4','ub5'].map(id => Math.round(document.getElementById(id).getBoundingClientRect().height))"""
            )
            assert min(heights) >= 44, heights
            ctx.close()
        finally:
            browser.close()
