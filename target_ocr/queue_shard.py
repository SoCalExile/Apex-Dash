"""Apex Dash - friendly shard name from Star Citizen's GAME SERVER QUEUE dialog (read-only).

While the PU is loading, the menu shows a centered dialog:

    GAME SERVER QUEUE
    Connecting to resourceful_administration.
    Your current position in the queue is 6.

Game.log only records the raw shard id (pub_use1b_13459838_120), so this reader OCRs the dialog and
returns the friendly name ("resourceful_administration"). It lives in the `target_ocr` namespace
sub-package next to the `target_ocr.py` module (a module wins over a namespace directory, so
`import target_ocr` is unchanged) and reuses that module's headless OCR subprocess
(`python -m target_ocr --worker`) for screen capture + OCR, so native mss / WinRT crashes stay out of
the dash process. Nothing here sends input.
"""
from __future__ import annotations

import io
import re
import shutil
import subprocess
import threading
import time

# normalized crop of the game monitor: dead-center GAME SERVER QUEUE box
# widened so long "Connecting to <adjective>_<noun>." lines never clip at the right edge
# (1440p / ultrawide)
QUEUE_BOX = (0.30, 0.35, 0.70, 0.62)

# Capture everything after "Connecting to" up to '.', a newline or end of line (max 64 chars). Windows OCR
# sometimes reads the '_' between the two words as a space, a hyphen or drops it next to a space, so the
# separator is normalized afterwards instead of ending the match at the first non-word character.
_CONNECT_RE = re.compile(r"Connecting\s+to\s+([^\.\r\n]{1,64})", re.I)
_QUEUE_HINT_RE = re.compile(r"GAME\s*SERVER\s*QUEUE|position\s+in\s+the\s+queue", re.I)
# words that can follow "Connecting to" in other dialogs but are never shard names
_JUNK = {"server", "servers", "the", "game", "queue", "star", "citizen", "services", "service"}
FRIENDLY_MAX_LEN = 64
# '_' or the glyphs OCR may return in its place: hyphen / dashes, spaces, or OCR look-alikes
_SEP_RE = re.compile(r'[\s_\-\u2010-\u2015\u2212~"]+')


def normalize_friendly_name(name) -> str:
    """'Honorable dragon.' / 'honorable-dragon' / 'splendid_administration' -> 'honorable_dragon' etc. ('' if invalid)."""
    s = str(name or "").replace("\u00a0", " ").strip()
    s = s.strip(".,:;\"'!|").strip().lower()
    if not s or len(s) > FRIENDLY_MAX_LEN + 8:
        return ""
    parts = [p for p in _SEP_RE.split(s) if p]
    if not parts or not all(re.fullmatch(r"[a-z0-9]+", p) for p in parts):
        return ""
    if not parts[0][0].isalpha():
        return ""
    out = "_".join(parts)
    if len(out) < 3 or len(out) > FRIENDLY_MAX_LEN:
        return ""
    if any(p in _JUNK for p in parts) or out == "the_server":
        return ""
    return out


def friendly_name_is_partial(name) -> bool:
    """True for a stored name that is only one word (no '_'): likely a truncated OCR read such as
    'splendi' / 'honorable' that a later full 'word_word' read should replace."""
    s = normalize_friendly_name(name)
    return bool(s) and "_" not in s


def parse_queue_text(text_or_lines) -> str:
    """'Connecting to resourceful_administration.' -> 'resourceful_administration' ('' if absent)."""
    if text_or_lines is None:
        return ""
    if isinstance(text_or_lines, (list, tuple)):
        text = "\n".join(str(x) for x in text_or_lines)
    else:
        text = str(text_or_lines)
    text = text.replace("\u00a0", " ")
    for m in _CONNECT_RE.finditer(text):
        name = normalize_friendly_name(m.group(1))
        if name:
            return name
    return ""


def looks_like_queue_dialog(text_or_lines) -> bool:
    if isinstance(text_or_lines, (list, tuple)):
        text = "\n".join(str(x) for x in text_or_lines)
    else:
        text = str(text_or_lines or "")
    return bool(_QUEUE_HINT_RE.search(text))


def crop_queue_box(img, box=QUEUE_BOX):
    """Crop a full-monitor image to the queue dialog. Small images (already crops) pass through."""
    w, h = img.size
    if w < 1000 or h < 500:
        return img
    l, t, r, b = box
    return img.crop((int(round(l * w)), int(round(t * h)), int(round(r * w)), int(round(b * h))))


def _prep(img, scale=2, invert=False):
    from PIL import Image, ImageOps
    g = ImageOps.autocontrast(ImageOps.grayscale(img), cutoff=1)
    if invert:
        g = ImageOps.invert(g)
    if scale and scale != 1:
        g = g.resize((g.width * scale, g.height * scale), Image.LANCZOS)
    return g


def _tesseract_lines(img) -> list[str]:
    """Tesseract CLI fallback (used when oreocr's engines are unavailable, e.g. on the Linux box)."""
    exe = shutil.which("tesseract")
    if not exe:
        return []
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    try:
        p = subprocess.run([exe, "stdin", "stdout", "--psm", "6"], input=buf.getvalue(),
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
    except Exception:
        return []
    return p.stdout.decode("utf-8", "replace").splitlines()


def ocr_lines(img, reader=None) -> list[str]:
    """OCR a (cropped) image to text lines: oreocr engine (Windows OCR / Tesseract), then CLI fallback."""
    lines: list[str] = []
    try:
        if reader is None:
            import target_ocr
            reader = target_ocr.OcrReader()
        if reader.available():
            for invert in (False, True):
                got = [str(x) for x in (reader.lines(_prep(img, 2, invert)) or [])]
                lines = lines or got
                if parse_queue_text(got):
                    return got
    except Exception:
        pass
    for invert in (False, True):
        got = _tesseract_lines(_prep(img, 2, invert))
        lines = lines or got
        if parse_queue_text(got):
            return got
    return lines


def extract_friendly_name(image, reader=None) -> str:
    """Friendly shard name from a screenshot path / PIL image of the game monitor ('' if none).
    Never raises."""
    try:
        from PIL import Image
        if isinstance(image, str) or hasattr(image, "__fspath__"):
            img = Image.open(image)
            img.load()
        else:
            img = image
        img = crop_queue_box(img.convert("RGB"))
        return parse_queue_text(ocr_lines(img, reader))
    except Exception:
        return ""


class QueueShardReader:
    """Parent-side client that asks a headless target_ocr worker to OCR the queue box.

    Uses target_ocr.OcrSubprocess with region 'custom' = QUEUE_BOX. One request at a time; the
    subprocess starts lazily and is closed after `idle_close_s` without reads."""

    def __init__(self, popen=None, idle_close_s: float = 90.0):
        self._popen = popen
        self.idle_close_s = float(idle_close_s)
        self._sub = None
        self._lock = threading.Lock()
        self._last_use = 0.0
        self.last_error = None
        self.reads = 0

    def _client(self):
        import target_ocr
        if self._sub is None:
            kw = {"popen": self._popen} if self._popen is not None else {}
            self._sub = target_ocr.OcrSubprocess(**kw)
        if not self._sub.alive():
            self._sub.start()
        return self._sub

    def read(self) -> dict:
        """{'ok', 'name', 'lines', 'error'}; never raises."""
        out = {"ok": False, "name": "", "lines": [], "error": None}
        with self._lock:
            try:
                res = self._client().request("custom", QUEUE_BOX)
                self.reads += 1
                self._last_use = time.monotonic()
                lines = list(res.get("lines") or []) if isinstance(res, dict) else []
                out.update(ok=bool(isinstance(res, dict) and res.get("ok")), lines=lines,
                           error=res.get("error") if isinstance(res, dict) else "bad reply",
                           name=parse_queue_text(lines))
            except Exception as e:
                out["error"] = str(e) or type(e).__name__
                self.close()
        self.last_error = out["error"]
        return out

    def close_if_idle(self):
        with self._lock:
            if self._sub is not None and time.monotonic() - self._last_use > self.idle_close_s:
                self.close()

    def close(self):
        sub, self._sub = self._sub, None
        if sub is not None:
            try:
                sub.close()
            except Exception:
                pass
