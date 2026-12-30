import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import apex
import dashmodel

FX = ["bass", "robot", "shimmer", "reverb"]


def test_new_install_defaults_to_apex_with_fx(tmp_path):
    b = apex.Betty(cfg_path=tmp_path / "betty.json")
    assert b.cfg["voice"] == "aegis"
    assert b.cfg["fx"] == FX


def test_betty_json_without_voice_key_gets_defaults(tmp_path):
    p = tmp_path / "betty.json"
    p.write_text(json.dumps({"volume": 60}), encoding="utf-8")
    b = apex.Betty(cfg_path=p)
    assert b.cfg["voice"] == "aegis" and b.cfg["fx"] == FX and b.cfg["volume"] == 60


def test_saved_voice_and_fx_are_kept(tmp_path):
    p = tmp_path / "betty.json"
    p.write_text(json.dumps({"voice": "hornet"}), encoding="utf-8")
    b = apex.Betty(cfg_path=p)
    assert b.cfg["voice"] == "hornet" and b.cfg["fx"] == []
    p.write_text(json.dumps({"voice": "viper", "fx": ["deep"]}), encoding="utf-8")
    b = apex.Betty(cfg_path=p)
    assert b.cfg["voice"] == "viper" and b.cfg["fx"] == ["deep"]
    p.write_text(json.dumps({"voice": "aegis", "fx": []}), encoding="utf-8")
    b = apex.Betty(cfg_path=p)
    assert b.cfg["fx"] == []          # user cleared FX on purpose


def test_apex_label_alias_and_first_in_pickers(tmp_path):
    assert apex.VOICES["aegis"] == "Apex"
    assert dashmodel.BETTY_VOICES[0] == ("aegis", "APEX")
    assert not any("AEGIS" in label for _, label in dashmodel.BETTY_VOICES)
    html = (Path(__file__).resolve().parents[1] / "web" / "apex.html").read_text(encoding="utf-8")
    assert 'var BETTY_VOICES=[["aegis","APEX"]' in html and "AEGIS (DEEP AI)" not in html
    p = tmp_path / "betty.json"
    p.write_text(json.dumps({"voice": "apex"}), encoding="utf-8")
    b = apex.Betty(cfg_path=p)
    assert b.cfg["voice"] == "aegis"
    assert b.set_voice("Apex") and b.cfg["voice"] == "aegis"
    assert (Path(__file__).resolve().parents[1] / "sounds" / "aegis").is_dir()
