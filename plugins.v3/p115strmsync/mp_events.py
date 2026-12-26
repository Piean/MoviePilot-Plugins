"""从 MP TransferComplete 事件中提取目标函数（纯函数，便于测试）。"""
from __future__ import annotations

import posixpath
from typing import Any


def _get(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if hasattr(value, "model_dump"):
        try:
            data = value.model_dump()
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    if hasattr(value, "__dict__"):
        try:
            return dict(vars(value))
        except Exception:
            pass
    return {}


def _norm_path(path: Any) -> str:
    text = str(path or "").replace("\\", "/").strip()
    if not text:
        return ""
    if not text.startswith("/"):
        text = "/" + text
    return posixpath.normpath(text)


def extract_transfer_targets(event_data: Any) -> dict[str, Any]:
    """返回 {success, storage, paths}。只解析事件，不执行任何 IO。"""
    data = _as_dict(event_data)
    transfer = _as_dict(data.get("transferinfo") or data.get("transfer_info") or data.get("transfer") or {})
    if not transfer:
        return {"success": False, "storage": "", "paths": []}
    if transfer.get("success") is False:
        return {"success": False, "storage": "", "paths": []}

    target_item = _as_dict(transfer.get("target_item") or {})
    target_dir = _as_dict(transfer.get("target_diritem") or {})
    storage = str(target_item.get("storage") or target_dir.get("storage") or "")
    dir_path = _norm_path(target_dir.get("path") or "")
    item_path = _norm_path(target_item.get("path") or "")
    item_name = str(target_item.get("name") or "")
    item_type = str(target_item.get("type") or "")
    if not item_name and item_path:
        item_name = posixpath.basename(item_path)

    paths: list[str] = []
    if item_path:
        paths.append(item_path)
    if dir_path and item_name:
        paths.append(_norm_path(posixpath.join(dir_path, item_name)))
    for value in transfer.get("file_list_new") or []:
        if isinstance(value, str) and value.strip():
            paths.append(_norm_path(value))

    # 目录事件本身没有 item_name 时才退回 target_diritem.path。
    if item_type == "dir" and not item_name and dir_path:
        paths.append(dir_path)

    # 去重但保持顺序
    deduped = list(dict.fromkeys(path for path in paths if path))
    # 事件实际落入的整理目录：优先 target_diritem.path；否则取目标文件父目录。
    if not dir_path:
        if item_path:
            dir_path = _norm_path(posixpath.dirname(item_path.rstrip("/")) or "/")
        elif deduped:
            dir_path = _norm_path(posixpath.dirname(deduped[0].rstrip("/")) or "/")
    return {"success": bool(deduped or dir_path), "storage": storage, "paths": deduped, "dir_path": dir_path}
