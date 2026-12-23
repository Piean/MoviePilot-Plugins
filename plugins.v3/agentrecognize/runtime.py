"""
同步/异步桥接与识别重入旁路。
"""
from __future__ import annotations

import asyncio
import contextvars
import threading
from contextlib import contextmanager
from typing import Any, Generator

_BYPASS: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "agentrecognize_bypass", default=False
)


def is_bypassed() -> bool:
    """当前调用链是否由本插件发起；是则插件模块入口必须返回 None。"""
    return bool(_BYPASS.get())


@contextmanager
def bypass_guard() -> Generator[None, None, None]:
    """在调用 MP 内部识别时临时旁路本插件，退出时恢复原值。"""
    token = _BYPASS.set(True)
    try:
        yield
    finally:
        _BYPASS.reset(token)


def _run_in_new_thread(coro: Any) -> Any:
    """在独立线程的新事件循环里运行 coroutine（当前线程已有运行中的循环时使用）。"""
    result: dict[str, Any] = {}

    def _runner() -> None:
        try:
            result["value"] = asyncio.run(coro)
        except BaseException as exc:  # noqa: BLE001 - 需要把异常原样传回调用线程
            result["error"] = exc

    thread = threading.Thread(
        target=_runner,
        name="agentrecognize-sync-bridge",
        daemon=True,
    )
    thread.start()
    thread.join()
    if "error" in result:
        raise result["error"]
    return result.get("value")


def run_coroutine_sync(coro: Any) -> Any:
    """
    把插件内部的 async 核心运行为同步结果。

    - 当前线程没有运行中的 asyncio loop：直接 asyncio.run。
    - 当前线程已在 loop 中：放到独立线程运行，避免 asyncio.run 报错。
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    return _run_in_new_thread(coro)
