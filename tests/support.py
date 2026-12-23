"""本地测试共享工具：加载纯 Python 子模块，避免真实宿主依赖。"""
from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = ROOT / "plugins.v3" / "agentrecognize"
PACKAGE = "agentrec_pure"


def load_pure_package() -> types.ModuleType:
    if PACKAGE in sys.modules:
        return sys.modules[PACKAGE]
    package = types.ModuleType(PACKAGE)
    package.__path__ = [str(PLUGIN_DIR)]
    sys.modules[PACKAGE] = package
    return package


def load_module(name: str):
    load_pure_package()
    return importlib.import_module(f"{PACKAGE}.{name}")
