"""
模型提供商预设与联网搜索请求参数。

每家服务商的联网搜索开启方式不同（tools / web_search_options / enable_search），
选择提供商后由本模块统一生成 Chat Completions 的附加请求字段。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ProviderPreset:
    """一个模型提供商的默认地址与联网搜索参数。"""

    id: str
    label: str
    base_url: str
    web_search_supported: bool = False
    web_search_params: dict[str, Any] = field(default_factory=dict)
    no_response_format_on_search: bool = False
    hint: str = ""
    editable_base_url: bool = False


PROVIDERS: dict[str, ProviderPreset] = {
    "deepseek": ProviderPreset(
        id="deepseek",
        label="DeepSeek（deepseek.com）",
        base_url="https://api.deepseek.com/v1",
        web_search_supported=True,
        web_search_params={
            "tools": [
                {"type": "deepseek_web_search"},
                {"type": "deepseek_read_url"},
            ]
        },
        no_response_format_on_search=True,
        hint="需使用支持联网工具的模型（如 deepseek-flash）；开启搜索时不能传 response_format。",
    ),
    "zhipu": ProviderPreset(
        id="zhipu",
        label="智谱 BigModel（bigmodel.cn）",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        web_search_supported=True,
        web_search_params={
            "tools": [
                {
                    "type": "web_search",
                    "web_search": {
                        "enable": True,
                        "search_engine": "search_pro",
                        "search_result": True,
                        "count": 5,
                    },
                }
            ]
        },
        no_response_format_on_search=True,
        hint="通过 tools.web_search 开启对话联网搜索，需模型支持该工具。",
    ),
    "openai": ProviderPreset(
        id="openai",
        label="OpenAI（api.openai.com）",
        base_url="https://api.openai.com/v1",
        web_search_supported=True,
        web_search_params={"web_search_options": {"search_context_size": "medium"}},
        no_response_format_on_search=True,
        hint="仅搜索模型（如 gpt-5-search-api）支持 web_search_options。",
    ),
    "dashscope": ProviderPreset(
        id="dashscope",
        label="阿里云百炼 / 通义千问（dashscope）",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        web_search_supported=True,
        web_search_params={
            "enable_search": True,
            "search_options": {"search_strategy": "agent"},
        },
        no_response_format_on_search=True,
        hint="Chat Completions 使用 enable_search + search_options.search_strategy=agent。",
    ),
    "moonshot": ProviderPreset(
        id="moonshot",
        label="Kimi / Moonshot（moonshot.cn）",
        base_url="https://api.moonshot.cn/v1",
        web_search_supported=True,
        web_search_params={
            "tools": [
                {"type": "builtin_function", "function": {"name": "$web_search"}}
            ]
        },
        no_response_format_on_search=True,
        hint="内置 $web_search 工具，需模型支持；Kimi 官方已建议新接入改用独立搜索 API。",
    ),
    "custom": ProviderPreset(
        id="custom",
        label="自定义（OpenAI 兼容）",
        base_url="",
        web_search_supported=False,
        hint="自行填写 Base URL；不附加联网搜索参数。",
        editable_base_url=True,
    ),
}

PROVIDER_OPTIONS: list[dict[str, Any]] = [
    {
        "title": preset.label,
        "value": preset.id,
        "subtitle": preset.base_url or "自定义地址",
    }
    for preset in PROVIDERS.values()
]


def get_provider(provider_id: Any) -> ProviderPreset:
    """按 ID 返回提供商预设；未知值回退为自定义。"""
    key = str(provider_id or "").strip().lower()
    if key in {"zhipu", "bigmodel"}:
        key = "zhipu"
    elif key in {"qwen", "dashscope", "aliyun"}:
        key = "dashscope"
    elif key in {"kimi", "moonshot"}:
        key = "moonshot"
    return PROVIDERS.get(key, PROVIDERS["custom"])


def resolve_base_url(provider_id: Any, configured_base_url: str = "") -> str:
    """返回最终请求使用的 Base URL。"""
    preset = get_provider(provider_id)
    if preset.editable_base_url:
        return configured_base_url.strip()
    return preset.base_url


def web_search_extra_params(provider_id: Any, enabled: bool) -> dict[str, Any]:
    """按提供商与开关返回需要合并进请求体的联网搜索参数。"""
    preset = get_provider(provider_id)
    if not enabled or not preset.web_search_supported:
        return {}
    return dict(preset.web_search_params)
