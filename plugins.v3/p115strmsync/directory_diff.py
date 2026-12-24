"""同步实例的目录差异对比：只显示仅来源有 / 仅目标有。"""
from __future__ import annotations

import os
import posixpath
import unicodedata
from pathlib import Path
from typing import Any

from .config import DIRECTION_CLOUD_TO_LOCAL, DIRECTION_LOCAL_TO_CLOUD, SyncInstance


def _get(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def _key(name: str) -> str:
    return unicodedata.normalize("NFC", name).strip().rstrip("/").casefold()


def _excluded(name: str) -> bool:
    return (
        not name
        or name.startswith(".")
        or name.startswith("mp-transfer-")
        or name.lower() in {"@eadir", "#recycle"}
    )


def _local_dirs(root: str) -> list[str]:
    path = Path(root).expanduser()
    if not path.is_dir():
        raise ValueError(f"本地目录不存在：{root}")
    result: list[str] = []
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False) and not _excluded(entry.name):
                result.append(entry.name)
    return result


def _cloud_dirs(adapter: Any, storage_id: str, root: str) -> list[str]:
    items = adapter.list_cloud_children(storage_id, root)
    result: list[str] = []
    for item in items or []:
        if _get(item, "type") != "dir":
            continue
        name = str(_get(item, "name") or posixpath.basename(str(_get(item, "path", "")).rstrip("/")) or "")
        if not _excluded(name):
            result.append(name)
    return result


def compute_directory_diff(adapter: Any, storage_id: str, instance: SyncInstance) -> dict[str, Any]:
    """只比较实例来源 / 目标文件夹的下一级文件夹名，只返回差异项。"""
    if instance.direction == DIRECTION_CLOUD_TO_LOCAL:
        source = _cloud_dirs(adapter, storage_id, instance.source_path)
        target = _local_dirs(instance.target_path)
    elif instance.direction == DIRECTION_LOCAL_TO_CLOUD:
        source = _local_dirs(instance.source_path)
        target = _cloud_dirs(adapter, storage_id, instance.target_path)
    else:
        raise ValueError(f"不支持的同步方向：{instance.direction}")

    source_map = {_key(name): name for name in source if not _excluded(name)}
    target_map = {_key(name): name for name in target if not _excluded(name)}
    source_only = sorted(source_map[key] for key in source_map.keys() - target_map.keys())
    target_only = sorted(target_map[key] for key in target_map.keys() - source_map.keys())
    return {
        "success": True,
        "instance_id": instance.id,
        "source_only": source_only,
        "target_only": target_only,
    }
