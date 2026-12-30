"""
115 STRM 同步助手（P115StrmSync）— MoviePilot V3 插件。

绑定 MP 设置 → 存储里的内置 u115 实例，不保存 Cookie。
按同步实例（115→本地 / 本地→115）增量同步 STRM。
"""
from __future__ import annotations

import os
import posixpath
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

try:
    from app.sdk.plugin import _PluginBase
except ImportError:  # MoviePilot 3.0.x
    from app.plugins import _PluginBase

try:
    from app.sdk.logging import logger
except ImportError:  # 早期 3.x 兼容
    try:
        from app.core.log import logger  # type: ignore
    except ImportError:
        import logging

        logger = logging.getLogger("P115StrmSync")

try:
    from app.sdk.events import eventmanager
except ImportError:  # 测试/旧宿主
    eventmanager = None

try:
    from app.schemas.types import EventType
except ImportError:
    EventType = None

try:
    from fastapi import Request
except ImportError:  # 测试/无宿主环境
    Request = Any

from .config import (
    DIRECTION_CLOUD_TO_LOCAL,
    DIRECTION_LOCAL_TO_CLOUD,
    PluginConfig,
    SyncInstance,
    default_config_dict,
    normalize_cloud_path,
)
from .directory_diff import compute_directory_diff
from .mp_events import extract_transfer_targets
from .mp_storage import MPStorageAdapter, list_storage_instances
from .snapshot_store import SnapshotStore, compare_snapshots
from .state import SyncStateStore
from .sync_engine import SyncEngine, SyncRunResult, _is_under
from .strm_format import is_temp_local_name


def _event_register(events: Any):
    def decorator(function: Any) -> Any:
        if eventmanager is not None and EventType is not None:
            try:
                return eventmanager.register(events)(function)
            except Exception:
                logger.warning("P115StrmSync 注册 MP 整理事件失败，继续以定时同步运行")
        return function

    return decorator


def _now_iso(now: float) -> str:
    # 与 sync_engine._iso_now 一致，避免 Windows 小时间戳 astimezone() 抛 OSError
    return datetime.fromtimestamp(now, tz=timezone.utc).astimezone().isoformat(timespec="seconds")


def _local_utc_offset_seconds() -> int:
    """MP 程序所在时区相对 UTC 的秒数偏移，供前端按 MP 时区显示时间。"""
    try:
        offset = datetime.now().astimezone().utcoffset()
        return int(offset.total_seconds()) if offset is not None else 0
    except Exception:  # noqa: BLE001
        return 0


def adaptive_interval_minutes(file_count: int) -> int:
    """与 MP app.monitor.snapshot.SnapshotStore.adjust_interval 相同规则。"""
    if file_count < 100:
        return 5
    if file_count < 500:
        return 10
    if file_count < 1000:
        return 15
    return 30


class P115StrmSync(_PluginBase):
    plugin_name = "115 STRM同步助手"
    plugin_desc = "绑定 MP 内置 u115，按更新时间增量同步 115 与本地 STRM；支持多实例、定时、MP整理事件、同目录附件和自动刮削。"
    plugin_icon = "P115StrmSync.png"
    plugin_version = "3.2.18"
    plugin_author = "Piean"
    plugin_config_prefix = "p115strmsync_"
    plugin_order = 10
    auth_level = 1
    # 插件按 115 存储实例 ID 绑定（可选择任一内置 u115 实例）。
    # 不声明时 MP 的事件投影只会给旧式插件投递“首实例”的文件事件（并把 storage 投影成类型别名），
    # 其它 115 实例的 TransferComplete 会被宿主静默跳过。
    supports_storage_instances = True

    def __init__(self) -> None:
        super().__init__()
        self._config = PluginConfig()
        self._run_started_at: Optional[float] = None
        self._state_store: Optional[SyncStateStore] = None
        self._snapshot_store: Optional[SnapshotStore] = None
        self._running = False
        self._run_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._watch_threads: list[threading.Thread] = []
        self._account_cache: Optional[dict[str, Any]] = None
        self._account_cache_at: float = 0.0
        self._downurl_cache: dict[tuple[str, str, str], tuple[str, float]] = {}
        self._downurl_lock = threading.Lock()

    # ------------------------------------------------------------------ lifecycle
    @staticmethod
    def _remove_stale_transfer_handler() -> None:
        """清理旧版本误注册到 _match_transfer_instance 的 TransferComplete 订阅。

        MP EventManager 按“模块名 + 类名.方法名”保存订阅，插件热更新不会自动移除旧键；
        旧订阅在重载后仍会解析到新实例的同名辅助方法，导致缺少 dir_path 的报错。
        """
        if eventmanager is None or EventType is None:
            return
        remover = getattr(eventmanager, "remove_event_listener", None)
        if not callable(remover):
            return
        try:
            remover(EventType.TransferComplete, P115StrmSync._match_transfer_instance)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"P115StrmSync 清理旧 TransferComplete 订阅失败：{exc}")

    @staticmethod
    def _ensure_transfer_subscription() -> None:
        """幂等确认 TransferComplete 只绑定到当前类的真正事件入口。

        装饰器只在模块导入时执行一次；插件热更新、重载或宿主清理模块缓存后，
        事件总线上可能残留旧键或旧函数。每次 init_plugin 都重新登记一次，确保
        事件入口始终是 _on_transfer_complete(self, event)。
        """
        if eventmanager is None or EventType is None:
            return
        try:
            remover = getattr(eventmanager, "remove_event_listener", None)
            if callable(remover):
                remover(EventType.TransferComplete, P115StrmSync._match_transfer_instance)
            adder = getattr(eventmanager, "add_event_listener", None)
            if callable(adder):
                adder(EventType.TransferComplete, P115StrmSync._on_transfer_complete)
            enabler = getattr(eventmanager, "enable_event_handler", None)
            if callable(enabler):
                enabler(P115StrmSync)
            logger.info("P115StrmSync 已登记 MP 整理事件监听（TransferComplete）")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"P115StrmSync 登记 MP 整理事件监听失败：{exc}")

    def init_plugin(self, config: Optional[dict[str, Any]] = None) -> None:
        self.stop_service()
        self._remove_stale_transfer_handler()
        self._ensure_transfer_subscription()
        self._config = PluginConfig.from_dict(config or {})
        self._account_cache = None
        self._account_cache_at = 0.0
        with self._downurl_lock:
            self._downurl_cache.clear()
        self._stop_event = threading.Event()
        self._state_store = SyncStateStore(self, logger=logger)
        self._state_store.prepare(self._config.instances)
        try:
            self._snapshot_store = SnapshotStore(self, logger=logger)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"P115StrmSync 初始化快照目录失败：{exc}")
            self._snapshot_store = None
        self._running = bool(self._config.enabled)

        if self._config.enabled:
            problems = self._config.validation_messages()
            if problems:
                logger.warning("P115StrmSync 已启用但存在配置问题：" + "；".join(problems))
            self._ensure_schedule_state()
            self._start_watchers(self._config)

    def get_state(self) -> bool:
        return bool(self._running and self._config.enabled)

    def stop_service(self) -> None:
        self._stop_event.set()
        for thread in list(self._watch_threads):
            try:
                thread.join(timeout=1.0)
            except Exception:
                pass
        self._watch_threads.clear()
        self._running = False

    # ------------------------------------------------------------------ metadata
    @staticmethod
    def get_render_mode() -> tuple[str, str]:
        return "vue", "dist/assets"

    @staticmethod
    def get_page() -> list[dict[str, Any]]:
        return []

    def get_form(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return [], self._config.to_dict() if self._config is not None else default_config_dict()

    def get_state_text(self) -> str:
        return "已启用" if self.get_state() else "未启用"

    # ------------------------------------------------------------------ scheduler
    def get_service(self) -> Optional[list[dict[str, Any]]]:
        """注册一分钟一次的自适应调度检查（不是 115 轮询；只在到期时扫描）。"""
        if not self.get_state():
            return None
        if not any(
            item.direction == DIRECTION_CLOUD_TO_LOCAL
            for item in self._config.enabled_instances()
        ):
            return None
        try:
            from apscheduler.triggers.cron import CronTrigger
        except Exception as exc:  # pragma: no cover
            logger.error(f"P115StrmSync 无法导入 CronTrigger：{exc}")
            return None
        return [
            {
                "id": "P115StrmSync_adaptive_dispatch",
                "name": "115 STRM 同步助手自适应调度",
                "trigger": CronTrigger.from_crontab("* * * * *"),
                "func": self._adaptive_tick,
                "kwargs": {},
            }
        ]

    def _ensure_schedule_state(self) -> None:
        if self._state_store is None:
            return
        now = time.time()
        for instance in self._config.enabled_instances():
            if instance.direction != DIRECTION_CLOUD_TO_LOCAL:
                continue
            if self._state_store.next_due(instance.id) is None:
                # 首次安装/新实例：先给 5 分钟初始间隔（无快照时 MP 规则也为 5 分钟）。
                self._state_store.set_next_due(instance.id, now + 5 * 60)

    def _adaptive_tick(self) -> None:
        if not self.get_state() or self._state_store is None:
            return
        now = time.time()
        if self._run_lock.locked():
            started = getattr(self, "_run_started_at", None)
            if started is not None and now - started > 1800:
                logger.warning(
                    f"P115StrmSync 上一次同步已运行 {(now - started) / 60:.0f} 分钟仍未结束，"
                    "疑似 115 接口调用卡住，请查看 MP 日志"
                )
            return
        for instance in list(self._config.enabled_instances()):
            if instance.direction != DIRECTION_CLOUD_TO_LOCAL:
                continue
            due = self._state_store.next_due(instance.id)
            if due is None:
                self._state_store.set_next_due(instance.id, now + 5 * 60)
                continue
            if due > now:
                continue
            # 立刻把 next_due 推后 1 分钟做占位，避免后台线程启动前下一分钟的 tick 重复触发；
            # 真正完成后再由 _update_next_due 按自适应间隔覆盖。
            self._state_store.set_next_due(instance.id, now + 60)
            # 在后台线程里跑，不让 APScheduler 的 max_instances=1 槽位被耗时的快照扫描长期占住。
            self._spawn_run(instance.id, trigger="scheduled")

    def _update_next_due(self, instance: SyncInstance, result: SyncRunResult, trigger: str) -> None:
        if self._state_store is None:
            return
        if instance.direction != DIRECTION_CLOUD_TO_LOCAL or trigger not in {"scheduled", "manual"}:
            return
        file_count = 0
        if self._snapshot_store is not None:
            snapshot = self._snapshot_store.load(instance.id)
            if isinstance(snapshot, dict):
                file_count = len(snapshot)
        minutes = adaptive_interval_minutes(file_count)
        if not result.success:
            minutes = min(120, minutes * 2)
        self._state_store.set_next_due(instance.id, time.time() + minutes * 60)

    # ------------------------------------------------------------------ watchers
    def _start_watchers(self, config: PluginConfig) -> None:
        local_instances = [
            item for item in config.enabled_instances()
            if item.direction == DIRECTION_LOCAL_TO_CLOUD
        ]
        if not local_instances:
            return
        try:
            from watchfiles import watch  # noqa: F401
        except Exception as exc:  # pragma: no cover
            logger.warning(f"P115StrmSync 未找到 watchfiles，本次运行仅依赖定时扫描：{exc}")
            return
        for instance in local_instances:
            source = Path(instance.source_path).expanduser()
            if not source.is_dir():
                logger.warning(f"P115StrmSync 本地监听目录不存在，跳过监听：{instance.source_path}")
                continue
            thread = threading.Thread(
                target=self._watch_loop,
                args=(instance.id, instance.source_path, self._stop_event),
                name=f"P115StrmSync-Watch-{instance.id}",
                daemon=True,
            )
            thread.start()
            self._watch_threads.append(thread)

    def _watch_loop(self, instance_id: str, source_path: str, stop_event: threading.Event) -> None:
        try:
            from watchfiles import Change, watch
            for changes in watch(
                source_path,
                recursive=True,
                stop_event=stop_event,
                debounce=1600,
                step=50,
            ):
                if stop_event.is_set():
                    break
                relevant = False
                for change, changed_path in changes:
                    if change not in (Change.added, Change.modified):
                        continue
                    changed_name = Path(changed_path).name
                    if is_temp_local_name(changed_name) or changed_name.lower().endswith(".strm"):
                        continue
                    relevant = True
                    break
                if relevant:
                    try:
                        self._run_instance_by_id(instance_id, trigger="watch")
                    except Exception as exc:  # noqa: BLE001
                        logger.error(f"P115StrmSync 本地监听同步异常 {instance_id}：{exc}")
        except Exception as exc:  # noqa: BLE001
            logger.error(f"P115StrmSync 本地监听线程异常 {source_path}：{exc}")

    # ------------------------------------------------------------------ transfer events
    def _match_transfer_instance(
        self, paths: Optional[list[str]] = None, dir_path: str = ""
    ) -> tuple[Optional[SyncInstance], list[str]]:
        """按整理目录匹配源目录包含它的启用实例；多个匹配时取来源路径最长（最具体）的。"""
        best: Optional[SyncInstance] = None
        best_paths: list[str] = []
        best_len = -1
        for instance in self._config.enabled_instances():
            if instance.direction != DIRECTION_CLOUD_TO_LOCAL:
                continue
            if not dir_path or not _is_under(instance.source_path, dir_path):
                continue
            matched = [path for path in paths if _is_under(instance.source_path, path)]
            if not matched:
                matched = [dir_path]
            if len(instance.source_path) > best_len:
                best = instance
                best_paths = matched
                best_len = len(instance.source_path)
        return best, best_paths

    @_event_register([EventType.TransferComplete] if EventType is not None else [])
    def _on_transfer_complete(self, event: Any) -> None:
        if not self.get_state() or not self._config.mp_transfer_listen:
            logger.debug(
                f"P115StrmSync 忽略整理事件：state={self.get_state()} "
                f"mp_transfer_listen={self._config.mp_transfer_listen}"
            )
            return
        targets = extract_transfer_targets(getattr(event, "event_data", None))
        if not targets.get("success") or not targets.get("paths"):
            logger.debug(f"P115StrmSync 整理事件没有可用目标：{targets}")
            return
        event_storage = str(targets.get("storage") or "")
        if not self._storage_matches(event_storage):
            logger.info(
                f"P115StrmSync 整理事件存储不匹配：事件={event_storage!r} 配置={self._config.storage_id!r}"
            )
            return
        paths = list(targets.get("paths") or [])
        dir_path = str(targets.get("dir_path") or "")
        instance, matched = self._match_transfer_instance(paths, dir_path)
        if instance is None or not matched:
            logger.info(
                f"P115StrmSync 整理事件未匹配来源实例：整理目录={dir_path} "
                f"源目录={[i.source_path for i in self._config.enabled_instances() if i.direction == DIRECTION_CLOUD_TO_LOCAL]}"
            )
            return
        logger.info(
            f"P115StrmSync MP整理监听匹配 {instance.name}：整理目录={dir_path}，仅同步事件路径"
        )
        self._spawn_run(instance.id, trigger="mp_event", only_paths=matched)

    def _storage_matches(self, event_storage: str) -> bool:
        if not event_storage:
            return False
        configured = (self._config.storage_id or "").strip()
        if configured and event_storage == configured:
            return True
        try:
            resolved = MPStorageAdapter(configured).resolve_storage_id()
        except Exception:
            resolved = ""
        if resolved and event_storage == resolved:
            return True
        if not configured and "115" in event_storage:
            return True
        try:
            from app.application.storage import StorageHelper
            helper = StorageHelper()
            for candidate in (configured, resolved):
                if candidate and helper.is_same_storage(event_storage, candidate):
                    return True
        except Exception:
            pass
        # 旧版本事件投影会把 storage 折叠成类型别名（如 u115）
        return "115" in event_storage and (not configured or "115" in configured)

    # ------------------------------------------------------------------ API
    def get_api(self) -> list[dict[str, Any]]:
        return [
            {"path": "/overview", "endpoint": self.api_overview, "methods": ["GET"], "auth": "bear", "summary": "获取同步助手总览"},
            {"path": "/storages", "endpoint": self.api_storages, "methods": ["GET"], "auth": "bear", "summary": "获取 MP 115 存储实例"},
            {"path": "/run", "endpoint": self.api_run, "methods": ["POST"], "auth": "bear", "summary": "立即同步"},
            {"path": "/directory_diff", "endpoint": self.api_directory_diff, "methods": ["POST"], "auth": "bear", "summary": "对比同步实例目录差异"},
            {"path": "/browse_dir", "endpoint": self.api_browse_dir, "methods": ["POST"], "auth": "bear", "summary": "目录选择器：列出本地或 115 子目录"},
            {"path": "/clear_snapshot", "endpoint": self.api_clear_snapshot, "methods": ["POST"], "auth": "bear", "summary": "清除实例快照，下次同步完整重建基线"},
            {"path": "/reset_cursor", "endpoint": self.api_reset_cursor, "methods": ["POST"], "auth": "bear", "summary": "兼容接口：清除快照并重置旧游标"},
            {
                "path": "/redirect_url",
                "endpoint": self.api_redirect_url,
                "methods": ["GET", "HEAD"],
                "summary": "115 STRM 302 跳转",
                "description": "使用 MP 内置 u115 存储取直链，不保存 Cookie",
                "allow_anonymous": True,
            },
        ]

    def _account_info(self, resolved_storage_id: str) -> dict[str, Any]:
        """读取 115 账号信息（用户名、VIP、空间），带 5 分钟缓存，失败不影响总览。"""
        now = time.time()
        cached = getattr(self, "_account_cache", None)
        if cached is not None and now - getattr(self, "_account_cache_at", 0.0) < 300.0:
            return cached
        info: dict[str, Any] = {
            "available": False,
            "user_name": "",
            "user_id": "",
            "vip": {"level_name": "", "expire": 0, "expire_text": ""},
            "space": {
                "total": 0, "used": 0, "remain": 0,
                "total_text": "", "used_text": "", "remain_text": "",
            },
            "checkin": {"supported": False, "label": "内置 u115 不支持签到"},
            "message": "",
        }
        try:
            from app.modules.filemanager.storages.u115 import U115Pan

            pan = U115Pan(resolved_storage_id) if resolved_storage_id else U115Pan()
            data = pan._request_api("GET", "/open/user/info", "data")
            if isinstance(data, dict) and data:
                rt = data.get("rt_space_info") or {}
                total = rt.get("all_total") or {}
                used = rt.get("all_use") or {}
                remain = rt.get("all_remain") or {}
                vip = data.get("vip_info") or {}
                expire = int(vip.get("expire") or 0)
                expire_text = ""
                if expire:
                    try:
                        expire_text = time.strftime("%Y-%m-%d", time.localtime(expire))
                    except Exception:
                        expire_text = ""
                info.update({
                    "available": True,
                    "user_name": str(data.get("user_name") or ""),
                    "user_id": str(data.get("user_id") or ""),
                    "vip": {
                        "level_name": str(vip.get("level_name") or ""),
                        "expire": expire,
                        "expire_text": expire_text,
                    },
                    "space": {
                        "total": total.get("size") or 0,
                        "used": used.get("size") or 0,
                        "remain": remain.get("size") or 0,
                        "total_text": str(total.get("size_format") or ""),
                        "used_text": str(used.get("size_format") or ""),
                        "remain_text": str(remain.get("size_format") or ""),
                    },
                })
            else:
                info["message"] = "未获取到 115 账号信息"
        except Exception as exc:  # noqa: BLE001
            info["message"] = f"读取 115 账号信息失败：{exc}"
        self._account_cache = info
        self._account_cache_at = now
        return info

    def api_overview(self) -> dict[str, Any]:
        if self._state_store is None:
            self._state_store = SyncStateStore(self, logger=logger)
        self._state_store.prepare(self._config.instances)
        state = self._state_store.snapshot()
        runs = list(reversed(state.get("runs") or []))[:20]
        last_by_instance: dict[str, Any] = {}
        for run in state.get("runs") or []:  # 旧到新，每次覆盖得到最新
            if isinstance(run, dict) and run.get("instance_id"):
                last_by_instance[run["instance_id"]] = run
        instances: list[dict[str, Any]] = []
        storage_conf: Optional[dict[str, Any]] = None
        resolved = ""
        storage_error = ""
        try:
            storages = list_storage_instances()
            resolved = MPStorageAdapter(self._config.storage_id).resolve_storage_id()
            selected_id = resolved
            storage_conf = next((item for item in storages if item.get("id") == selected_id), None)
            if storage_conf is None:
                storage_conf = {"id": selected_id, "name": selected_id, "type": "u115"}
        except Exception as exc:
            storage_error = str(exc)
        account = self._account_info(resolved) if resolved and not storage_error else {
            "available": False,
            "user_name": "",
            "user_id": "",
            "vip": {"level_name": "", "expire": 0, "expire_text": ""},
            "space": {"total": 0, "used": 0, "remain": 0, "total_text": "", "used_text": "", "remain_text": ""},
            "checkin": {"supported": False, "label": "内置 u115 不支持签到"},
            "message": storage_error or "未连接 115 存储",
        }
        for item in self._config.instances:
            data = item.to_dict()
            data["cursor"] = self._state_store.cursor_for(item)
            data["last_run"] = last_by_instance.get(item.id)
            data["next_run_at"] = self._state_store.next_due(item.id)
            data["stats_24h"] = self._state_store.recent_stats(24, instance_id=item.id)
            meta = self._state_store.snapshot_meta(item.id)
            if not meta and item.direction == DIRECTION_CLOUD_TO_LOCAL and self._snapshot_store is not None:
                # 旧版本只有快照 JSON、没有计数元数据：首次总览时补齐一次并缓存进 state。
                snapshot = self._snapshot_store.load(item.id)
                if isinstance(snapshot, dict):
                    meta = {"count": len(snapshot), "saved_at": 0}
                    self._state_store.set_snapshot_meta(item.id, len(snapshot), 0)
            data["snapshot_count"] = meta.get("count") if meta else None
            data["snapshot_saved_at"] = meta.get("saved_at") if meta else None
            instances.append(data)
        return {
            "enabled": self.get_state(),
            "config_enabled": bool(self._config.enabled),
            "mp_transfer_listen": bool(self._config.mp_transfer_listen),
            "adaptive_policy": "5/10/15/30 分钟（按快照文件数 100/500/1000 分档）",
            "storage": {
                "configured_id": self._config.storage_id,
                "resolved_id": resolved,
                "available": bool(resolved) and not storage_error,
                "name": (storage_conf or {}).get("name", ""),
                "type": (storage_conf or {}).get("type", ""),
                "message": storage_error,
            },
            "account": account,
            "instances": instances,
            "runs": runs,
            "stats_24h": self._state_store.recent_stats(24),
            "timezone_offset_seconds": _local_utc_offset_seconds(),
            "server_time": _now_iso(time.time()),
            "capabilities": {
                "checkin": False,
                "checkin_reason": "当前绑定的是 MP 内置 u115（OAuth 开放接口），它不提供 115 签到接口，因此签到开关不可开启。",
            },
            "base_url_configured": bool(self._config.moviepilot_address),
            "validation_messages": self._config.validation_messages(),
        }

    def api_storages(self) -> dict[str, Any]:
        items = list_storage_instances()
        resolved = ""
        message = ""
        try:
            resolved = MPStorageAdapter(self._config.storage_id).resolve_storage_id()
        except Exception as exc:
            message = str(exc)
        return {"items": items, "configured_id": self._config.storage_id, "resolved_id": resolved, "message": message}

    def api_run(self, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        if not self.get_state():
            return {"success": False, "message": "插件未启用"}
        payload = payload if isinstance(payload, dict) else {}
        requested = str(payload.get("instance_id") or "").strip()
        targets = [
            item for item in self._config.enabled_instances()
            if not requested or item.id == requested
        ]
        if not targets:
            return {"success": False, "message": "没有可同步的启用实例"}
        for item in targets:
            self._spawn_run(item.id, trigger="manual")
        return {"success": True, "message": "已提交后台同步", "started": [item.id for item in targets]}

    def api_clear_snapshot(self, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        payload = payload if isinstance(payload, dict) else {}
        instance_id = str(payload.get("instance_id") or "").strip()
        instance = next((item for item in self._config.instances if item.id == instance_id), None)
        if instance is None:
            return {"success": False, "message": "同步实例不存在"}
        if self._state_store is None:
            self._state_store = SyncStateStore(self, logger=logger)
        if self._snapshot_store is None:
            try:
                self._snapshot_store = SnapshotStore(self, logger=logger)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"P115StrmSync 初始化快照目录失败：{exc}")
                return {"success": False, "message": f"无法访问快照目录：{exc}"}
        self._snapshot_store.clear(instance.id)
        self._state_store.clear_snapshot_meta(instance.id)
        self._state_store.reset_cursor(instance)
        logger.info(f"P115StrmSync 已清除快照并重置旧游标：{instance.name}")
        return {
            "success": True,
            "message": "已清除快照；下次同步将完整扫描并重建基线（旧游标已重置）",
            "instance_id": instance.id,
        }

    def api_reset_cursor(self, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """旧版前端兼容入口：等同清除快照，避免只重置游标导致快照仍被直接使用。"""
        return self.api_clear_snapshot(payload)

    def api_directory_diff(self, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        payload = payload if isinstance(payload, dict) else {}
        instance_id = str(payload.get("instance_id") or "").strip()
        instance = next((item for item in self._config.instances if item.id == instance_id), None)
        if instance is None:
            return {"success": False, "message": "同步实例不存在"}
        try:
            adapter = MPStorageAdapter(self._config.storage_id)
            storage_id = adapter.resolve_storage_id()
            result = compute_directory_diff(adapter, storage_id, instance)
            logger.info(
                f"P115StrmSync 目录对比 {instance.name}：仅来源 {len(result['source_only'])}，"
                f"仅目标 {len(result['target_only'])}"
            )
            return result
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"P115StrmSync 目录对比失败 {instance.name}：{exc}")
            return {"success": False, "message": f"目录对比失败：{exc}"}

    def api_browse_dir(self, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """目录选择器后端：本地用 os.scandir；115 用 StorageChain 只列子文件夹。"""
        payload = payload if isinstance(payload, dict) else {}
        is_local = bool(payload.get("is_local"))
        raw_path = str(payload.get("path") or "").strip()
        if is_local:
            path = Path(raw_path or "/").expanduser()
            try:
                path = path.resolve()
                if not path.is_dir():
                    return {"success": False, "message": f"本地目录不存在：{raw_path or '/'}"}
                items = []
                with os.scandir(path) as entries:
                    for entry in entries:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        if entry.name.startswith(".") or entry.name.lower() in {"@eadir", "#recycle"}:
                            continue
                        items.append({"name": entry.name, "path": str(Path(entry.path).resolve()), "is_dir": True})
                items.sort(key=lambda item: item["name"].lower())
                parent = str(path.parent) if path != path.parent else ""
                return {"success": True, "path": str(path), "parent": parent, "items": items}
            except OSError as exc:
                return {"success": False, "message": f"读取本地目录失败：{exc}"}
        try:
            adapter = MPStorageAdapter(self._config.storage_id)
            storage_id = adapter.resolve_storage_id()
            path = normalize_cloud_path(raw_path) or "/"
            children = adapter.list_cloud_children(storage_id, path)
            items = []
            for item in children or []:
                if str(getattr(item, "type", "")) != "dir":
                    continue
                item_path = str(getattr(item, "path", "") or "").rstrip("/")
                if not item_path:
                    continue
                name = str(getattr(item, "name", "") or posixpath.basename(item_path))
                if name.startswith(".") or name.startswith("mp-transfer-") or name.lower() in {"@eadir", "#recycle"}:
                    continue
                items.append({"name": name, "path": item_path, "is_dir": True})
            items.sort(key=lambda item: item["name"].lower())
            parent = posixpath.dirname(path.rstrip("/")) or "/"
            return {"success": True, "path": path, "parent": parent, "items": items}
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"P115StrmSync 读取 115 子目录失败：{exc}")
            return {"success": False, "message": f"读取 115 目录失败：{exc}"}

    @staticmethod
    def _downurl_ttl(url: str) -> float:
        """按 115 直链自带过期时间 t 计算缓存有效期（提前 5 分钟过期）。"""
        try:
            from urllib.parse import parse_qsl, urlsplit

            for key, value in parse_qsl(urlsplit(url).query):
                if key == "t":
                    expire = int(value)
                    return max(60.0, min(900.0, float(expire - int(time.time()) - 300)))
        except Exception:
            pass
        return 300.0

    def api_redirect_url(self, request: Request, pickcode: str = "", file_name: str = ""):
        from fastapi.responses import Response, RedirectResponse

        pickcode = str(pickcode or "").strip()
        if not pickcode or len(pickcode) > 128 or not pickcode.isalnum():
            return Response(status_code=400, content="无效的 pickcode")
        # 115 OpenAPI 的 CDN 签名绑定 downurl 请求时的 User-Agent。
        # 按客户端 UA 签发直链，302 后播放器用同一 UA 访问 CDN 才不会 403 invalid signature。
        user_agent = str(getattr(getattr(request, "headers", None), "get", lambda _k, _d="": "")("user-agent", "") or "")
        user_agent = user_agent[:512]
        try:
            adapter = MPStorageAdapter(self._config.storage_id)
            storage_id = adapter.resolve_storage_id()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"P115StrmSync 302 解析存储失败：{exc}")
            return Response(status_code=502, content="获取 115 播放地址失败")
        cache_key = (storage_id, pickcode, user_agent)
        now = time.time()
        with self._downurl_lock:
            cached = self._downurl_cache.get(cache_key)
            if cached and cached[1] > now:
                url = cached[0]
            else:
                if len(self._downurl_cache) > 2048:
                    self._downurl_cache.clear()
                url = ""
        if not url:
            try:
                result = adapter.get_stream_url_by_pickcode(storage_id, pickcode, user_agent=user_agent)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"P115StrmSync 302 获取直链失败：{exc}")
                return Response(status_code=502, content="获取 115 播放地址失败")
            if not result or not result[0]:
                return Response(status_code=502, content="获取 115 播放地址失败")
            url = str(result[0])
            with self._downurl_lock:
                self._downurl_cache[cache_key] = (url, now + self._downurl_ttl(url))
        response = RedirectResponse(url=url, status_code=302)
        if file_name:
            try:
                safe_name = str(file_name).replace('"', "")
                response.headers["Content-Disposition"] = f'inline; filename="{safe_name}"'
            except Exception:
                pass
        return response

    def api_history(self) -> dict[str, Any]:
        if self._state_store is None:
            return {"items": []}
        return {"items": list(reversed(self._state_store.snapshot().get("runs") or []))[:100]}

    # ------------------------------------------------------------------ execution
    def _spawn_run(self, instance_id: str, *, trigger: str, only_paths: Optional[list[str]] = None) -> None:
        thread = threading.Thread(
            target=self._run_instance_by_id,
            args=(instance_id, trigger, only_paths),
            name=f"P115StrmSync-Run-{instance_id}",
            daemon=True,
        )
        thread.start()

    def _base_url(self) -> str:
        """返回 STRM 默认 URL 的完整 302 地址（根地址自动补插件路由）。"""
        endpoint = "/api/v1/plugin/P115StrmSync/redirect_url"
        root = (self._config.moviepilot_address or "").strip().rstrip("/")
        if not root:
            try:
                from app.runtime.settings import get_runtime_setting
                value = get_runtime_setting("APP_DOMAIN")
                if value:
                    root = str(value).strip().rstrip("/")
            except Exception:
                pass
        if not root:
            try:
                from app.core.config import settings  # type: ignore
                value = getattr(settings, "APP_DOMAIN", None)
                if value:
                    root = str(value).strip().rstrip("/")
            except Exception:
                pass
        if not root:
            return ""
        if "/api/v1/plugin/" in root:
            return root
        return root + endpoint

    def _build_engine(self, adapter: Any, config: PluginConfig) -> SyncEngine:
        return SyncEngine(
            config,
            adapter,
            logger=logger,
            scrape_callback=self._trigger_scrape,
            base_url=self._base_url(),
        )

    def _trigger_scrape(self, *, storage: str, path: str, name: str, extension: str) -> None:
        from app.schemas.file import FileItem
        from app.schemas.types import EventType as _EventType
        from app.sdk.events import eventmanager as _eventmanager

        item = FileItem(
            storage=storage,
            path=path,
            type="file",
            name=name,
            basename=Path(name).stem,
            extension=extension,
        )
        _eventmanager.send_event(_EventType.MetadataScrape, {"fileitem": item})

    def _run_instance_by_id(
        self,
        instance_id: str,
        trigger: str = "manual",
        only_paths: Optional[list[str]] = None,
    ) -> Optional[SyncRunResult]:
        with self._run_lock:
            self._run_started_at = time.time()
            config = self._config
            instance = next((item for item in config.instances if item.id == instance_id), None)
            if instance is None or not instance.enabled:
                return None
            if self._state_store is None:
                self._state_store = SyncStateStore(self, logger=logger)
            self._state_store.prepare(config.instances)
            cursor = self._state_store.cursor_for(instance)
            started = time.time()
            logger.info(
                f"P115StrmSync 开始同步：{instance.name} trigger={trigger} "
                f"direction={instance.direction} cursor={cursor} source={instance.source_path} target={instance.target_path}"
            )
            adapter = MPStorageAdapter(config.storage_id)
            try:
                storage_id = adapter.resolve_storage_id()
            except Exception as exc:
                result = self._failed_result(instance, trigger, cursor, str(exc), started)
                self._finish_run(instance, result)
                self._update_next_due(instance, result, trigger)
                return result
            engine = self._build_engine(adapter, config)
            update_cursor = instance.direction == DIRECTION_CLOUD_TO_LOCAL and trigger in {"scheduled", "manual"}
            bypass_age = trigger in {"manual", "mp_event"}

            def _execute() -> SyncRunResult:
                if instance.direction == DIRECTION_CLOUD_TO_LOCAL and only_paths is None and trigger in {"scheduled", "manual"}:
                    return self._run_cloud_with_snapshot(
                        engine, adapter, storage_id, instance, cursor, trigger, bypass_age
                    )
                return engine.run_instance(
                    instance,
                    storage_id=storage_id,
                    cursor=cursor,
                    trigger=trigger,
                    only_paths=only_paths,
                    bypass_cursor=trigger == "mp_event",
                    bypass_age_guard=bypass_age,
                    update_cursor=update_cursor,
                )

            # 115 令牌刷新偶发失败时交由下一次正常调度重试；不额外预热或立即重跑，
            # 避免失败时额外消耗 MP 资源与 115 接口额度。
            try:
                result = _execute()
            except Exception as exc:  # noqa: BLE001 - 引擎意外异常也不能推动游标
                result = self._failed_result(instance, trigger, cursor, str(exc), started)
            if result.success and update_cursor:
                self._state_store.set_cursor(instance, result.cursor_after)
            self._finish_run(instance, result)
            self._update_next_due(instance, result, trigger)
            return result

    def _run_cloud_with_snapshot(
        self,
        engine: SyncEngine,
        adapter: Any,
        storage_id: str,
        instance: SyncInstance,
        cursor: int,
        trigger: str,
        bypass_age: bool,
    ) -> SyncRunResult:
        """115→本地定时/手动：优先使用 MP 远程目录监控同款快照做增量比对。"""
        previous = None
        if self._snapshot_store is not None:
            previous = self._snapshot_store.load(instance.id)
        # 快照是增量的权威；只要存在完整基线就直接对比。
        use_snapshot = bool(previous)
        if use_snapshot:
            new_snapshot = adapter.snapshot_cloud_files(storage_id, instance.source_path, previous)
            changes = compare_snapshots(previous, new_snapshot)
            changed_paths = sorted(set(changes.get("added", [])) | set(changes.get("modified", [])))
            logger.info(
                f"P115StrmSync 快照比对 {instance.name}：上次 {len(previous)} 个文件，"
                f"新增 {len(changes.get('added', []))}，修改 {len(changes.get('modified', []))}"
            )
            result = engine.run_instance(
                instance,
                storage_id=storage_id,
                cursor=cursor,
                trigger=trigger,
                only_paths=changed_paths,
                # 快照已证明这些路径是新增/修改的，不能被旧 utime 游标挡住
                # （115 里移动/复制进来的文件可能保留旧修改时间）。
                bypass_cursor=True,
                bypass_age_guard=bypass_age,
                update_cursor=True,
            )
            result.new_files = len(changes.get("added", []))
            if result.success and self._snapshot_store is not None:
                self._save_snapshot(instance, new_snapshot, result.deferred)
            return result

        # 没有基线或用户重置到 0：执行完整扫描；成功后写入本次完整快照。
        logger.info(f"P115StrmSync 完整扫描 {instance.name}：来源 {instance.source_path}")
        result = engine.run_instance(
            instance,
            storage_id=storage_id,
            cursor=cursor,
            trigger=trigger,
            only_paths=None,
            # 没有快照就是完整重建基线；不再让旧更新时间游标过滤。
            bypass_cursor=True,
            bypass_age_guard=bypass_age,
            update_cursor=True,
        )
        if result.success:
            result.new_files = result.scanned
        if result.success and self._snapshot_store is not None:
            latest = getattr(result, "latest_snapshot", None)
            if isinstance(latest, dict) and latest:
                self._save_snapshot(instance, latest, result.deferred)
        return result

    def _save_snapshot(self, instance: SyncInstance, snapshot: dict[str, Any], deferred: list[str]) -> None:
        if self._snapshot_store is None:
            return
        deferred_set = {str(path) if str(path).startswith("/") else "/" + str(path) for path in (deferred or [])}
        cleaned = {
            path: info for path, info in snapshot.items()
            if (str(path) if str(path).startswith("/") else "/" + str(path)) not in deferred_set
        }
        if not self._snapshot_store.save(instance.id, cleaned):
            logger.warning(f"P115StrmSync 保存快照失败：{instance.name}")
            return
        if self._state_store is not None:
            self._state_store.set_snapshot_meta(instance.id, len(cleaned), time.time())

    @staticmethod
    def _failed_result(instance: SyncInstance, trigger: str, cursor: int, error: str, started: float) -> SyncRunResult:
        finished = time.time()
        return SyncRunResult(
            instance_id=instance.id,
            instance_name=instance.name,
            direction=instance.direction,
            trigger=trigger,
            success=False,
            started_at=_now_iso(started),
            finished_at=_now_iso(finished),
            duration_ms=max(0, int((finished - started) * 1000)),
            cursor_before=cursor,
            cursor_after=cursor,
            error=error[:1000],
        )

    def _record_unexpected_failure(self, instance: SyncInstance, trigger: str, *, cursor: int, error: str) -> None:
        if self._state_store is None:
            self._state_store = SyncStateStore(self, logger=logger)
        result = self._failed_result(instance, trigger, cursor, error, time.time())
        self._finish_run(instance, result)

    def _finish_run(self, instance: SyncInstance, result: SyncRunResult) -> None:
        if self._state_store is None:
            self._state_store = SyncStateStore(self, logger=logger)
        record = result.to_dict()
        record["config_start_time"] = int(instance.start_time)
        self._state_store.append_run(record)
        try:
            self._log_result(result)
        except Exception:
            pass
        try:
            self._notify_result(instance, result)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"P115StrmSync 通知发送失败：{exc}")

    def _log_result(self, result: SyncRunResult) -> None:
        logger.info(
            f"P115StrmSync {result.instance_name or result.instance_id} [{result.trigger}] "
            f"success={result.success} 扫描={result.scanned} 新增={result.new_files} 生成STRM={result.media_written} "
            f"已存在={result.media_unchanged} 附件={result.sidecar_written} 上传={result.uploaded} "
            f"失败={result.failed} 跳过={result.skipped}（游标={result.cursor_skipped} 年龄={result.age_deferred}） "
            f"耗时={result.duration_ms}ms"
            + (f" 错误={result.error}" if result.error else "")
        )

    # ------------------------------------------------------------------ notifications
    @staticmethod
    def _fmt_time(ts: int) -> str:
        if not ts:
            return "0（从最早）"
        try:
            return datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return str(ts)

    def _notify_result(self, instance: SyncInstance, result: SyncRunResult) -> None:
        if not self._config.notify_enabled:
            return
        if result.success and not (
            result.media_written or result.media_unchanged or result.sidecar_written
            or result.uploaded or result.upload_unchanged or result.scrape_triggered
        ):
            return
        if self._config.notify_language == "en":
            title = ("115 STRM sync completed: " if result.success else "115 STRM sync failed: ") + result.instance_name
            lines = [
                f"Instance: {result.instance_name}",
                f"Trigger: {result.trigger}",
                f"Scanned: {result.scanned}",
                f"New/updated STRM: {result.media_written}, unchanged: {result.media_unchanged}",
                f"Sidecars downloaded: {result.sidecar_written}, uploads: {result.uploaded}",
                f"Failed: {result.failed}, skipped: {result.skipped}",
                f"Duration: {result.duration_ms} ms",
            ]
        else:
            title = ("115 STRM 同步完成：" if result.success else "115 STRM 同步失败：") + result.instance_name
            lines = [
                f"实例：{result.instance_name}",
                f"触发方式：{result.trigger}",
                f"扫描文件：{result.scanned}",
                f"生成/更新 STRM：{result.media_written}，已存在：{result.media_unchanged}",
                f"下载附件：{result.sidecar_written}，上传：{result.uploaded}",
                f"失败：{result.failed}，跳过：{result.skipped}",
                f"耗时：{result.duration_ms} ms",
            ]
        if result.error:
            lines.append(("Error: " if self._config.notify_language == "en" else "错误：") + result.error)
        if result.failures:
            for failure in result.failures[:3]:
                lines.append(f"{failure.get('path', '')}: {failure.get('error', '')}")
        self._post_notification(title, "\n".join(lines[:20]))

    def _post_notification(self, title: str, text: str) -> None:
        try:
            from app.schemas.types import MessageType
        except Exception:
            try:
                from app.schemas import MessageType  # type: ignore
            except Exception:
                logger.warning("P115StrmSync 无法找到 MessageType，跳过通知")
                return
        try:
            self.post_message(mtype=MessageType.Plugin, title=title, text=text)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"P115StrmSync 调用 MP 通知接口失败：{exc}")
