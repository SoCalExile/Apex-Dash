"""Calibrate the ping-signature search region (read-only: screen capture / image files only, no game input).

  python sigcalib.py --shot                      # save the screen now to sigcalib_shot.png (ping a rock first)
  python sigcalib.py --image sigcalib_shot.png   # read it with the current ore_config.json (whole screen or search_region)
  python sigcalib.py --image shot.png --region 1500 300 900 700
                                                 # try a region (pixels of THIS image): draws it on sigcalib_preview.png,
                                                 # reads inside it and prints the "search_region" JSON to paste into
                                                 # ore_config.json -> "signature"

Without search_region the reader looks at the whole screen (it follows the HUD with head tracking), which is
the safe default. A region only makes it faster / avoids other HUD numbers.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

import oreocr

HERE = Path(__file__).resolve().parent


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--shot", nargs="?", const="sigcalib_shot.png", metavar="OUT.png", help="grab the screen now")
    ap.add_argument("--image", metavar="SHOT", help="screenshot to read")
    ap.add_argument("--region", nargs=4, type=int, metavar=("X", "Y", "W", "H"), help="search region in pixels of the image")
    ap.add_argument("--config", help="ore_config.json path")
    ap.add_argument("--engine", help="windows | tesseract")
    a = ap.parse_args()
    cfg = oreocr.load_config(Path(a.config) if a.config else None)
    if a.shot:
        import mss
        from PIL import Image
        with mss.mss() as m:
            mon, why = oreocr.pick_monitor(m.monitors, cfg.get("monitor", "game"), oreocr.game_window_rect(),
                                             bool(cfg.get("monitor_strict", False)))
            g = m.grab(mon)
            Image.frombytes("RGB", g.size, g.bgra, "raw", "BGRX").save(a.shot)
        print(f"saved {a.shot} ({g.size[0]}x{g.size[1]}, {why})")
        if not a.image:
            a.image = a.shot
    if not a.image:
        ap.print_help()
        return 1
    import numpy as np
    from PIL import Image, ImageDraw
    img = Image.open(a.image).convert("RGB")
    W, H = img.size
    sc = dict(cfg["signature"])
    if a.region:
        x, y, w, h = a.region
        sc["search_region"] = {"x": x, "y": y, "w": w, "h": h, "ref_w": W, "ref_h": H}
    try:
        eng = oreocr.make_engine(cfg)
    except oreocr.OcrUnavailable as e:
        print(f"OCR engine unavailable: {e}", file=sys.stderr)
        return 2
    reader = oreocr.SigReader(eng, sc)
    x0, y0, x1, y1 = reader.search_box(W, H)
    prev = img.copy()
    ImageDraw.Draw(prev).rectangle([x0, y0, x1 - 1, y1 - 1], outline=(255, 200, 0), width=max(2, H // 360))
    prev.save(HERE / "sigcalib_preview.png")
    out = asyncio.run(reader.poll(np.asarray(img), in_burst=True))
    f = out.get("found") or []
    print(f"search area: {x0},{y0} to {x1},{y1} of {W}x{H}  (preview: sigcalib_preview.png)")
    if f:
        for v in f:
            print(f"READ  {v.get('text')}   pin at {v['pin'][0]},{v['pin'][1]}   {v.get('votes')}/{v.get('reads')} OCR reads agree")
    else:
        print("NOTHING READ in that area. Include the whole radar/scan HUD with the pin icon + number, or drop search_region.")
    if a.region:
        r = {"x": a.region[0], "y": a.region[1], "w": a.region[2], "h": a.region[3], "ref_w": W, "ref_h": H}
        print('\nPaste into ore_config.json under "signature":\n  "search_region": ' + json.dumps(r))
    return 0 if f else 3


if __name__ == "__main__":
    raise SystemExit(main())
