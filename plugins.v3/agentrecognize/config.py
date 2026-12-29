"""
AgentRecognize 插件配置模型。

本模块保持纯 Python 实现，便于独立单元测试；不直接依赖 MoviePilot 运行时。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from .providers import get_provider, resolve_base_url

DEFAULT_MODE = "mp_fallback"
DEFAULT_LANGUAGE = "zh"
DEFAULT_TRIGGER_SCOPE = "manual"
MODE_TITLE_MISMATCH = "mp_title_mismatch"
VALID_MODES = ("ai_first", "mp_fallback", MODE_TITLE_MISMATCH)
VALID_LANGUAGES = ("zh", "en")
VALID_TRIGGER_SCOPES = ("manual", "manual_recognize", "all")
MAX_MODELS = 20
MAX_RETRY_COUNT = 5
DEFAULT_TIMEOUT_SECONDS = 60
MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 600


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on", "y"}:
        return True
    if text in {"0", "false", "no", "off", "n", ""}:
        return False
    return default


def _as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def normalize_timeout_seconds(value: Any) -> int:
    """规范化单模型超时（秒）；默认 60 秒，限制在 1–600 秒。"""
    if value is None or value == "":
        return DEFAULT_TIMEOUT_SECONDS
    seconds = _as_int(value, DEFAULT_TIMEOUT_SECONDS)
    return max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, seconds))


def _clean_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def normalize_scope_paths(value: Any) -> tuple[str, ...]:
    """规范化媒体库/存储目录白名单：保留 Unix 风格路径、去尾部斜杠。"""
    if value is None or value == "":
        return ()
    if isinstance(value, (list, tuple, set)):
        parts = [str(item) for item in value]
    else:
        parts = str(value).replace(",", "\n").splitlines()
    result: list[str] = []
    for part in parts:
        path = str(part or "").strip().replace("\\", "/").rstrip("/")
        if path and path not in result:
            result.append(path)
    return tuple(result)


def normalize_base_url(value: Any) -> str:
    """
    规范化 OpenAI 兼容接口地址。

    允许用户填写到 /v1 或完整的 /v1/chat/completions；请求时统一再拼
    /chat/completions，因此这里先把完整后缀去掉并移除多余尾部斜杠。
    """
    url = _clean_text(value).rstrip("/")
    if not url:
        return ""
    suffix = "/chat/completions"
    if url.lower().endswith(suffix):
        url = url[: -len(suffix)].rstrip("/")
    return url


def is_valid_base_url(value: Any) -> bool:
    """判断地址是否为带主机名的 http(s) 地址。"""
    url = normalize_base_url(value)
    if not url:
        return False
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


@dataclass
class ModelProfile:
    """一个 OpenAI 兼容模型配置项。"""

    name: str = ""
    enabled: bool = True
    provider: str = "custom"
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    web_search: bool = False
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS

    @classmethod
    def from_dict(cls, data: Any) -> "ModelProfile":
        if not isinstance(data, dict):
            return cls(enabled=False)
        provider = get_provider(data.get("provider")).id
        preset = get_provider(provider)
        base_url = resolve_base_url(
            provider,
            normalize_base_url(data.get("base_url")),
        )
        return cls(
            name=_clean_text(data.get("name")),
            enabled=_as_bool(data.get("enabled"), default=True),
            provider=provider,
            base_url=base_url,
            api_key=_clean_text(data.get("api_key")),
            model=_clean_text(data.get("model")),
            web_search=_as_bool(
                data.get("web_search"),
                default=bool(preset.web_search_supported),
            )
            and bool(preset.web_search_supported),
            timeout_seconds=normalize_timeout_seconds(data.get("timeout_seconds")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "enabled": bool(self.enabled),
            "provider": self.provider,
            "base_url": self.base_url,
            "api_key": self.api_key,
            "model": self.model,
            "web_search": bool(self.web_search),
            "timeout_seconds": int(self.timeout_seconds),
        }

    @property
    def is_complete(self) -> bool:
        """是否具备发起请求所需的最小信息。"""
        return is_valid_base_url(self.base_url) and bool(self.model)

    def public_label(self) -> str:
        """用于日志/状态页的非敏感展示名称。"""
        return self.name or self.model or "未命名模型"


@dataclass
class PluginConfig:
    """插件总配置。models 的列表顺序就是模型优先级。"""

    enabled: bool = False
    mode: str = DEFAULT_MODE
    language: str = DEFAULT_LANGUAGE
    trigger_scope: str = DEFAULT_TRIGGER_SCOPE
    scope_paths: tuple[str, ...] = ()
    retry_count: int = 0
    models: list[ModelProfile] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Any) -> "PluginConfig":
        raw = data if isinstance(data, dict) else {}
        mode = _clean_text(raw.get("mode")) or DEFAULT_MODE
        if mode not in VALID_MODES:
            mode = DEFAULT_MODE
        language = _clean_text(raw.get("language")).lower() or DEFAULT_LANGUAGE
        if language not in VALID_LANGUAGES:
            language = DEFAULT_LANGUAGE
        trigger_scope = _clean_text(raw.get("trigger_scope")).lower() or DEFAULT_TRIGGER_SCOPE
        if trigger_scope not in VALID_TRIGGER_SCOPES:
            trigger_scope = DEFAULT_TRIGGER_SCOPE
        retry_count = max(0, min(MAX_RETRY_COUNT, _as_int(raw.get("retry_count"), 0)))

        raw_models = raw.get("models")
        models: list[ModelProfile] = []
        if isinstance(raw_models, list):
            for item in raw_models[:MAX_MODELS]:
                if isinstance(item, dict):
                    models.append(ModelProfile.from_dict(item))

        return cls(
            enabled=_as_bool(raw.get("enabled"), default=False),
            mode=mode,
            language=language,
            trigger_scope=trigger_scope,
            scope_paths=normalize_scope_paths(raw.get("scope_paths")),
            retry_count=retry_count,
            models=models,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "mode": self.mode,
            "language": self.language,
            "trigger_scope": self.trigger_scope,
            "scope_paths": list(self.scope_paths),
            "retry_count": int(self.retry_count),
            "models": [model.to_dict() for model in self.models],
        }

    def enabled_models(self) -> list[ModelProfile]:
        """返回按原顺序排列、且启用并配置完整的模型。"""
        return [model for model in self.models if model.enabled and model.is_complete]

    def has_enabled_model(self) -> bool:
        return bool(self.enabled_models())

    def is_ready(self) -> bool:
        """当前配置是否允许插件接管识别入口。"""
        return bool(self.enabled and self.enabled_models())

    def validation_messages(self) -> list[str]:
        """返回保存/运行时可读的配置问题列表。"""
        messages: list[str] = []
        if not self.models:
            messages.append("至少添加一个模型。")
        elif not self.enabled_models():
            messages.append("至少启用一个填写了 Base URL 和模型 ID 的模型。")
        for index, model in enumerate(self.models, start=1):
            if not model.enabled:
                continue
            if not is_valid_base_url(model.base_url):
                messages.append(f"第 {index} 个模型缺少合法的 http(s) Base URL。")
            if not model.model:
                messages.append(f"第 {index} 个模型缺少模型 ID。")
            if not model.api_key and model.base_url.startswith("https://"):
                messages.append(f"第 {index} 个模型未填 API Key；如为无鉴权本地端点可忽略。")
        return messages


def default_config_dict() -> dict[str, Any]:
    """配置页空白状态使用的默认值。"""
    return PluginConfig().to_dict()
