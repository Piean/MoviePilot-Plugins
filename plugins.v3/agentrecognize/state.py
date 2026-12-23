"""
最近识别记录存储；不实现任何结果缓存。
"""
from __future__ import annotations

import copy
import threading
from typing import Any

HISTORY_KEY = "recent_history"
HISTORY_LIMIT = 50


class HistoryStore:
    """在插件数据中保存最近 50 条尝试摘要。"""

    def __init__(self, plugin: Any, *, logger: Any = None, limit: int = HISTORY_LIMIT) -> None:
        self._plugin = plugin
        self._logger = logger
        self._limit = max(1, int(limit))
        self._lock = threading.Lock()
        self._records: list[dict[str, Any]] = []
        self._load()

    def _log_warning(self, message: str) -> None:
        if self._logger is not None:
            try:
                self._logger.warning(message)
            except Exception:
                pass

    def _load(self) -> None:
        try:
            raw = self._plugin.get_data(HISTORY_KEY)
        except Exception as exc:  # pragma: no cover - 依赖宿主实现
            self._log_warning(f"读取最近识别记录失败：{exc}")
            raw = None
        items: Any = raw.get("items") if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            items = []
        clean = [copy.deepcopy(item) for item in items if isinstance(item, dict)]
        self._records = clean[-self._limit :]

    def append(self, record: dict[str, Any]) -> None:
        with self._lock:
            self._records.append(copy.deepcopy(record))
            if len(self._records) > self._limit:
                del self._records[: len(self._records) - self._limit]
            try:
                self._plugin.save_data(HISTORY_KEY, {"items": self._records})
            except Exception as exc:  # pragma: no cover - 依赖宿主实现
                self._log_warning(f"保存最近识别记录失败：{exc}")

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            newest_first = list(reversed(copy.deepcopy(self._records)))
        stats = {
            "attempts": len(newest_first),
            "success": 0,
            "model_failed": 0,
            "mp_failed": 0,
        }
        for item in newest_first:
            status = item.get("status")
            if status == "success":
                stats["success"] += 1
            elif status == "mp_failed":
                stats["mp_failed"] += 1
            elif status == "failed":
                stats["model_failed"] += 1
        return {"items": newest_first, "stats": stats, "total": len(newest_first)}
