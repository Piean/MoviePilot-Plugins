"""
AgentRecognize：MoviePilot V3 双源 AI 识别插件。

模型一次返回豆瓣 / TMDB 两份 mediainfo 与 same_media 判断；模型阶段
成功后将当前原生识别源的精确 ID 交给 MoviePilot 模块识别一次。
"""
from __future__ import annotations

import asyncio
import copy
import re
import sys
import time
from typing import Any, Optional

try:  # MoviePilot 3.1+ 的稳定 SDK 入口
    from app.sdk.plugin import _PluginBase
except ImportError:  # MoviePilot 3.0.x
    from app.plugins import _PluginBase

from app.schemas.types import MediaSource, MediaType
from app.sdk.media import MediaInfo, MetaBase

try:
    from app.sdk.logging import logger
except ImportError:  # 早期 3.x 兼容
    try:
        from app.core.log import logger  # type: ignore
    except ImportError:
        import logging

        logger = logging.getLogger("AgentRecognize")

from .config import (
    MODE_TITLE_MISMATCH,
    ModelProfile,
    PluginConfig,
    default_config_dict,
    is_valid_base_url,
    normalize_base_url,
)
from .llm import ModelCallError, OpenAICompatibleClient
from .prompts import build_connection_test_messages, parse_json_object
from .recognizer import RecognitionEngine, RecognitionOutcome
from .runtime import bypass_guard, is_bypassed, run_coroutine_sync
from .schemas import (
    SOURCE_DOUBAN,
    SOURCE_TMDB,
    TYPE_MOVIE,
    TYPE_TV,
    SourceMediaInfo,
    normalize_media_type,
    normalize_source,
)
from .state import HistoryStore

_VALID_TARGETS = {SOURCE_DOUBAN, SOURCE_TMDB}
_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_LATIN_RE = re.compile(r"[A-Za-z]")

# 手动识别 / 手动整理入口（MP Web 用户主动触发），不含订阅与下载监控自动链路
_MANUAL_API_MODULES = {"app.api.endpoints.media", "app.api.endpoints.transfer"}
_MANUAL_FUNC_NAMES = {
    "recognize",
    "recognize2",
    "recognize_file",
    "recognize_file2",
    "preview_name",
    "query_name",
    "manual_transfer",
    "_route_manual_transfer",
    "_execute_manual_transfer",
    "match_manual_transfer_target_path",
}


def _is_manual_call() -> bool:
    """沿当前调用栈判断是否由用户手动识别/手动整理 API 发起。"""
    frame = sys._getframe(1)
    try:
        while frame is not None:
            module = str(frame.f_globals.get("__name__") or "")
            if module in _MANUAL_API_MODULES and frame.f_code.co_name in _MANUAL_FUNC_NAMES:
                return True
            frame = frame.f_back
    finally:
        del frame
    return False


# MP 文件管理“识别”按钮入口（只识别文件，不含标题识别、手动整理、预览名称）
_MANUAL_RECOGNIZE_MODULES = {"app.api.endpoints.media"}
_MANUAL_RECOGNIZE_FUNC_NAMES = {"recognize_file", "recognize_file2"}


def _is_manual_recognize_call() -> bool:
    """沿当前调用栈判断是否由 MP 文件管理的手动“识别”API 发起。"""
    frame = sys._getframe(1)
    try:
        while frame is not None:
            module = str(frame.f_globals.get("__name__") or "")
            if (
                module in _MANUAL_RECOGNIZE_MODULES
                and frame.f_code.co_name in _MANUAL_RECOGNIZE_FUNC_NAMES
            ):
                return True
            frame = frame.f_back
    finally:
        del frame
    return False


def _meta_path(meta: Any) -> str:
    """取 meta 中可用的文件路径线索。"""
    for name in ("org_string", "path", "filepath", "file_path", "original_name"):
        value = _attr(meta, name, None)
        if value is None:
            continue
        text = str(value).strip().replace("\\", "/")
        if text:
            return text
    return ""


def _path_in_scope(meta: Any, scope_paths: tuple[str, ...]) -> bool:
    """检查媒体文件路径是否落在用户配置的媒体库/存储目录内。"""
    if not scope_paths:
        return True
    path = _meta_path(meta).rstrip("/")
    if not path:
        return False
    for prefix in scope_paths:
        root = prefix.rstrip("/")
        if not root:
            continue
        if path == root or path.startswith(root + "/"):
            return True
        # 相对路径或仅文件名时，若白名单是本地目录绝对路径则不匹配
    return False


def _attr(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _has_remote_identity(media: Any) -> bool:
    if media is None:
        return False
    source = _attr(media, "media_source")
    media_id = _attr(media, "media_id")
    if source is None or media_id is None:
        return False
    return bool(str(source).strip() and str(media_id).strip() not in {"", "0"})


def _is_music_request(mtype: Any, meta: Any) -> bool:
    music_type = getattr(MediaType, "MUSIC", None)
    if music_type is not None and mtype == music_type:
        return True
    if getattr(meta, "music_type", None):
        return True
    if music_type is not None and getattr(meta, "type", None) == music_type:
        return True
    return type(meta).__name__ == "MetaMusic"


def _title_matches_language(title: Any, language: str) -> bool:
    """判断 MP 主标题语言是否与插件配置语言一致。"""
    text = str(title or "").strip()
    if not text:
        return False
    has_cjk = bool(_CJK_RE.search(text))
    has_latin = bool(_LATIN_RE.search(text))
    if language == "zh":
        return has_cjk
    if language == "en":
        return has_latin and not has_cjk
    return True


def _type_enum(agent_type: str) -> Any:
    if agent_type == TYPE_MOVIE:
        return getattr(MediaType, "MOVIE", None)
    if agent_type == TYPE_TV:
        return getattr(MediaType, "TV", None)
    return None


class AgentRecognize(_PluginBase):
    """基于模型双源判定的 MoviePilot 识别增强插件。"""

    plugin_name = "AI智能识别"
    plugin_desc = "用多个 AI 模型识别电影与剧集，按顺序自动切换并交给 MoviePilot 处理。"
    plugin_icon = "AgentRecognize.png"
    plugin_version = "3.1.2"
    plugin_author = "Piean"
    plugin_config_prefix = "agentrecognize_"
    plugin_order = 10
    auth_level = 1

    def __init__(self) -> None:
        super().__init__()
        self._config = PluginConfig()
        self._engine: Optional[RecognitionEngine] = None
        self._history: Optional[HistoryStore] = None
        self._running = False

    def init_plugin(self, config: Optional[dict[str, Any]] = None) -> None:
        """解析配置并重建本次运行所需对象；可被宿主重复调用。"""
        self._config = PluginConfig.from_dict(config or {})
        self._running = bool(self._config.enabled)
        if self._config.enabled and not self._config.is_ready():
            problems = "；".join(self._config.validation_messages()) or "没有启用的完整模型"
            logger.warning(f"AgentRecognize 已启用但配置不完整，将不接管识别：{problems}")

        self._history = HistoryStore(self, logger=logger)
        self._engine = RecognitionEngine(
            self._config,
            OpenAICompatibleClient(timeout=30.0),
            logger=logger,
            record_sink=self._history.append,
        )

    def get_state(self) -> bool:
        """返回插件总开关当前是否处于启用状态。"""
        return bool(self._running and self._config.enabled)

    def stop_service(self) -> None:
        """插件停用时停止接管入口，保留配置与最近记录。"""
        self._running = False

    def get_module(self) -> dict[str, Any]:
        """只在启用且至少有一个完整启用模型时注册识别模块。"""
        if not self.get_state() or not self._config.is_ready():
            return {}
        return {
            "recognize_media": self.recognize_media,
            "async_recognize_media": self.async_recognize_media,
        }

    def _precheck(
        self,
        meta: Any,
        mtype: Any,
        media_source: Any,
        media_id: Any,
        *,
        manual: bool,
        manual_recognize: bool = False,
    ) -> Optional[str]:
        """判断本插件是否应接管；返回规范化目标来源或 None。"""
        if is_bypassed():
            return None
        if not self.get_state() or not self._config.is_ready() or self._engine is None:
            return None
        if self._config.trigger_scope == "manual" and not manual:
            # 默认只接管用户手动识别/手动整理，订阅自动化与后台监控不调用模型。
            return None
        if self._config.trigger_scope == "manual_recognize" and not manual_recognize:
            # 只允许 MP 文件管理“识别”按钮的 API 调用；其他手动/自动化入口全部不接管。
            return None
        if not _path_in_scope(meta, self._config.scope_paths):
            return None
        if meta is None or _is_music_request(mtype, meta):
            return None
        if media_id is not None:
            return None
        if _has_remote_identity(meta):
            return None
        target = normalize_source(media_source)
        if target not in _VALID_TARGETS:
            return None
        return target

    def recognize_media(
        self,
        meta: Optional[MetaBase] = None,
        mtype: Optional[MediaType] = None,
        media_source: Optional[MediaSource] = None,
        media_id: Optional[str] = None,
        episode_group: Optional[str] = None,
        cache: bool = True,
        **kwargs: Any,
    ) -> Optional[MediaInfo]:
        """同步模块入口；内部统一运行异步核心。"""
        manual = _is_manual_call()
        manual_recognize = _is_manual_recognize_call()
        if self._precheck(meta, mtype, media_source, media_id, manual=manual, manual_recognize=manual_recognize) is None:
            return None
        try:
            return run_coroutine_sync(
                self._recognize_async(
                    meta=meta,
                    mtype=mtype,
                    media_source=media_source,
                    media_id=media_id,
                    episode_group=episode_group,
                    cache=cache,
                    manual=manual,
                    manual_recognize=manual_recognize,
                )
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"AgentRecognize 同步识别入口异常：{exc}")
            return None

    async def async_recognize_media(
        self,
        meta: Optional[MetaBase] = None,
        mtype: Optional[MediaType] = None,
        media_source: Optional[MediaSource] = None,
        media_id: Optional[str] = None,
        episode_group: Optional[str] = None,
        cache: bool = True,
        **kwargs: Any,
    ) -> Optional[MediaInfo]:
        """异步模块入口。"""
        manual = _is_manual_call()
        manual_recognize = _is_manual_recognize_call()
        if self._precheck(meta, mtype, media_source, media_id, manual=manual, manual_recognize=manual_recognize) is None:
            return None
        try:
            return await self._recognize_async(
                meta=meta,
                mtype=mtype,
                media_source=media_source,
                media_id=media_id,
                episode_group=episode_group,
                cache=cache,
                manual=manual,
                manual_recognize=manual_recognize,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(f"AgentRecognize 异步识别入口异常：{exc}")
            return None

    async def _recognize_async(
        self,
        *,
        meta: Any,
        mtype: Any,
        media_source: Any,
        media_id: Any,
        episode_group: Optional[str],
        cache: bool,
        manual: bool = True,
        manual_recognize: bool = False,
    ) -> Optional[MediaInfo]:
        target = normalize_source(media_source)
        if target not in _VALID_TARGETS or self._engine is None:
            return None
        if self._precheck(meta, mtype, media_source, media_id, manual=manual, manual_recognize=manual_recognize) is None:
            return None

        # MP 先跑模式：先用旁路探测一次 MP 原生模块链。
        native: Any = None
        if self._config.mode in {"mp_fallback", MODE_TITLE_MISMATCH}:
            native = await self._probe_native(
                meta=meta,
                mtype=mtype,
                media_source=media_source,
                media_id=media_id,
                episode_group=episode_group,
                cache=cache,
            )
            if _has_remote_identity(native):
                native_title = _attr(native, "title")
                if self._config.mode == "mp_fallback":
                    return native
                if _title_matches_language(native_title, self._config.language):
                    return native
                logger.info(
                    f"AgentRecognize MP 原生标题语言与配置不符（{self._config.language}），"
                    f"启动 AI 优化：{native_title}"
                )

        async def mp_runner(recognition: Any, primary: SourceMediaInfo) -> Any:
            return await self._mp_recognize_once(
                meta=meta,
                target=target,
                primary=primary,
                episode_group=episode_group,
            )

        outcome: RecognitionOutcome = await self._engine.identify(
            meta=meta,
            mtype=mtype,
            media_source=target,
            mp_runner=mp_runner,
        )

        if not outcome.success or outcome.mediainfo is None:
            # “MP识别不符合时优化”是优化步骤：AI 未成功时保留 MP 原生结果，不造成回退。
            if self._config.mode == MODE_TITLE_MISMATCH and _has_remote_identity(native):
                return native
            return None

        # 只有 MP 精确识别成功后才回填原 meta 的类型/季集。
        self._apply_meta_fields(meta, outcome.primary)
        return outcome.mediainfo

    async def _probe_native(
        self,
        *,
        meta: Any,
        mtype: Any,
        media_source: Any,
        media_id: Any,
        episode_group: Optional[str],
        cache: bool,
    ) -> Optional[MediaInfo]:
        """通过旁路调用 MP 原生模块链（不触发本插件，不提前做外层收尾）。"""
        kwargs: dict[str, Any] = {
            "meta": meta,
            "mtype": mtype,
            "media_source": media_source,
            "media_id": media_id,
            "episode_group": episode_group,
            "cache": cache,
        }
        with bypass_guard():
            return await self.chain.async_run_module("async_recognize_media", **kwargs)

    async def _mp_recognize_once(
        self,
        *,
        meta: Any,
        target: str,
        primary: SourceMediaInfo,
        episode_group: Optional[str],
    ) -> Optional[MediaInfo]:
        """模型阶段成功后，只按当前原生识别源调用 MP 一次。"""
        type_enum = _type_enum(primary.type)
        if type_enum is None:
            return None
        meta_copy = copy.deepcopy(meta)
        try:
            meta_copy.type = type_enum
            self._apply_tv_fields(meta_copy, primary)
        except Exception as exc:  # noqa: BLE001 - 元数据对象字段异常不应导致崩溃
            logger.warning(f"AgentRecognize 准备精确识别 meta 失败：{exc}")
            return None

        source_enum = MediaSource.Douban if target == SOURCE_DOUBAN else MediaSource.TMDB
        logger.info(
            f"===== AgentRecognize 调用 MP 精确识别 | media_source={target} | "
            f"media_id={primary.media_id} | mtype={primary.type} | "
            f"episode_group={episode_group} | cache=True | 候选标题={primary.title} ====="
        )
        with bypass_guard():
            result = await self.chain.async_run_module(
                "async_recognize_media",
                meta=meta_copy,
                mtype=type_enum,
                media_source=source_enum,
                media_id=primary.media_id,
                episode_group=episode_group,
                cache=True,
            )
        if result is None:
            logger.warning(f"AgentRecognize MP 精确识别未返回结果：{target}:{primary.media_id}")
            return None
        if not self._mp_result_matches(result, target=target, primary=primary):
            logger.warning(
                f"AgentRecognize 收到与请求不匹配的 MP 识别结果："
                f"{getattr(result, 'media_source', None)}:{getattr(result, 'media_id', None)}"
            )
            return None

        localized = copy.deepcopy(result)
        self._apply_language(localized, primary)
        logger.info(
            f"AgentRecognize MP 精确识别成功：{target}:{primary.media_id} "
            f"标题={localized.title} 语言覆盖={primary.title}"
        )
        return localized

    @staticmethod
    def _mp_result_matches(result: Any, *, target: str, primary: SourceMediaInfo) -> bool:
        result_source = normalize_source(_attr(result, "media_source"))
        result_type = normalize_media_type(_attr(result, "type"))
        result_id = str(_attr(result, "media_id", "") or "").strip()
        result_title = str(_attr(result, "title", "") or "").strip()
        return bool(
            result_source == target
            and result_type == primary.type
            and result_id == primary.media_id
            and result_title
        )

    @staticmethod
    def _apply_tv_fields(meta: Any, primary: SourceMediaInfo) -> None:
        """把主来源候选的电视剧季集写进 meta（不处理电影）。"""
        if primary.type != TYPE_TV:
            return
        if primary.season is not None:
            try:
                meta.begin_season = int(primary.season)
            except Exception:
                pass
        if primary.episode_start is None:
            return
        start = int(primary.episode_start)
        end = int(primary.episode_end if primary.episode_end is not None else start)
        if end < start:
            end = start
        setter = getattr(meta, "set_episode_list", None)
        if callable(setter):
            try:
                setter(list(range(start, end + 1)))
                return
            except Exception:
                pass
        try:
            meta.begin_episode = start
            meta.end_episode = end if end != start else None
            meta.total_episode = max(1, end - start + 1)
        except Exception:
            pass

    @classmethod
    def _apply_meta_fields(cls, meta: Any, primary: Optional[SourceMediaInfo]) -> None:
        if primary is None:
            return
        type_enum = _type_enum(primary.type)
        if type_enum is not None:
            try:
                meta.type = type_enum
            except Exception:
                pass
        cls._apply_tv_fields(meta, primary)

    @staticmethod
    def _apply_language(mediainfo: Any, primary: SourceMediaInfo) -> None:
        """用主来源候选的目标语言文本覆盖 MP 返回的展示标题和简介。"""
        localized = (primary.title or "").strip()
        if localized:
            try:
                mediainfo.title = localized
            except Exception:
                pass
        overview = (primary.overview or "").strip()
        if overview:
            try:
                mediainfo.overview = overview
            except Exception:
                pass
        if primary.type == TYPE_TV and primary.season is not None:
            try:
                mediainfo.season = int(primary.season)
            except Exception:
                pass

    @staticmethod
    def get_command() -> list[dict[str, Any]]:
        """当前不注册远程命令。"""
        return []

    @staticmethod
    def get_render_mode() -> tuple[str, str]:
        """声明使用 Vue 联邦配置页/状态页。"""
        return "vue", "dist/assets"

    def get_form(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Vue 模式返回空表单结构及默认配置。"""
        if self._config is None:
            return [], default_config_dict()
        return [], self._config.to_dict()

    @staticmethod
    def get_page() -> list[dict[str, Any]]:
        """Vue 模式详情页由 Page 联邦组件提供。"""
        return []

    def get_api(self) -> list[dict[str, Any]]:
        """注册最近记录查询与模型配置测试接口。"""
        return [
            {
                "path": "/history",
                "endpoint": self.api_history,
                "methods": ["GET"],
                "auth": "bear",
                "summary": "查询最近识别记录",
            },
            {
                "path": "/test_model",
                "endpoint": self.api_test_model,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "测试模型配置",
            }
        ]

    def api_history(self) -> dict[str, Any]:
        """返回最近 50 条尝试摘要，不包含密钥或完整提示词。"""
        if self._history is None:
            return {"items": [], "stats": {"attempts": 0, "success": 0, "model_failed": 0, "mp_failed": 0}, "total": 0}
        return self._history.snapshot()

    async def api_test_model(self, payload: dict[str, Any]) -> dict[str, Any]:
        """使用标准 Chat Completions 请求测试单个模型配置并返回结果。"""
        if not isinstance(payload, dict):
            return {"success": False, "message": "请求参数格式错误"}
        base_url = normalize_base_url(payload.get("base_url"))
        model = str(payload.get("model") or "").strip()
        api_key = str(payload.get("api_key") or "").strip()
        name = str(payload.get("name") or "").strip()
        if not is_valid_base_url(base_url):
            return {"success": False, "message": "请填写有效的 http(s) Base URL"}
        if not model:
            return {"success": False, "message": "请填写模型 ID"}

        profile = ModelProfile.from_dict(
            {
                "name": name,
                "enabled": True,
                "provider": payload.get("provider", "custom"),
                "base_url": base_url,
                "api_key": api_key,
                "model": model,
                "web_search": payload.get("web_search", False),
                "timeout_seconds": payload.get("timeout_seconds", 60),
            }
        )
        logger.info(
            f"AgentRecognize 测试模型：provider={profile.provider} "
            f"base_url={profile.base_url} model={profile.model} "
            f"web_search={profile.web_search} timeout={profile.timeout_seconds}s"
        )
        started = time.perf_counter()
        try:
            completion = await OpenAICompatibleClient(timeout=profile.timeout_seconds).complete_json(
                profile,
                build_connection_test_messages(),
            )
            parsed = parse_json_object(completion.content)
            if not isinstance(parsed, dict):
                return {"success": False, "message": "测试失败：模型未返回 JSON object"}
            elapsed = max(0, int((time.perf_counter() - started) * 1000))
            return {
                "success": True,
                "message": f"测试成功，耗时 {elapsed} ms",
                "data": {
                    "latency_ms": elapsed,
                    "usage": completion.usage,
                },
            }
        except asyncio.CancelledError:
            raise
        except ModelCallError as exc:
            return {"success": False, "message": f"测试失败：{exc}"}
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "message": f"测试失败：{exc}"}
