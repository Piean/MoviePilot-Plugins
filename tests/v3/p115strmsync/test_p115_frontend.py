"""P115StrmSync 联邦前端产物静态检查。"""
from __future__ import annotations

from support import ROOT

ASSETS = ROOT / "plugins.v3" / "p115strmsync" / "dist" / "assets"


def test_federation_exposes_config_and_page():
    remote = ASSETS / "remoteEntry.js"
    assert remote.is_file()
    text = remote.read_text(encoding="utf-8")
    assert "./Config" in text and "./Page" in text
    assert "P115StrmSync" in text


def test_assets_have_no_global_vuetify_css():
    assert not list(ASSETS.glob("*.css")), "Vuetify CSS must stay shared by host"
    for path in ASSETS.glob("*.js"):
        assert "vuetify/styles" not in path.read_text(encoding="utf-8"), path.name
