"""Invisible native window: offscreen platform leak, log isolation, show ack."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import nativedash as nd


def test_log_goes_to_override_not_repo(tmp_path, monkeypatch):
    target = tmp_path / "native.log"
    monkeypatch.setattr(nd, "LOG", target)
    nd.log("hello from test")
    assert "hello from test" in target.read_text(encoding="utf-8")
    assert nd.LOG != nd.HERE / "nativedash.log" or os.environ.get("APEX_NATIVEDASH_LOG")


def test_drop_offscreen_platform_for_normal_start(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    dropped = nd.drop_offscreen_platform(False)
    assert dropped == "offscreen"
    assert "QT_QPA_PLATFORM" not in os.environ
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    assert nd.drop_offscreen_platform(True) == ""
    assert os.environ["QT_QPA_PLATFORM"] == "offscreen"


def test_show_request_ack_reports_visibility(tmp_path, monkeypatch):
    monkeypatch.setattr(nd, "HERE", tmp_path)
    (tmp_path / ".dash_show_request").write_text(json.dumps({"nonce": "abc"}), encoding="utf-8")

    class Fake:
        def show(self):
            pass
        def raise_(self):
            pass
        def isVisible(self):
            return False
        def winId(self):
            return 1

    nd.answer_show_request(Fake())
    ack = json.loads((tmp_path / ".dash_show_ack").read_text(encoding="utf-8"))
    assert ack["nonce"] == "abc"
    assert ack["visible"] is False
    assert not (tmp_path / ".dash_show_request").exists()


def test_launcher_child_env_drops_offscreen(monkeypatch):
    import importlib.machinery
    import importlib.util
    path = Path(__file__).resolve().parents[1] / "launcher.pyw"
    loader = importlib.machinery.SourceFileLoader("apex_launcher", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    env = mod._child_env()
    assert "QT_QPA_PLATFORM" not in env
