"""
模型顺序、全局重试与一次识别的编排。

约定：
- 模型阶段成功 = 合法 JSON + same_media=true + 当前来源候选完整；
- 只有模型阶段失败才重试当前模型 / 切换下一模型；
- 模型阶段成功后将精确 ID 交给 MP 一次；MP 识别失败不回到模型循环。
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Awaitable, Callable, Optional

from .config import ModelProfile, PluginConfig
from .llm import ChatCompletion, ModelCallError, OpenAICompatibleClient
from .prompts import extract_media_metadata, parse_json_object
from .schemas import (
    SOURCE_DOUBAN,
    SOURCE_TMDB,
    ModelRecognition,
    SourceMediaInfo,
    normalize_media_type,
    normalize_source,
    parse_model_response,
)

MPRunner = Callable[[ModelRecognition, SourceMediaInfo], Awaitable[Any]]
RecordSink = Callable[[dict[str, Any]], None]


class ModelAttemptError(Exception):
    """模型阶段的一次尝试失败（属于模型重试范围）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class RecognitionOutcome:
    """一次插件识别尝试的结果（含每次模型尝试的摘要记录）。"""

    success: bool = False
    handed_to_mp: bool = False
    reason: str = ""
    source: str = ""
    mediainfo: Any = None
    recognition: Optional[ModelRecognition] = None
    primary: Optional[SourceMediaInfo] = None
    model_index: int = 0
    model_label: str = ""
    attempt: int = 0
    model_calls: int = 0
    records: list[dict[str, Any]] = field(default_factory=list)


def _iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _short_text(value: Any, limit: int = 200) -> str:
    text = str(value or "").strip().replace("\n", " ")
    return text[:limit]


def _format_messages_for_log(messages: list[dict[str, Any]]) -> str:
    """把实际发送给模型的 messages 原样拼成可读日志（不含 API Key）。"""
    parts: list[str] = []
    for message in messages:
        role = str(message.get("role") or "")
        content = message.get("content")
        if not isinstance(content, str):
            try:
                content = json.dumps(content, ensure_ascii=False)
            except Exception:
                content = str(content)
        parts.append(f"[{role}]\n{content}")
    return "\n\n".join(parts)


def _format_recognition_for_log(recognition: Optional[ModelRecognition]) -> str:
    """把解析后的双源候选写成可读摘要。"""
    if recognition is None:
        return "（未解析出结构化结果）"
    lines = [
        f"same_media = {recognition.same_media}",
        f"comparison = {recognition.comparison or '（空）'}",
    ]
    for label, candidate in (("douban", recognition.douban), ("tmdb", recognition.tmdb)):
        if candidate is None:
            lines.append(f"{label} = （空）")
        else:
            lines.append(f"{label} = {json.dumps(candidate.summary(), ensure_ascii=False)}")
    return "\n".join(lines)


class RecognitionEngine:
    """执行模型识别与单次 MP 精确识别。"""

    def __init__(
        self,
        config: PluginConfig,
        client: OpenAICompatibleClient,
        *,
        logger: Any = None,
        record_sink: Optional[RecordSink] = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self._config = config
        self._client = client
        self._logger = logger
        self._record_sink = record_sink
        self._clock = clock
        self._sleep = sleep

    def _log(self, level: str, message: str) -> None:
        if self._logger is None:
            return
        func = getattr(self._logger, level, None) or getattr(self._logger, "info", None)
        if callable(func):
            try:
                func(message)
            except Exception:
                pass

    def _log_exchange(
        self,
        *,
        profile: ModelProfile,
        display_index: int,
        attempt: int,
        attempts_per_model: int,
        language: str,
        target: str,
        messages: list[dict[str, Any]],
    ) -> None:
        """在调用前打印完整提示词，便于核对模型收到的输入。"""
        self._log(
            "info",
            f"===== AgentRecognize 模型请求 | 优先级 {display_index} | {profile.public_label()} "
            f"| 模型 {profile.model} | 第 {attempt}/{attempts_per_model} 次 | "
            f"语言 {language} | 原生源 {target} | 提供商 {profile.provider} | "
            f"联网搜索 {profile.web_search} | 超时 {profile.timeout_seconds}s =====\n"
            + _format_messages_for_log(messages)
            + "\n===== 请求结束 =====",
        )

    def _log_response(
        self,
        *,
        profile: ModelProfile,
        attempt: int,
        raw: str,
        usage: dict[str, int],
        recognition: Optional[ModelRecognition],
    ) -> None:
        """打印模型原始返回与结构化解析结果。"""
        self._log(
            "info",
            f"===== AgentRecognize 模型原始返回 | {profile.public_label()} | 第 {attempt} 次 "
            f"| usage={json.dumps(usage, ensure_ascii=False)} =====\n"
            + raw
            + "\n----- 解析结果 -----\n"
            + _format_recognition_for_log(recognition)
            + "\n===== 返回结束 =====",
        )

    def _record(self, records: list[dict[str, Any]], record: dict[str, Any]) -> None:
        records.append(record)
        if self._record_sink is None:
            return
        try:
            self._record_sink(record)
        except Exception as exc:  # 历史记录失败不影响识别
            self._log("warning", f"保存最近记录失败：{exc}")

    @staticmethod
    def _candidate_summary(
        recognition: Optional[ModelRecognition],
    ) -> dict[str, Any]:
        if recognition is None:
            return {
                "same_media": None,
                "douban_id": "",
                "tmdb_id": "",
                "douban": {},
                "tmdb": {},
                "comparison": "",
            }
        return {
            "same_media": recognition.same_media,
            "douban_id": recognition.douban.media_id if recognition.douban else "",
            "tmdb_id": recognition.tmdb.media_id if recognition.tmdb else "",
            "douban": recognition.douban.summary() if recognition.douban else {},
            "tmdb": recognition.tmdb.summary() if recognition.tmdb else {},
            "comparison": _short_text(recognition.comparison, 300),
        }

    def _make_record(
        self,
        *,
        payload: dict[str, Any],
        target_source: str,
        profile: ModelProfile,
        model_index: int,
        attempt: int,
        duration_ms: int,
        status: str,
        reason: str,
        message: str,
        recognition: Optional[ModelRecognition] = None,
        usage: Optional[dict[str, int]] = None,
        mp_success: Optional[bool] = None,
        result_id: str = "",
    ) -> dict[str, Any]:
        summary = self._candidate_summary(recognition)
        record: dict[str, Any] = {
            "time": _iso_now(),
            "title": _short_text(
                payload.get("title") or payload.get("org_string") or "",
                limit=150,
            ),
            "source": target_source,
            "model_index": model_index,
            "model_name": profile.public_label(),
            "model_id": profile.model,
            "attempt": attempt,
            "max_attempts": 1 + self._config.retry_count,
            "status": status,
            "reason": reason,
            "message": _short_text(message, 400),
            "duration_ms": max(0, int(duration_ms)),
            "same_media": summary["same_media"],
            "douban_id": summary["douban_id"],
            "tmdb_id": summary["tmdb_id"],
            "douban": summary["douban"],
            "tmdb": summary["tmdb"],
            "comparison": summary["comparison"],
            "evidence": "model",
            "mp_success": mp_success,
            "result_id": result_id,
        }
        if usage:
            record["usage"] = {
                "prompt_tokens": int(usage.get("prompt_tokens", 0)),
                "completion_tokens": int(usage.get("completion_tokens", 0)),
                "total_tokens": int(usage.get("total_tokens", 0)),
            }
        return record

    @staticmethod
    def _retry_delay(
        profile: ModelProfile,
        attempt: int,
        previous_error: Optional[BaseException],
    ) -> float:
        if previous_error is None:
            return 0.0
        if isinstance(previous_error, ModelCallError):
            if previous_error.retry_after is not None:
                return min(3.0, max(0.0, float(previous_error.retry_after)))
            if previous_error.kind in {"network", "timeout", "rate_limit", "server"}:
                return min(3.0, 0.5 * max(1, attempt))
            return 0.0
        return 0.0

    async def identify(
        self,
        *,
        meta: Any,
        mtype: Any,
        media_source: Any,
        mp_runner: MPRunner,
    ) -> RecognitionOutcome:
        """依次调用已启用模型；成功产出双源结果后只调用 MP 一次。"""
        target = normalize_source(media_source)
        if target not in {SOURCE_DOUBAN, SOURCE_TMDB}:
            return RecognitionOutcome(reason="unsupported_source")

        cfg = self._config
        enabled_positions = [
            (index, profile)
            for index, profile in enumerate(cfg.models)
            if profile.enabled and profile.is_complete
        ]
        if not enabled_positions:
            return RecognitionOutcome(reason="no_enabled_model", source=target or "")

        payload = extract_media_metadata(meta)
        messages = self._client.build_request_messages(payload, cfg.language)
        self._log(
            "info",
            f"AgentRecognize 开始识别：源={target} 语言={cfg.language} 重试={cfg.retry_count} "
            f"启用模型数={len(enabled_positions)} 输入={json.dumps(payload, ensure_ascii=False)}",
        )
        requested_type = normalize_media_type(mtype)
        attempts_per_model = 1 + int(cfg.retry_count)
        records: list[dict[str, Any]] = []
        model_calls = 0
        last_reason = "no_enabled_model"
        last_model_index = 0
        last_model_label = ""
        last_attempt = 0

        for model_index, profile in enabled_positions:
            # model_index 对用户展示为原始数组中的 1-based 位置（含禁用项）
            display_index = model_index + 1
            previous_error: Optional[BaseException] = None
            for attempt in range(1, attempts_per_model + 1):
                if attempt > 1:
                    delay = self._retry_delay(profile, attempt - 1, previous_error)
                    if delay > 0:
                        try:
                            await self._sleep(delay)
                        except asyncio.CancelledError:
                            raise
                started = self._clock()
                usage: dict[str, int] = {}
                recognition: Optional[ModelRecognition] = None
                chat: Optional[ChatCompletion] = None
                last_model_index = display_index
                last_model_label = profile.public_label()
                last_attempt = attempt
                model_calls += 1
                try:
                    self._log_exchange(
                        profile=profile,
                        display_index=display_index,
                        attempt=attempt,
                        attempts_per_model=attempts_per_model,
                        language=cfg.language,
                        target=target,
                        messages=messages,
                    )
                    chat = await self._client.complete_json(profile, messages)
                    usage = dict(chat.usage or {})
                    parsed_payload = parse_json_object(chat.content)
                    recognition = parse_model_response(parsed_payload)
                    self._log_response(
                        profile=profile,
                        attempt=attempt,
                        raw=chat.content,
                        usage=usage,
                        recognition=recognition,
                    )
                    if not recognition.same_media:
                        raise ModelAttemptError(
                            "same_media_false",
                            f"模型判断豆瓣与 TMDB 不是同一影视：{recognition.comparison or '未给出理由'}",
                        )
                    primary = recognition.candidate_for(target)
                    if primary is None:
                        raise ModelAttemptError(
                            "missing_primary_candidate",
                            f"模型响应缺少 {target} 的来源候选",
                        )
                    if requested_type and primary.type != requested_type:
                        raise ModelAttemptError(
                            "type_mismatch",
                            f"模型候选类型 {primary.type} 与请求类型 {requested_type} 不一致",
                        )
                except asyncio.CancelledError:
                    raise
                except ModelCallError as exc:
                    previous_error = exc
                    duration = (self._clock() - started) * 1000.0
                    reason = "model_" + (exc.kind or "error")
                    last_reason = reason
                    record = self._make_record(
                        payload=payload,
                        target_source=target,
                        profile=profile,
                        model_index=display_index,
                        attempt=attempt,
                        duration_ms=int(duration),
                        status="failed",
                        reason=reason,
                        message=str(exc),
                        usage=usage,
                    )
                    self._record(records, record)
                    self._log(
                        "info",
                        f"{profile.public_label()} 第 {attempt}/{attempts_per_model} 次调用失败（{reason}）：{exc}",
                    )
                    if not exc.retryable:
                        break
                    continue
                except ModelAttemptError as exc:
                    previous_error = None
                    duration = (self._clock() - started) * 1000.0
                    last_reason = exc.code
                    record = self._make_record(
                        payload=payload,
                        target_source=target,
                        profile=profile,
                        model_index=display_index,
                        attempt=attempt,
                        duration_ms=int(duration),
                        status="failed",
                        reason=exc.code,
                        message=exc.message,
                        recognition=recognition,
                        usage=usage,
                    )
                    self._record(records, record)
                    self._log(
                        "info",
                        f"{profile.public_label()} 第 {attempt}/{attempts_per_model} 次未产出可信双源结果（{exc.code}）：{exc.message}",
                    )
                    continue
                except Exception as exc:  # 解析、schema 等模型输出问题
                    previous_error = None
                    duration = (self._clock() - started) * 1000.0
                    last_reason = "invalid_response"
                    self._log(
                        "warning",
                        f"模型响应解析失败，原始输出：\n{chat.content if chat is not None else '（无响应对象）'}",
                    )
                    record = self._make_record(
                        payload=payload,
                        target_source=target,
                        profile=profile,
                        model_index=display_index,
                        attempt=attempt,
                        duration_ms=int(duration),
                        status="failed",
                        reason=last_reason,
                        message=str(exc),
                        recognition=recognition,
                        usage=usage,
                    )
                    self._record(records, record)
                    self._log(
                        "warning",
                        f"{profile.public_label()} 第 {attempt}/{attempts_per_model} 次返回无效（invalid_response）：{exc}",
                    )
                    continue

                # 模型阶段成功：只调用 MP 一次；MP 失败不回到模型重试/切换。
                primary = recognition.candidate_for(target)
                assert primary is not None  # 上面已验证
                self._log(
                    "info",
                    f"{profile.public_label()} 判定双源同一影视：douban={recognition.douban.media_id if recognition.douban else ''}, "
                    f"tmdb={recognition.tmdb.media_id if recognition.tmdb else ''}",
                )
                mp_result: Any = None
                mp_error: Optional[BaseException] = None
                try:
                    mp_result = await mp_runner(recognition, primary)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - MP 失败不回模型循环
                    mp_error = exc
                    mp_result = None
                duration = (self._clock() - started) * 1000.0
                if mp_result is None:
                    message = (
                        f"MP 精确识别失败：{mp_error}"
                        if mp_error is not None
                        else "MP 精确识别未返回结果"
                    )
                    record = self._make_record(
                        payload=payload,
                        target_source=target,
                        profile=profile,
                        model_index=display_index,
                        attempt=attempt,
                        duration_ms=int(duration),
                        status="mp_failed",
                        reason="mp_recognize_failed",
                        message=message,
                        recognition=recognition,
                        usage=usage,
                        mp_success=False,
                        result_id=primary.media_id,
                    )
                    self._record(records, record)
                    self._log("warning", f"{profile.public_label()} 双源判定成功，但 {message}；交回 MP 规则，不再重试模型")
                    return RecognitionOutcome(
                        success=False,
                        handed_to_mp=True,
                        reason="mp_recognize_failed",
                        source=target,
                        recognition=recognition,
                        primary=primary,
                        model_index=display_index,
                        model_label=last_model_label,
                        attempt=attempt,
                        model_calls=model_calls,
                        records=records,
                    )

                record = self._make_record(
                    payload=payload,
                    target_source=target,
                    profile=profile,
                    model_index=display_index,
                    attempt=attempt,
                    duration_ms=int(duration),
                    status="success",
                    reason="ok",
                    message="模型双源判定成功，MP 精确识别成功",
                    recognition=recognition,
                    usage=usage,
                    mp_success=True,
                    result_id=primary.media_id,
                )
                self._record(records, record)
                return RecognitionOutcome(
                    success=True,
                    handed_to_mp=True,
                    reason="ok",
                    source=target,
                    mediainfo=mp_result,
                    recognition=recognition,
                    primary=primary,
                    model_index=display_index,
                    model_label=last_model_label,
                    attempt=attempt,
                    model_calls=model_calls,
                    records=records,
                )

        return RecognitionOutcome(
            success=False,
            handed_to_mp=False,
            reason=last_reason,
            source=target,
            model_index=last_model_index,
            model_label=last_model_label,
            attempt=last_attempt,
            model_calls=model_calls,
            records=records,
        )
