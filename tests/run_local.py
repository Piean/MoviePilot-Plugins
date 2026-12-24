#!/usr/bin/env python3
"""无需 pytest 的轻量测试执行器：运行 tests/v3/<plugin>/test_* 函数。"""
from __future__ import annotations

import importlib.util
import inspect
import sys
import traceback
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TESTS_DIR.parent))


def main() -> int:
    passed = 0
    failed = 0
    for file in sorted((TESTS_DIR / "v3").glob("*/test_*.py")):
        module_name = f"{file.parent.name}__{file.stem}"
        spec = importlib.util.spec_from_file_location(module_name, file)
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        assert spec.loader is not None
        spec.loader.exec_module(module)
        for name, func in inspect.getmembers(module, inspect.isfunction):
            if not name.startswith("test_") or func.__module__ != module.__name__:
                continue
            try:
                func()
            except Exception:
                failed += 1
                print(f"FAIL {module_name}::{name}")
                traceback.print_exc()
            else:
                passed += 1
                print(f"PASS {module_name}::{name}")
    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
