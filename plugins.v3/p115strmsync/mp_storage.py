"""
MoviePilot 存储适配层。

本模块只调用宿主 StorageHelper / StorageChain（MP 设置 → 存储里的 115 实例），
不读取、不保存任何 115 Cookie。
"""
from __future__ import annotations

import posixpath
import time
from pathlib import Path
from typing import Any, Optional


class StorageError(RuntimeError):
    pass


def list_storage_instances() -> list[dict[str, Any]]:
    """列出 MP 存储设置里的 115 实例（不返回连接凭据）。"""
    try:
        from app.application.storage import StorageHelper
        confs = StorageHelper.get_storagies()
    except Exception:
        return []
    result: list[dict[str, Any]] = []
    for conf in confs or []:
        type_name = str(getattr(conf, "type", "") or "")
        name = str(getattr(conf, "name", "") or "")
        if "115" not in type_name and "115" not in name:
            continue
        result.append(
            {
                "id": str(getattr(conf, "id", "") or type_name),
                "type": type_name,
                "name": name or type_name,
            }
        )
    return result


class MPStorageAdapter:
    """把同步引擎的存储操作映射到 MP StorageChain。"""

    def __init__(self, storage_id: str = "") -> None:
        self.storage_id = storage_id.strip()

    def resolve_storage_id(self) -> str:
        from app.application.storage import StorageHelper

        helper = StorageHelper()
        if self.storage_id:
            conf = helper.get_storage(self.storage_id)
            if conf is not None:
                return str(getattr(conf, "id", "") or self.storage_id)
            # 允许用户填写旧类型别名，但只有它确实是 115 类型时才接受
            if "115" in self.storage_id:
                return self.storage_id
            raise StorageError(f"未找到 MP 存储实例：{self.storage_id}")
        storages = list_storage_instances()
        if not storages:
            raise StorageError("MP 设置 → 存储 中没有可用的 115 存储实例，请先添加并授权内置 u115 存储")
        if len(storages) > 1:
            # 未指定时选择第一个 u115 类型实例；UI 可明确选择
            preferred = next((item for item in storages if item.get("type") == "u115"), storages[0])
            return preferred["id"]
        return storages[0]["id"]

    def _chain(self):
        from app.chain.storage import StorageChain

        return StorageChain()

    @staticmethod
    def _file_item(storage: str, path: str, item_type: str, name: str = ""):
        from app.schemas.file import FileItem

        return FileItem(
            storage=storage,
            path=path,
            type=item_type,
            name=name or posixpath.basename(path.rstrip("/")) or path,
        )

    def get_cloud_item(self, storage_id: str, path: str) -> Any:
        """严格查询 115 文件；None 表示明确不存在。"""
        chain = self._chain()
        return chain.get_file_item_strict(storage=storage_id, path=Path(path))

    @staticmethod
    def _root_norm(path: str) -> str:
        return "/" + str(path or "/").strip().strip("/")

    def _require_dir(self, storage_id: str, root_path: str) -> Any:
        """严格确认根目录存在且是目录；避免不存在时 list 返回空被误当成“没有新文件”。"""
        norm = self._root_norm(root_path)
        if norm == "/":
            # MP 内置 u115 的 get_info(path="/") 会返回无法确认文件状态；
            # 但它的 list 对根目录使用 cid=0，可以直接列举，不能拿 get_item 当入口。
            return self._file_item(storage_id, "/", "dir", "/")
        item = self.get_cloud_item(storage_id, norm)
        if item is None:
            raise StorageError(f"115 来源目录不存在：{root_path}")
        if str(getattr(item, "type", "")) != "dir":
            raise StorageError(f"115 来源路径不是目录：{root_path}")
        return item

    def list_cloud_files(self, storage_id: str, root_path: str, recursive: bool = True) -> list[Any]:
        self._require_dir(storage_id, root_path)
        chain = self._chain()
        root = self._file_item(storage_id, root_path, "dir")
        items = chain.list_files(root, recursion=recursive)
        if items is None:
            raise StorageError(f"无法读取 115 目录：{root_path}")
        if recursive:
            return [item for item in items if getattr(item, "type", None) == "file"]
        return list(items)

    def list_cloud_children(self, storage_id: str, root_path: str) -> list[Any]:
        return self.list_cloud_files(storage_id, root_path, recursive=False)

    def snapshot_cloud_files(
        self,
        storage_id: str,
        root_path: str,
        previous_snapshot: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """MP 远程目录监控同款快照；传入 previous_snapshot 可复用已确认的子树。"""
        self._require_dir(storage_id, root_path)
        chain = self._chain()
        try:
            result = chain.snapshot_storage(
                storage=storage_id,
                path=Path(root_path),
                last_snapshot_time=None,
                max_depth=64,
                previous_snapshot=previous_snapshot,
            )
        except Exception as exc:
            raise StorageError(f"115 目录快照失败：{root_path} - {exc}") from exc
        if result is None:
            raise StorageError(f"115 目录快照失败（状态无法确认）：{root_path}")
        if not isinstance(result, dict):
            raise StorageError(f"115 目录快照格式异常：{root_path}")
        return result

    def upload_file(self, storage_id: str, target_dir_path: str, local_path: Path, new_name: str) -> Any:
        chain = self._chain()
        folder = chain.get_folder(storage_id, Path(target_dir_path))
        if folder is None:
            raise StorageError(f"无法创建/获取 115 目标目录：{target_dir_path}")
        uploaded = chain.upload_file(folder, Path(local_path), new_name)
        if uploaded is None:
            raise StorageError(f"115 上传失败：{local_path.name} → {target_dir_path}")
        return uploaded

    def download_to_temp(self, item: Any, temp_dir: Path) -> Optional[Path]:
        """由宿主存储实现把云端文件下载到临时目录，返回实际落盘路径。"""
        chain = self._chain()
        result = chain.download_file(item, temp_dir)
        return Path(result) if result else None

    @staticmethod
    def ensure_u115_token(storage_id: str, retries: int = 2) -> bool:
        """提前触发 MP 内置 u115 的 OAuth 令牌刷新，缓解偶发刷新失败导致的“请先扫码登录”。"""
        try:
            from app.modules.filemanager.storages.u115 import U115Pan

            pan = U115Pan.get_existing_instance(storage_id)
            if pan is None:
                pan = U115Pan(storage_id)
            for attempt in range(retries + 1):
                if pan.access_token:
                    return True
                if attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
            return False
        except Exception:
            return False

    def get_stream_url_by_pickcode(
        self,
        storage_id: str,
        pickcode: str,
        user_agent: str = "",
    ) -> Optional[tuple[str, dict[str, str]]]:
        """通过内置 u115 OpenAPI 获取直链。

        115 /open/ufile/downurl 返回的 CDN 签名与请求时的 User-Agent 绑定。
        传入客户端 UA 时，用同一 UA 请求 downurl，保证播放器 302 后访问 CDN 不报
        invalid signature；不传 UA 时沿用宿主默认 UA。全程不保存/解析 Cookie。
        """
        if user_agent:
            try:
                from app.modules.filemanager.storages.u115 import U115Pan

                pan = U115Pan(storage_id) if storage_id else U115Pan()
                # 确保 OAuth Authorization 已写入会话头；再复制会话头并只替换 UA，
                # 避免 RequestUtils.request 的 headers 覆盖掉 Authorization。
                if not pan.access_token:
                    return None
                headers = dict(getattr(getattr(pan, "_request_utils", None), "_headers", None) or {})
                headers["User-Agent"] = user_agent
                download_info = pan._request_api(
                    "POST", "/open/ufile/downurl", "data",
                    data={"pick_code": pickcode},
                    headers=headers,
                )
                if isinstance(download_info, dict) and download_info:
                    url = list(download_info.values())[0].get("url", {}).get("url")
                    if url:
                        return str(url), {"User-Agent": user_agent}
            except Exception:
                return None
        chain = self._chain()
        # u115 get_stream_url 只依赖 pickcode；path 必须非空。
        item = self._file_item(storage_id, f"/{pickcode}", "file", pickcode)
        try:
            item.pickcode = pickcode
        except Exception:
            pass
        try:
            return chain.get_file_stream_url(item)
        except Exception:
            return None

    def safe_download_into(self, item: Any, target: Path, *, expected_size: Optional[int]) -> None:
        """
        下载云端文件到目标路径：先落到同目录临时文件夹，校验后原子替换。
        """
        import os
        import shutil
        import tempfile

        target.parent.mkdir(parents=True, exist_ok=True)
        temp_dir = Path(tempfile.mkdtemp(prefix=".p115strm-", dir=str(target.parent)))
        try:
            downloaded = self.download_to_temp(item, temp_dir)
            if downloaded is None or not downloaded.is_file():
                raise StorageError(f"下载失败：{getattr(item, 'name', '')}")
            resolved = downloaded.resolve()
            if not resolved.is_relative_to(temp_dir.resolve()):
                raise StorageError("下载结果不在临时目录内")
            if expected_size is not None and resolved.stat().st_size != expected_size:
                raise StorageError(f"下载大小不一致：{getattr(item, 'name', '')}")
            os.replace(resolved, target)
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
