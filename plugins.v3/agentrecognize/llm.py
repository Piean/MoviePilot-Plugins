"""
OpenAI 兼容 Chat Completions 客户端。

插件只依赖宿主已有的 httpx2；单元测试可注入 transport 而不访问网络。
"""
from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from .config import ModelProfile, is_valid_base_url, normalize_base_url
from .prompts import build_messages
from .providers import web_search_extra_params

Transport = Callable[[str, dict[str, str], dict[str, Any], float], Awaitable[tuple[int, dict[str, str], Any]]]


class ModelCallError(RuntimeError):
    """一次模型 API 调用失败。"""

    def __init__(
        self,
        message: str,
        *,
        kind: str = "error",
        status: Optional[int] = None,
        retry_after: Optional[float] = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.retry_after = retry_after
        self.retryable = retryable


@dataclass
class ChatCompletion:
    content: str
    usage: dict[str, int] = field(default_factory=dict)
    status: int = 200


def _safe_json_body(body: Any) -> Any:
    if isinstance(body, (dict, list)):
        return body
    if isinstance(body, (bytes, bytearray)):
        try:
            return json.loads(bytes(body).decode("utf-8", errors="replace"))
        except Exception:
            return body.decode("utf-8", errors="replace")[:800]
    return body


def _error_detail(body: Any) -> str:
    body = _safe_json_body(body)
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("type") or error.get("code")
            if message:
                return str(message)[:600]
        if isinstance(error, str):
            return error[:600]
        for key in ("message", "detail"):
            if body.get(key):
                return str(body[key])[:600]
    if isinstance(body, str):
        return body.strip()[:600]
    try:
        return json.dumps(body, ensure_ascii=False)[:600]
    except Exception:
        return str(body)[:600]


def _parse_retry_after(headers: dict[str, str]) -> Optional[float]:
    raw = headers.get("retry-after") if headers else None
    if raw is None:
        return None
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if value < 0:
        return None
    return min(value, 30.0)


async def _default_transport(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: float,
) -> tuple[int, dict[str, str], Any]:
    """使用宿主已装的 httpx2 发起请求。"""
    try:
        import httpx2  # type: ignore
    except Exception as exc:  # noqa: BLE001
        raise ModelCallError(f"缺少 httpx2 依赖：{exc}", kind="client_missing", retryable=False) from exc

    try:
        async with httpx2.AsyncClient(
            timeout=httpx2.Timeout(timeout),
            follow_redirects=False,
        ) as client:
            response = await client.post(url, headers=headers, json=payload)
    except Exception as exc:  # noqa: BLE001 - 统一转成模型调用错误
        raise ModelCallError(
            f"模型请求失败（{type(exc).__name__}）：{str(exc)[:300]}",
            kind="network",
        ) from exc

    response_headers: dict[str, str] = {}
    raw_headers = getattr(response, "headers", {}) or {}
    try:
        for key, value in raw_headers.items():
            response_headers[str(key).lower()] = str(value)
    except Exception:
        pass

    try:
        body = response.json()
    except Exception:
        body = getattr(response, "text", "")
    return int(getattr(response, "status_code", 0) or 0), response_headers, body


def _extract_content(body: Any) -> str:
    body = _safe_json_body(body)
    if not isinstance(body, dict):
        raise ModelCallError("模型响应不是 JSON object", kind="invalid_response", retryable=True)
    if body.get("error"):
        raise ModelCallError(
            f"模型返回错误：{_error_detail(body)}",
            kind="provider_error",
            retryable=True,
        )
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ModelCallError("模型响应缺少 choices", kind="invalid_response", retryable=True)
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        raise ModelCallError("模型响应缺少 message", kind="invalid_response", retryable=True)
    content = message.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
            elif isinstance(item, str):
                parts.append(item)
        content = "".join(parts)
    if not isinstance(content, str) or not content.strip():
        raise ModelCallError("模型返回空内容", kind="empty_response", retryable=True)
    return content


def _extract_usage(body: Any) -> dict[str, int]:
    body = _safe_json_body(body)
    usage = body.get("usage") if isinstance(body, dict) else None
    if not isinstance(usage, dict):
        return {}
    result: dict[str, int] = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = usage.get(key)
        if isinstance(value, int):
            result[key] = value
    return result


class _ConcurrencyLimiter:
    """跨事件循环/线程共享的简单异步并发上限。"""

    def __init__(self, limit: int = 2) -> None:
        self._semaphore = threading.BoundedSemaphore(max(1, int(limit)))

    async def __aenter__(self) -> "_ConcurrencyLimiter":
        while not self._semaphore.acquire(blocking=False):
            await asyncio.sleep(0.05)
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._semaphore.release()


class OpenAICompatibleClient:
    """按模型配置调用 OpenAI 兼容 /chat/completions。"""

    def __init__(
        self,
        *,
        timeout: float = 60.0,
        transport: Optional[Transport] = None,
        messages_builder: Callable[[dict[str, Any], str], list[dict[str, str]]] = build_messages,
        max_concurrency: int = 2,
    ) -> None:
        self._timeout = float(timeout)
        self._transport = transport
        self._messages_builder = messages_builder
        self._limiter = _ConcurrencyLimiter(max_concurrency)

    def build_request_messages(self, meta_payload: dict[str, Any], language: str) -> list[dict[str, str]]:
        return self._messages_builder(meta_payload, language)

    async def _send(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        timeout: float,
    ) -> tuple[int, dict[str, str], Any]:
        transport = self._transport or _default_transport
        try:
            return await asyncio.wait_for(
                transport(url, headers, payload, timeout),
                timeout=timeout + 2.0,
            )
        except asyncio.TimeoutError as exc:
            raise ModelCallError("模型请求超时", kind="timeout", retryable=True) from exc
        except ModelCallError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ModelCallError(
                f"模型请求异常（{type(exc).__name__}）：{str(exc)[:300]}",
                kind="network",
                retryable=True,
            ) from exc

    async def _post_with_response_format(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        timeout: float,
        extra_params: dict[str, Any],
    ) -> tuple[int, dict[str, str], Any, Any]:
        base_payload = dict(payload)
        base_payload.update(extra_params)
        if extra_params:
            # 开启联网搜索时各家服务商普遍不允许 response_format；依赖提示词保证 JSON 输出。
            status, response_headers, body = await self._send(url, headers, base_payload, timeout)
            return status, response_headers, body, base_payload

        payload_with_format = dict(base_payload)
        payload_with_format["response_format"] = {"type": "json_object"}
        status, response_headers, body = await self._send(url, headers, payload_with_format, timeout)
        if status == 400:
            # 某些 OpenAI 兼容代理不接受 response_format；去掉后重发一次，不计模型重试。
            status, response_headers, body = await self._send(url, headers, base_payload, timeout)
        return status, response_headers, body, payload_with_format

    async def complete_json(
        self,
        profile: ModelProfile,
        messages: list[dict[str, str]],
    ) -> ChatCompletion:
        """调用一个模型并返回其文本内容及 usage；不解析业务 JSON。"""
        if not is_valid_base_url(profile.base_url):
            raise ModelCallError("模型配置的 Base URL 不合法", kind="config", retryable=False)
        if not profile.model:
            raise ModelCallError("模型配置缺少模型 ID", kind="config", retryable=False)

        url = normalize_base_url(profile.base_url) + "/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if profile.api_key:
            headers["Authorization"] = f"Bearer {profile.api_key}"
        payload: dict[str, Any] = {
            "model": profile.model,
            "messages": messages,
            "stream": False,
        }
        extra_params = web_search_extra_params(
            getattr(profile, "provider", "custom"),
            bool(getattr(profile, "web_search", False)),
        )
        raw_timeout = getattr(profile, "timeout_seconds", None)
        try:
            timeout = float(raw_timeout if raw_timeout is not None else 60)
        except (TypeError, ValueError):
            timeout = 60.0
        timeout = max(1.0, min(600.0, timeout))

        try:
            async with self._limiter:
                status, response_headers, body, _ = await self._post_with_response_format(
                    url, headers, payload, timeout, extra_params
                )
        except ModelCallError:
            raise

        if status < 200 or status >= 300:
            detail = _error_detail(body)
            if status in {401, 403}:
                kind = "auth"
            elif status == 404:
                kind = "not_found"
            elif status == 429:
                kind = "rate_limit"
            elif status >= 500:
                kind = "server"
            elif status == 400:
                kind = "bad_request"
            else:
                kind = "http"
            raise ModelCallError(
                f"模型 HTTP {status}：{detail}",
                kind=kind,
                status=status,
                retry_after=_parse_retry_after(response_headers),
                retryable=True,
            )

        content = _extract_content(body)
        return ChatCompletion(content=content, usage=_extract_usage(body), status=status)
