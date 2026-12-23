"""静态前端产物检查：不依赖 Node，在本地测试中验证联邦构建结果。"""
from __future__ import annotations

from support import ROOT

DIST = ROOT / "plugins.v3" / "agentrecognize" / "dist"
ASSETS = DIST / "assets"


def test_federation_artifacts_expose_config_and_page():
    remote = ASSETS / "remoteEntry.js"
    assert remote.is_file()
    text = remote.read_text(encoding="utf-8")
    assert "./Config" in text
    assert "./Page" in text
    assert "AgentRecognize" in text


def test_federation_assets_do_not_include_global_vuetify_css():
    assert not list(ASSETS.glob("*.css")), "unexpected CSS asset; Vuetify styles must stay shared"
    forbidden = [
        path
        for path in ASSETS.glob("*.js")
        if "vuetify/styles" in path.read_text(encoding="utf-8")
    ]
    assert not forbidden, f"forbidden Vuetify style import found: {forbidden}"


def test_built_assets_have_no_hardcoded_secret():
    for path in ASSETS.glob("*.js"):
        text = path.read_text(encoding="utf-8")
        assert "sk-" not in text
        assert "Bearer " not in text
