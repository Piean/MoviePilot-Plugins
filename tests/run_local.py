#!/usr/bin/env python3
"""无需 pytest 的轻量测试执行器：运行 tests/v3/agentrecognize 下的 test_* 函数。"""
from __future__ import annotations

import importlib
import inspect
import sys
import traceback
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
CASES_DIR = TESTS_DIR / "v3" / "agentrecognize"
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TESTS_DIR.parent))


def main() -> int:
    passed = 0
    failed = 0
    for file in sorted(CASES_DIR.glob("test_*.py")):
        module = importlib.import_module(f"tests.v3.agentrecognize.{file.stem}") if (TESTS_DIR / "v3" / "agentrecognize" / "__init__.py").exists() else None
        if module is None:
            import importlib.util

            spec = importlib.util.spec_from_file_location(file.stem, file)
            module = importlib.util.module_from_spec(spec)
            sys.modules[file.stem] = module
            assert spec.loader is not None
            spec.loader.exec_module(module)
        for name, func in inspect.getmembers(module, inspect.isfunction):
            if not name.startswith("test_") or func.__module__ != module.__name__:
                continue
            try:
                func()
            except Exception:
                failed += 1
                print(f"FAIL {file.stem}::{name}")
                traceback.print_exc()
            else:
                passed += 1
                print(f"PASS {file.stem}::{name}")
    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
