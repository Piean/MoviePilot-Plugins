"""
同步游标与最近运行记录（存于 MoviePilot plugin data，不写配置 JSON）。
"""
from __future__ import annotations

import copy
import json
import threading
import time
from datetime import datetime
from typing import Any, Optional

STATE_KEY = "p115strmsync_state"
RUN_LIMIT = 50
STAT_FIELDS = (
    "scanned", "new_files", "media_written", "media_unchanged", "sidecar_written",
    "uploaded", "upload_unchanged", "failed", "skipped", "scrape_triggered",
)
STAT_EXTRA_FIELDS = ("runs", "failed_runs")


def _run_epoch(record: dict[str, Any]) -> float:
    value = record.get("finished_at")
    if value:
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError):
            pass
    return time.time()


def _add_to_hourly(hourly: dict[str, Any], record: dict[str, Any], epoch: Optional[float] = None) -> None:
    hour = int((time.time() if epoch is None else epoch) // 3600)
    bucket = hourly.setdefault(str(hour), {})
    for name in STAT_FIELDS:
        try:
            value = int(record.get(name, 0) or 0)
        except (TypeError, ValueError):
            value = 0
        bucket[name] = int(bucket.get(name, 0) or 0) + max(0, value)
    bucket["runs"] = int(bucket.get("runs", 0) or 0) + 1
    if not record.get("success", True):
        bucket["failed_runs"] = int(bucket.get("failed_runs", 0) or 0) + 1


def _add_to_instance_hourly(instance_hourly: dict[str, Any], record: dict[str, Any], epoch: Optional[float] = None) -> None:
    instance_id = str(record.get("instance_id") or "")
    if not instance_id:
        return
    buckets = instance_hourly.setdefault(instance_id, {})
    _add_to_hourly(buckets, record, epoch)


class SyncStateStore:
    def __init__(self, plugin: Any, *, logger: Any = None) -> None:
        self._plugin = plugin
        self._logger = logger
        self._lock = threading.RLock()
        self._state: dict[str, Any] = {
            "cursors": {}, "runs": [], "next_due": {}, "hourly": {},
            "instance_hourly": {}, "snapshot_meta": {},
        }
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
        raw_hourly = raw.get("hourly") if isinstance(raw.get("hourly"), dict) else {}
        raw_instance_hourly = raw.get("instance_hourly") if isinstance(raw.get("instance_hourly"), dict) else {}
        snapshot_meta = raw.get("snapshot_meta") if isinstance(raw.get("snapshot_meta"), dict) else {}
        hourly = copy.deepcopy(raw_hourly)
        instance_hourly = copy.deepcopy(raw_instance_hourly)
        kept_runs = [copy.deepcopy(item) for item in runs if isinstance(item, dict)][-RUN_LIMIT:]
        if not hourly:
            # 旧状态升级：先用仍在运行记录中的最近 50 条回填小时统计。
            for item in kept_runs:
                _add_to_hourly(hourly, item, _run_epoch(item))
        if not instance_hourly:
            for item in kept_runs:
                _add_to_instance_hourly(instance_hourly, item, _run_epoch(item))
        self._state = {
            "cursors": copy.deepcopy(cursors),
            "runs": kept_runs,
            "next_due": copy.deepcopy(next_due),
            "hourly": hourly,
            "instance_hourly": instance_hourly,
            "snapshot_meta": copy.deepcopy(snapshot_meta),
        }
        self._prune_hourly()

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

    @staticmethod
    def _prune_buckets(buckets: dict[str, Any], cutoff: int) -> None:
        for key in list(buckets or {}):
            try:
                if int(key) < cutoff:
                    buckets.pop(key, None)
            except (TypeError, ValueError):
                buckets.pop(key, None)

    def _prune_hourly(self) -> None:
        cutoff = int(time.time() // 3600) - 48
        self._prune_buckets(self._state.get("hourly") or {}, cutoff)
        for buckets in (self._state.get("instance_hourly") or {}).values():
            if isinstance(buckets, dict):
                self._prune_buckets(buckets, cutoff)

    def append_run(self, record: dict[str, Any]) -> None:
        with self._lock:
            saved = copy.deepcopy(record)
            self._state["runs"].append(saved)
            if len(self._state["runs"]) > RUN_LIMIT:
                del self._state["runs"][: len(self._state["runs"]) - RUN_LIMIT]
            epoch = _run_epoch(saved)
            _add_to_hourly(self._state.setdefault("hourly", {}), saved, epoch)
            _add_to_instance_hourly(self._state.setdefault("instance_hourly", {}), saved, epoch)
            self._prune_hourly()
            self._save()

    def snapshot_meta(self, instance_id: str) -> dict[str, Any]:
        with self._lock:
            value = (self._state.get("snapshot_meta") or {}).get(str(instance_id))
            return copy.deepcopy(value) if isinstance(value, dict) else {}

    def set_snapshot_meta(self, instance_id: str, count: int, saved_at: Optional[float] = None) -> None:
        with self._lock:
            self._state.setdefault("snapshot_meta", {})[str(instance_id)] = {
                "count": max(0, int(count)),
                "saved_at": float(saved_at if saved_at is not None else time.time()),
            }
            self._save()

    def clear_snapshot_meta(self, instance_id: str) -> None:
        with self._lock:
            (self._state.get("snapshot_meta") or {}).pop(str(instance_id), None)
            self._save()

    def recent_stats(self, hours: int = 24, instance_id: Optional[str] = None) -> dict[str, Any]:
        """按小时聚合返回最近 N 小时的同步统计（不扫描文件、不读运行记录）。"""
        hours = max(1, int(hours))
        current_hour = int(time.time() // 3600)
        first_hour = current_hour - hours + 1
        totals: dict[str, int] = {name: 0 for name in (*STAT_FIELDS, *STAT_EXTRA_FIELDS)}
        with self._lock:
            buckets = (
                (self._state.get("instance_hourly") or {}).get(str(instance_id), {})
                if instance_id is not None
                else (self._state.get("hourly") or {})
            )
            for key, bucket in buckets.items():
                try:
                    hour = int(key)
                except (TypeError, ValueError):
                    continue
                if hour < first_hour or hour > current_hour or not isinstance(bucket, dict):
                    continue
                for name in totals:
                    try:
                        totals[name] += int(bucket.get(name, 0) or 0)
                    except (TypeError, ValueError):
                        pass
        totals["hours"] = hours
        return totals

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._state)

    def last_run(self, instance_id: str) -> Any:
        with self._lock:
            for item in reversed(self._state["runs"]):
                if item.get("instance_id") == instance_id:
                    return copy.deepcopy(item)
        return None
