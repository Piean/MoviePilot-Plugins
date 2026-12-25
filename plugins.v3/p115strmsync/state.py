"""
同步游标与最近运行记录（存于 MoviePilot plugin data，不写配置 JSON）。
"""
from __future__ import annotations

import copy
import json
import threading
import time
from typing import Any, Optional

STATE_KEY = "p115strmsync_state"
RUN_LIMIT = 50


class SyncStateStore:
    def __init__(self, plugin: Any, *, logger: Any = None) -> None:
        self._plugin = plugin
        self._logger = logger
        self._lock = threading.RLock()
        self._state: dict[str, Any] = {"cursors": {}, "runs": [], "next_due": {}}
        self._load()

    def _log(self, level: str, message: str) -> None:
        if self._logger is not None:
            try:
                getattr(self._logger, level, self._logger.info)(message)
            except Exception:
                pass

    def _load(self) -> None:
        raw = None
        try:
            raw = self._plugin.get_data(STATE_KEY)
        except Exception as exc:  # pragma: no cover - host
            self._log("warning", f"读取同步状态失败：{exc}")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception:
                raw = None
        if not isinstance(raw, dict):
            raw = {}
        cursors = raw.get("cursors") if isinstance(raw.get("cursors"), dict) else {}
        runs = raw.get("runs") if isinstance(raw.get("runs"), list) else []
        next_due = raw.get("next_due") if isinstance(raw.get("next_due"), dict) else {}
        self._state = {
            "cursors": copy.deepcopy(cursors),
            "runs": [copy.deepcopy(item) for item in runs if isinstance(item, dict)][-RUN_LIMIT:],
            "next_due": copy.deepcopy(next_due),
        }

    def _save(self) -> None:
        try:
            self._plugin.save_data(STATE_KEY, copy.deepcopy(self._state))
        except Exception as exc:  # pragma: no cover - host
            self._log("warning", f"保存同步状态失败：{exc}")

    def prepare(self, instances: list[Any]) -> None:
        """为每个实例准备游标；只有 start_time 配置变化时才重置游标。"""
        changed = False
        with self._lock:
            for instance in instances:
                record = self._state["cursors"].get(instance.id)
                configured = int(instance.start_time)
                if not isinstance(record, dict) or record.get("config_start") != configured:
                    self._state["cursors"][instance.id] = {
                        "cursor": configured,
                        "config_start": configured,
                        "updated_at": int(time.time()),
                    }
                    changed = True
            if changed:
                self._save()

    def cursor_for(self, instance: Any) -> int:
        with self._lock:
            record = self._state["cursors"].get(instance.id)
            if isinstance(record, dict) and record.get("config_start") == int(instance.start_time):
                try:
                    return int(record.get("cursor", 0))
                except (TypeError, ValueError):
                    return 0
            return int(instance.start_time)

    def set_cursor(self, instance: Any, cursor: int) -> None:
        with self._lock:
            self._state["cursors"][instance.id] = {
                "cursor": max(0, int(cursor)),
                "config_start": int(instance.start_time),
                "updated_at": int(time.time()),
            }
            self._save()

    def reset_cursor(self, instance: Any) -> None:
        with self._lock:
            self._state["cursors"][instance.id] = {
                "cursor": 0,
                "config_start": int(instance.start_time),
                "updated_at": int(time.time()),
            }
            self._save()

    def next_due(self, instance_id: str) -> Optional[float]:
        with self._lock:
            value = self._state.get("next_due", {}).get(instance_id)
            try:
                return float(value) if value is not None else None
            except (TypeError, ValueError):
                return None

    def set_next_due(self, instance_id: str, timestamp: float) -> None:
        with self._lock:
            self._state.setdefault("next_due", {})[instance_id] = float(timestamp)
            self._save()

    def append_run(self, record: dict[str, Any]) -> None:
        with self._lock:
            self._state["runs"].append(copy.deepcopy(record))
            if len(self._state["runs"]) > RUN_LIMIT:
                del self._state["runs"][: len(self._state["runs"]) - RUN_LIMIT]
            self._save()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._state)

    def last_run(self, instance_id: str) -> Any:
        with self._lock:
            for item in reversed(self._state["runs"]):
                if item.get("instance_id") == instance_id:
                    return copy.deepcopy(item)
        return None
