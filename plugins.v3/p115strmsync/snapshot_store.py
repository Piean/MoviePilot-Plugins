"""云盘文件快照：借鉴 MP app.monitor.snapshot.SnapshotStore 的增量比较思路。"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Optional


def snapshot_from_items(items: list[Any]) -> dict[str, dict[str, Any]]:
    """把云端 FileItem 列表规约为 path -> {size, modify_time, fileid, type}。"""
    result: dict[str, dict[str, Any]] = {}
    for item in items:
        if isinstance(item, dict):
            get = item.get
        else:
            get = lambda name, default=None, _item=item: getattr(_item, name, default)
        path = str(get("path", "") or "")
        if not path:
            continue
        file_type = str(get("type", "file") or "file")
        if file_type != "file":
            continue
        result["/" + path.lstrip("/")] = {
            "size": int(get("size", 0) or 0),
            "modify_time": get("modify_time", 0) or 0,
            "fileid": str(get("fileid", "") or ""),
            "type": "file",
        }
    return result


def compare_snapshots(old: Any, new: Any) -> dict[str, list[str]]:
    """MP 同款比较：新增、修改（大小 / 修改时间 / 替换 fileid），不处理删除。"""
    old_snapshot = old if isinstance(old, dict) else {}
    new_snapshot = new if isinstance(new, dict) else {}
    added = sorted(set(new_snapshot) - set(old_snapshot))
    modified: list[str] = []
    for path in sorted(set(old_snapshot) & set(new_snapshot)):
        old_info = old_snapshot[path] if isinstance(old_snapshot[path], dict) else {}
        new_info = new_snapshot[path] if isinstance(new_snapshot[path], dict) else {}
        old_size = old_info.get("size", 0)
        new_size = new_info.get("size", 0)
        old_time = old_info.get("modify_time", 0) or 0
        new_time = new_info.get("modify_time", 0) or 0
        old_id = old_info.get("fileid")
        new_id = new_info.get("fileid")
        if (
            old_size != new_size
            or (old_time and new_time and old_time != new_time)
            or (old_id and new_id and old_id != new_id)
        ):
            modified.append(path)
    return {"added": added, "modified": modified}


class SnapshotStore:
    """每个同步实例一份 JSON 快照；放插件数据目录，避免塞进运行记录。"""

    def __init__(self, plugin: Any, *, base: Optional[Path] = None, logger: Any = None) -> None:
        self._plugin = plugin
        self._logger = logger
        if base is None:
            try:
                data_path = Path(plugin.get_data_path())
            except Exception:
                data_path = Path(tempfile.gettempdir()) / "p115strmsync"
            base = data_path / "snapshots"
        self._base = Path(base)
        self._base.mkdir(parents=True, exist_ok=True)

    def _path(self, instance_id: str) -> Path:
        digest = hashlib.sha256(str(instance_id).encode("utf-8")).hexdigest()[:32]
        return self._base / f"{digest}.json"

    def load(self, instance_id: str) -> Optional[dict[str, Any]]:
        path = self._path(instance_id)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            snapshot = data.get("snapshot") if isinstance(data, dict) else data
            return snapshot if isinstance(snapshot, dict) else None
        except Exception as exc:
            if self._logger is not None:
                try:
                    self._logger.warning(f"P115StrmSync 读取快照失败：{exc}")
                except Exception:
                    pass
            return None

    def save(self, instance_id: str, snapshot: dict[str, Any]) -> bool:
        path = self._path(instance_id)
        try:
            payload = json.dumps({"snapshot": snapshot}, ensure_ascii=False, separators=(",", ":"))
            fd, temp_name = tempfile.mkstemp(prefix=".snapshot-", dir=str(self._base))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(payload)
                os.replace(temp_name, path)
            finally:
                try:
                    if os.path.exists(temp_name):
                        os.unlink(temp_name)
                except OSError:
                    pass
            return True
        except Exception as exc:
            if self._logger is not None:
                try:
                    self._logger.warning(f"P115StrmSync 保存快照失败：{exc}")
                except Exception:
                    pass
            return False

    def clear(self, instance_id: str) -> None:
        try:
            self._path(instance_id).unlink(missing_ok=True)
        except OSError:
            pass
