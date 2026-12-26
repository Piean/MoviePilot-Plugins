"""
统一同步引擎（纯 Python，依赖仅通过 adapter 注入）。

方向：
  cloud_to_local：115 文件 → 本地 STRM；可选下载同目录附属文件；可选触发刮削。
  local_to_cloud：本地媒体 → 115 上传（宿主负责 SHA1 秒传/上传）→ 本地生成 STRM。
"""
from __future__ import annotations

import os
import posixpath
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from types import SimpleNamespace
from pathlib import Path, PurePosixPath
from typing import Any, Optional

from .config import (
    BLURAY_LARGEST_M2TS,
    BLURAY_SKIP,
    DIRECTION_CLOUD_TO_LOCAL,
    DIRECTION_LOCAL_TO_CLOUD,
    PluginConfig,
    SyncInstance,
)
from .snapshot_store import snapshot_from_items
from .strm_format import (
    build_strm_filename,
    build_strm_url,
    classify_file,
    is_temp_cloud_path,
    is_temp_local_name,
)

MP_TARGET_AGE_GRACE_SECONDS = 600
LOCAL_STABILITY_SECONDS = 2.0
UPLOAD_VERIFY_ATTEMPTS = 5
UPLOAD_VERIFY_INTERVAL = 1.0


def _get(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def _iso_now(now: float) -> str:
    # 先构造 aware UTC 再转本地时区，避免 Windows 上小时间戳 astimezone() 抛 OSError
    return datetime.fromtimestamp(now, tz=timezone.utc).astimezone().isoformat(timespec="seconds")


def _bdmv_disc_root(path: str) -> Optional[str]:
    """返回 BDMV/STREAM/*.m2ts 所属的原盘根目录（BDMV 的父目录）。"""
    norm = _norm_cloud(path)
    marker = "/BDMV/STREAM/"
    index = norm.find(marker)
    if index < 0:
        return None
    return norm[:index] or "/"


def _is_bluray_path(path: str) -> bool:
    """判断是否蓝光原盘分片或 ISO 镜像。"""
    norm = _norm_cloud(path)
    return _bdmv_disc_root(norm) is not None or norm.lower().endswith(".iso")


def _apply_bluray_policy(
    items: list[Any],
    mode: str,
    log: Any = None,
) -> list[Any]:
    """按蓝光策略过滤/归并 115 文件列表。"""
    if mode not in {BLURAY_SKIP, BLURAY_LARGEST_M2TS}:
        return items
    if mode == BLURAY_SKIP:
        kept = [item for item in items if not _is_bluray_path(_norm_cloud(_get(item, "path", "")))]
        dropped = len(items) - len(kept)
        if dropped and log is not None:
            log("info", f"P115StrmSync 已跳过 {dropped} 个蓝光原盘/ISO 文件（STRM 无法表达多分片结构）")
        return kept

    # largest_m2ts：每个原盘目录只取最大的 m2ts 分片生成一个 STRM（实验性）
    groups: dict[str, list[Any]] = {}
    for item in items:
        path = _norm_cloud(_get(item, "path", ""))
        disc = _bdmv_disc_root(path)
        if disc is not None and path.lower().endswith(".m2ts"):
            groups.setdefault(disc, []).append(item)
    if not groups:
        return items
    representatives: list[Any] = []
    for disc, group in groups.items():
        chosen = max(group, key=lambda entry: int(_get(entry, "size", 0) or 0))
        disc_name = posixpath.basename(disc) or "bluray"
        virtual_path = (disc.rstrip("/") + ".m2ts") if disc != "/" else "/bluray.m2ts"
        representatives.append(
            SimpleNamespace(
                path=virtual_path,
                name=f"{disc_name}.m2ts",
                type="file",
                size=_get(chosen, "size", 0),
                modify_time=_get(chosen, "modify_time", None),
                pickcode=_get(chosen, "pickcode", ""),
                fileid=_get(chosen, "fileid", ""),
            )
        )
    if log is not None:
        log("warning", "P115StrmSync 蓝光实验模式：每个原盘仅生成指向最大 m2ts 分片的 STRM，无菜单/章节/多音轨")
    kept = [
        item for item in items
        if _bdmv_disc_root(_norm_cloud(_get(item, "path", ""))) is None
    ]
    return kept + representatives


def _norm_cloud(path: str) -> str:
    text = str(path or "").replace("\\", "/")
    if not text:
        return ""
    if not text.startswith("/"):
        text = "/" + text
    return posixpath.normpath(text)


def _is_under(root: str, path: str) -> bool:
    root_norm = _norm_cloud(root)
    path_norm = _norm_cloud(path)
    return path_norm == root_norm or path_norm.startswith(root_norm.rstrip("/") + "/")


def _relative_cloud(root: str, path: str) -> Optional[str]:
    if not _is_under(root, path):
        return None
    rel = posixpath.relpath(_norm_cloud(path), _norm_cloud(root))
    if rel in {".", ".."} or rel.startswith("../"):
        return None
    return rel


def _safe_local_path(local_root: str, relative: str | Path) -> Path:
    root = Path(local_root).expanduser().resolve()
    target = (root / Path(*PurePosixPath(str(relative).replace("\\", "/")).parts)).resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"本地目标路径越界：{relative}")
    return target


def _atomic_write_text(path: Path, content: str) -> bool:
    """原子写文本；内容相同返回 False，不触碰文件。"""
    if path.is_symlink():
        raise ValueError(f"拒绝覆盖符号链接：{path}")
    if path.exists():
        if not path.is_file():
            raise ValueError(f"目标不是文件：{path}")
        try:
            if path.read_text(encoding="utf-8") == content:
                return False
        except Exception:
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".p115strm-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
        return True
    finally:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except OSError:
            pass


def _blacklisted(name: str, blacklist: tuple[str, ...]) -> bool:
    lower = name.lower()
    return any(keyword and keyword.lower() in lower for keyword in blacklist)


def _sidecar_extension_set(config: PluginConfig) -> set[str]:
    """本地保留但非 strm 的类型（附件）；strm 是固定生成的目标类型。"""
    return {ext for ext in config.local_extensions if ext != "strm"}


def _local_media_candidates(
    root: Path,
    *,
    media_ext: set[str],
    blocked_ext: set[str],
    blacklist: tuple[str, ...],
    min_size: int,
) -> dict[Path, tuple[int, int]]:
    result: dict[Path, tuple[int, int]] = {}
    if not root.is_dir():
        raise ValueError(f"本地来源目录不存在或不是目录：{root}")
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(
            name for name in dirnames
            if not name.startswith(".") and name.lower() not in {"@eadir", "#recycle"}
        )
        for name in filenames:
            if is_temp_local_name(name):
                continue
            path = Path(dirpath) / name
            if path.is_symlink() or not path.is_file():
                continue
            if name.lower().endswith(".strm"):
                continue
            if Path(name).suffix.lower().lstrip(".") in blocked_ext:
                continue
            if classify_file(name, media_ext=media_ext, sidecar_ext=set()) != "media":
                continue
            if _blacklisted(name, blacklist):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            if min_size and stat.st_size < min_size:
                continue
            result[path] = (stat.st_size, stat.st_mtime_ns)
    return result


@dataclass
class SyncRunResult:
    instance_id: str = ""
    instance_name: str = ""
    direction: str = ""
    trigger: str = "scheduled"
    success: bool = False
    started_at: str = ""
    finished_at: str = ""
    duration_ms: int = 0
    cursor_before: int = 0
    cursor_after: int = 0
    scanned: int = 0
    media_written: int = 0
    media_unchanged: int = 0
    sidecar_written: int = 0
    sidecar_unchanged: int = 0
    uploaded: int = 0
    upload_unchanged: int = 0
    skipped: int = 0
    failed: int = 0
    cursor_skipped: int = 0
    age_deferred: int = 0
    scrape_triggered: int = 0
    scrape_failed: int = 0
    failures: list[dict[str, str]] = field(default_factory=list)
    deferred: list[str] = field(default_factory=list)
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SyncEngine:
    def __init__(
        self,
        config: PluginConfig,
        adapter: Any,
        *,
        logger: Any = None,
        now: Any = None,
        sleep: Any = None,
        scrape_callback: Any = None,
        base_url: str = "",
        stability_seconds: float = LOCAL_STABILITY_SECONDS,
        mp_target_grace_seconds: int = MP_TARGET_AGE_GRACE_SECONDS,
        upload_verify_attempts: int = UPLOAD_VERIFY_ATTEMPTS,
        upload_verify_interval: float = UPLOAD_VERIFY_INTERVAL,
    ) -> None:
        self._config = config
        self._adapter = adapter
        self._logger = logger
        self._now = now or time.time
        self._sleep = sleep or time.sleep
        self._scrape_callback = scrape_callback
        self._base_url = (base_url or "").rstrip("/")
        self._stability_seconds = float(stability_seconds)
        self._mp_grace = int(mp_target_grace_seconds)
        self._verify_attempts = max(1, int(upload_verify_attempts))
        self._verify_interval = float(upload_verify_interval)

    def _log(self, level: str, message: str) -> None:
        if self._logger is None:
            return
        try:
            getattr(self._logger, level, self._logger.info)(message)
        except Exception:
            pass

    def _add_failure(self, result: SyncRunResult, path: str, reason: str) -> None:
        result.failed += 1
        if len(result.failures) < 20:
            result.failures.append({"path": path, "error": str(reason)[:500]})
        self._log("warning", f"P115StrmSync 同步失败 [{path}]：{reason}")

    def _scrape(self, result: SyncRunResult, *, storage: str, path: str, name: str, extension: str) -> None:
        if not self._config.scrape_enabled:
            return
        if self._scrape_callback is None:
            return
        try:
            self._scrape_callback(
                storage=storage,
                path=path,
                name=name,
                extension=extension,
            )
            result.scrape_triggered += 1
        except Exception as exc:  # 刮削失败不影响文件同步，但记录到运行摘要
            result.scrape_failed += 1
            self._log("warning", f"P115StrmSync 触发 MP 刮削失败 [{path}]：{exc}")

    def run_instance(
        self,
        instance: SyncInstance,
        *,
        storage_id: str,
        cursor: int,
        trigger: str = "scheduled",
        only_paths: Optional[list[str]] = None,
        bypass_cursor: bool = False,
        bypass_age_guard: bool = False,
        update_cursor: bool = True,
    ) -> SyncRunResult:
        started = float(self._now())
        result = SyncRunResult(
            instance_id=instance.id,
            instance_name=instance.name,
            direction=instance.direction,
            trigger=trigger,
            started_at=_iso_now(started),
            cursor_before=int(cursor),
            cursor_after=int(cursor),
        )
        try:
            if instance.direction == DIRECTION_CLOUD_TO_LOCAL:
                self._run_cloud_to_local(
                    instance,
                    result,
                    storage_id=storage_id,
                    cursor=int(cursor),
                    started=started,
                    only_paths=only_paths,
                    bypass_cursor=bypass_cursor,
                    bypass_age_guard=bypass_age_guard,
                )
            elif instance.direction == DIRECTION_LOCAL_TO_CLOUD:
                self._run_local_to_cloud(instance, result, storage_id=storage_id, started=started)
            else:
                raise ValueError(f"不支持的同步方向：{instance.direction}")
        except Exception as exc:  # 致命错误：本轮失败，调用方不推进游标
            result.error = str(exc)[:1000]
            self._log("error", f"P115StrmSync {instance.name} 同步异常：{exc}")
        finished = float(self._now())
        result.finished_at = _iso_now(finished)
        result.duration_ms = max(0, int((finished - started) * 1000))
        result.success = bool(not result.error and result.failed == 0)
        if result.success and instance.direction == DIRECTION_CLOUD_TO_LOCAL and update_cursor:
            run_start = int(started)
            # 对 MP整理目标目录，游标保留安全回看窗口：本次因“太新”跳过的文件下一轮还能补到。
            result.cursor_after = (
                max(0, run_start - self._mp_grace) if instance.mp_target else run_start
            )
        return result

    # ------------------------------------------------------------------ cloud -> local
    def _collect_cloud_candidates(
        self, instance: SyncInstance, storage_id: str, only_paths: Optional[list[str]]
    ) -> tuple[list[Any], int]:
        root = instance.source_path
        if only_paths:
            collected: dict[str, Any] = {}
            for raw in only_paths:
                path = _norm_cloud(raw)
                if not _is_under(root, path):
                    continue
                item = self._adapter.get_cloud_item(storage_id, path)
                if item is None:
                    continue
                if _get(item, "type") == "dir":
                    files = self._adapter.list_cloud_files(storage_id, path, recursive=True)
                    for file_item in files:
                        collected[_norm_cloud(_get(file_item, "path", ""))] = file_item
                else:
                    collected[path] = item
                    # MP 成功事件通常只给主媒体目标路径；同目录附件只有目录列举才能看到。
                    # 因此事件路径是文件时补列直接兄弟项（只接受源目录内文件）。
                    parent = posixpath.dirname(path)
                    if parent and _is_under(root, parent):
                        siblings = self._adapter.list_cloud_files(storage_id, parent, recursive=False)
                        for file_item in siblings or []:
                            if _get(file_item, "type") != "file":
                                continue
                            sib_path = _norm_cloud(_get(file_item, "path", ""))
                            if _is_under(root, sib_path):
                                collected[sib_path] = file_item
            return list(collected.values()), len(collected)
        files = self._adapter.list_cloud_files(storage_id, root, recursive=True)
        return list(files), len(files)

    def _run_cloud_to_local(
        self,
        instance: SyncInstance,
        result: SyncRunResult,
        *,
        storage_id: str,
        cursor: int,
        started: float,
        only_paths: Optional[list[str]],
        bypass_cursor: bool = False,
        bypass_age_guard: bool = False,
    ) -> None:
        cfg = self._config
        media_ext = set(cfg.cloud_extensions)
        sidecar_ext = _sidecar_extension_set(cfg)
        candidates, scanned = self._collect_cloud_candidates(instance, storage_id, only_paths)
        # 蓝光/ISO 策略在统计与快照之前生效，避免无效 STRM 列入候选。
        effective = _apply_bluray_policy(candidates, cfg.bluray_mode, self._log)
        result.scanned = len(effective)
        if only_paths is None:
            # 完整候选集快照：成功运行后由插件写盘，下一轮只处理变化路径。
            result.latest_snapshot = snapshot_from_items(effective)  # type: ignore[attr-defined]
        media_dirs = {
            posixpath.dirname(_norm_cloud(_get(item, "path", "")))
            for item in effective
            if classify_file(
                str(_get(item, "name", "") or posixpath.basename(_norm_cloud(_get(item, "path", "")))),
                media_ext=media_ext,
                sidecar_ext=set(),
            ) == "media"
        }
        for item in candidates:
            disc = _bdmv_disc_root(_norm_cloud(_get(item, "path", "")))
            if disc is not None:
                media_dirs.add(disc)
        if not effective and result.scanned == 0:
            return
        paths = sorted(
            (item for item in effective if _norm_cloud(_get(item, "path", ""))),
            key=lambda item: _norm_cloud(_get(item, "path", "")),
        )
        media_to_scrape: list[tuple[str, str, str, str]] = []

        for item in paths:
            cloud_path = _norm_cloud(_get(item, "path", ""))
            relative = _relative_cloud(instance.source_path, cloud_path)
            name = str(_get(item, "name", "") or posixpath.basename(cloud_path))
            if not relative or is_temp_cloud_path(cloud_path) or is_temp_local_name(name):
                result.skipped += 1
                continue
            file_type = classify_file(name, media_ext=media_ext, sidecar_ext=sidecar_ext)
            if not file_type:
                continue
            utime = _get(item, "modify_time")
            try:
                utime_int = int(utime) if utime is not None else None
            except (TypeError, ValueError):
                utime_int = None
            age = started - float(utime_int) if utime_int is not None else float("inf")

            # 对 MP整理目标目录：非事件/非手动时，过新的文件要留给事件确认，历史文件用年龄兜底。
            if instance.mp_target and not bypass_age_guard and age < self._mp_grace:
                result.skipped += 1
                result.age_deferred += 1
                if len(result.deferred) < 10000:
                    result.deferred.append(cloud_path)
                continue
            if not bypass_cursor and cursor > 0 and (utime_int is None or utime_int < cursor):
                result.skipped += 1
                result.cursor_skipped += 1
                continue

            try:
                if file_type == "media":
                    self._sync_cloud_media(
                        instance,
                        item,
                        storage_id=storage_id,
                        relative=relative,
                        result=result,
                        scrape_targets=media_to_scrape,
                    )
                else:
                    if posixpath.dirname(cloud_path) not in media_dirs:
                        result.skipped += 1
                        continue
                    self._sync_cloud_sidecar(
                        instance,
                        item,
                        relative=relative,
                        result=result,
                    )
            except Exception as exc:
                self._add_failure(result, cloud_path, str(exc))

        for storage, path, name, extension in media_to_scrape:
            self._scrape(result, storage=storage, path=path, name=name, extension=extension)

    def _require_pickcode(self, item: Any, storage_id: str) -> str:
        pickcode = str(_get(item, "pickcode", "") or "").strip()
        if pickcode:
            return pickcode
        path = _get(item, "path", "")
        fresh = self._adapter.get_cloud_item(storage_id, path)
        if fresh is not None:
            pickcode = str(_get(fresh, "pickcode", "") or "").strip()
        if not pickcode:
            raise ValueError("115 文件缺少 pickcode，无法生成 STRM")
        return pickcode

    def _sync_cloud_media(
        self,
        instance: SyncInstance,
        item: Any,
        *,
        storage_id: str,
        relative: str,
        result: SyncRunResult,
        scrape_targets: list[tuple[str, str, str, str]],
    ) -> None:
        name = str(_get(item, "name", "") or posixpath.basename(relative))
        cloud_path = _norm_cloud(_get(item, "path", ""))
        pickcode = self._require_pickcode(item, storage_id)
        file_id = str(_get(item, "fileid", "") or "")
        strm_name = build_strm_filename(
            file_name=name,
            file_path=cloud_path,
            file_id=file_id,
            template_enabled=self._config.filename_template_enabled,
            filename_template=self._config.filename_template,
            filename_template_custom=self._config.filename_template_custom,
        )
        strm_path = _safe_local_path(instance.target_path, str(PurePosixPath(relative).parent / strm_name))
        url = build_strm_url(
            pickcode=pickcode,
            file_name=name,
            file_path=cloud_path,
            file_id=file_id,
            base_url=self._base_url,
            url_format=self._config.url_format,
            url_encode=self._config.url_encode,
            url_template_enabled=self._config.url_template_enabled,
            url_template=self._config.url_template,
            url_template_custom=self._config.url_template_custom,
        )
        if not url or (not self._base_url and not self._config.url_template_enabled):
            raise ValueError("STRM URL 为空（请检查 URL 模板或 MoviePilot 访问地址配置）")
        try:
            changed = _atomic_write_text(strm_path, url)
        except Exception as exc:
            raise ValueError(f"写 STRM 失败：{exc}") from exc
        if changed:
            result.media_written += 1
            self._log("info", f"P115StrmSync 已生成 STRM：{strm_path}")
            scrape_targets.append(("local", strm_path.as_posix(), strm_path.name, "strm"))
        else:
            result.media_unchanged += 1

    def _sync_cloud_sidecar(
        self,
        instance: SyncInstance,
        item: Any,
        *,
        relative: str,
        result: SyncRunResult,
    ) -> None:
        local_target = _safe_local_path(instance.target_path, relative)
        size = _get(item, "size")
        try:
            size_int = int(size) if size is not None else None
        except (TypeError, ValueError):
            size_int = None
        if local_target.is_file() and size_int is not None and local_target.stat().st_size == size_int:
            result.sidecar_unchanged += 1
            return
        self._adapter.safe_download_into(item, local_target, expected_size=size_int)
        result.sidecar_written += 1
        self._log("info", f"P115StrmSync 已下载附属文件：{local_target}")

    # ------------------------------------------------------------------ local -> cloud
    def _run_local_to_cloud(
        self,
        instance: SyncInstance,
        result: SyncRunResult,
        *,
        storage_id: str,
        started: float,
    ) -> None:
        cfg = self._config
        root = Path(instance.source_path).expanduser().resolve()
        media_ext = set(cfg.cloud_extensions)
        candidates = _local_media_candidates(
            root,
            media_ext=media_ext,
            blocked_ext=set(cfg.local_extensions),
            blacklist=cfg.blacklist,
            min_size=cfg.min_file_size,
        )
        if cfg.bluray_mode == BLURAY_SKIP:
            candidates = {
                path: sig for path, sig in candidates.items()
                if not _is_bluray_path(path.as_posix())
            }
        result.scanned = len(candidates)
        if not candidates:
            return

        # 一次观察 + 等待 + 二次观察，避免把正在写入的本地文件上传。
        if self._stability_seconds > 0:
            self._sleep(self._stability_seconds)
        stable: list[tuple[Path, int]] = []
        for path, signature in candidates.items():
            try:
                stat = path.stat()
            except OSError:
                result.skipped += 1
                continue
            if (stat.st_size, stat.st_mtime_ns) != signature:
                result.skipped += 1
                continue
            stable.append((path, stat.st_size))
        stable.sort(key=lambda pair: pair[0].as_posix())

        for local_path, local_size in stable:
            try:
                self._sync_local_media(
                    instance,
                    local_path,
                    local_size=local_size,
                    root=root,
                    storage_id=storage_id,
                    result=result,
                )
            except Exception as exc:
                self._add_failure(result, local_path.as_posix(), str(exc))

    def _upload_verify(self, storage_id: str, target_path: str, expected_size: int) -> Any:
        last = None
        for attempt in range(self._verify_attempts):
            current = self._adapter.get_cloud_item(storage_id, target_path)
            last = current
            if current is not None and _get(current, "type") == "file":
                size = _get(current, "size")
                if size is not None and int(size) != expected_size:
                    raise ValueError(
                        f"115 目标已存在但大小不一致（期望 {expected_size}，实际 {size}）：{target_path}"
                    )
                if size is None or int(size) == expected_size:
                    return current
            if attempt + 1 < self._verify_attempts:
                self._sleep(self._verify_interval)
        raise ValueError(f"上传后未确认目标文件：{target_path}（{last!r}）")

    def _sync_local_media(
        self,
        instance: SyncInstance,
        local_path: Path,
        *,
        local_size: int,
        root: Path,
        storage_id: str,
        result: SyncRunResult,
    ) -> None:
        cfg = self._config
        relative = local_path.relative_to(root).as_posix()
        target_path = posixpath.join(instance.target_path, relative)
        target_path = _norm_cloud(target_path)
        target_dir = posixpath.dirname(target_path) or "/"
        name = local_path.name

        existing = self._adapter.get_cloud_item(storage_id, target_path)
        uploaded = False
        if existing is not None:
            if _get(existing, "type") != "file":
                raise ValueError(f"115 目标路径已存在但不是文件：{target_path}")
            remote_size = _get(existing, "size")
            if remote_size is None or int(remote_size) != int(local_size):
                raise ValueError(
                    f"115 目标已存在但大小不一致（本地 {local_size}，云端 {remote_size}）：{target_path}"
                )
            remote_item = existing
            result.upload_unchanged += 1
        else:
            self._adapter.upload_file(storage_id, target_dir, local_path, name)
            remote_item = self._upload_verify(storage_id, target_path, int(local_size))
            uploaded = True
            result.uploaded += 1
            self._log("info", f"P115StrmSync 已上传：{local_path} → {target_path}")

        file_id = str(_get(remote_item, "fileid", "") or "")
        pickcode = self._require_pickcode(remote_item, storage_id)
        strm_name = build_strm_filename(
            file_name=name,
            file_path=target_path,
            file_id=file_id,
            template_enabled=cfg.filename_template_enabled,
            filename_template=cfg.filename_template,
            filename_template_custom=cfg.filename_template_custom,
        )
        strm_path = local_path.parent / strm_name
        url = build_strm_url(
            pickcode=pickcode,
            file_name=name,
            file_path=target_path,
            file_id=file_id,
            base_url=self._base_url,
            url_format=cfg.url_format,
            url_encode=cfg.url_encode,
            url_template_enabled=cfg.url_template_enabled,
            url_template=cfg.url_template,
            url_template_custom=cfg.url_template_custom,
        )
        if not url or (not self._base_url and not cfg.url_template_enabled):
            raise ValueError("STRM URL 为空（请检查 URL 模板或 MoviePilot 访问地址配置）")
        changed = _atomic_write_text(strm_path, url)
        if changed:
            result.media_written += 1
        else:
            result.media_unchanged += 1

        # 只有上传已严格确认、本地 STRM 已写入成功后，才删除本地源媒体。
        try:
            local_path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise ValueError(f"本地源文件删除失败（STRM 已生成）：{exc}") from exc

        if cfg.scrape_enabled and (uploaded or changed):
            self._scrape(
                result,
                storage=storage_id,
                path=target_path,
                name=name,
                extension=local_path.suffix.lstrip("."),
            )
