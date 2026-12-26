"""
115 STRM 同步助手配置模型（纯 Python，便于单元测试）。
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

DIRECTION_CLOUD_TO_LOCAL = "cloud_to_local"
DIRECTION_LOCAL_TO_CLOUD = "local_to_cloud"
VALID_DIRECTIONS = (DIRECTION_CLOUD_TO_LOCAL, DIRECTION_LOCAL_TO_CLOUD)
DEFAULT_LANGUAGE = "zh"
MAX_INSTANCES = 50
# 默认不含 iso：STRM 是单文件 URL，无法让播放器挂载 ISO 内的 BDMV 结构
DEFAULT_MEDIA_EXT = (
    "mp4,mkv,ts,rmvb,avi,mov,mpeg,mpg,wmv,3gp,asf,m4v,flv,m2ts,tp,f4v"
)
DEFAULT_LOCAL_EXT = "strm,srt,ass,ssa,sub,idx,sup,vtt,mka,flac,ac3,dts,aac,opus,nfo,xml,jpg,jpeg,png,webp"
FIXED_LOCAL_EXT = "strm"
DEFAULT_BLACKLIST: tuple[str, ...] = ()
TEMPLATE_DEFAULT_MEDIA_EXT = frozenset("mp4,mkv,ts,rmvb,avi,mov,mpeg,mpg,wmv,3gp,asf,m4v,flv,m2ts,strm,tp,f4v".split(","))
BLURAY_SKIP = "skip"
BLURAY_LARGEST_M2TS = "largest_m2ts"
VALID_BLURAY_MODES = (BLURAY_SKIP, BLURAY_LARGEST_M2TS)


def clean_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on", "y"}:
        return True
    if text in {"0", "false", "no", "off", "n", "", "none"}:
        return False
    return default


def as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def split_extensions(value: Any, default: str = "") -> tuple[str, ...]:
    """扩展名列表兼容逗号/空格/换行字符串或数组，统一为小写无点形式。"""
    if isinstance(value, (list, tuple, set)):
        parts = [str(item) for item in value]
    elif value is None or value == "":
        parts = default.split(",") if default else []
    else:
        parts = str(value).replace("\n", ",").replace(" ", ",").split(",")
    result: list[str] = []
    for part in parts:
        ext = part.strip().lower().lstrip(".")
        if ext and ext not in result:
            result.append(ext)
    return tuple(result)


def split_lines(value: Any) -> tuple[str, ...]:
    if isinstance(value, (list, tuple, set)):
        parts = [str(item) for item in value]
    elif value is None:
        return ()
    else:
        parts = str(value).splitlines()
    result: list[str] = []
    for part in parts:
        text = part.strip()
        if text and text not in result:
            result.append(text)
    return tuple(result)


def normalize_local_path(value: Any) -> str:
    text = clean_text(value).replace("\\", "/")
    if not text:
        return ""
    if text != "/":
        text = text.rstrip("/")
    return text


def normalize_cloud_path(value: Any) -> str:
    text = clean_text(value).replace("\\", "/")
    if not text:
        return ""
    if not text.startswith("/"):
        text = "/" + text
    if text != "/":
        text = text.rstrip("/")
    # 合并重复斜杠；不解析 ..，由路径校验在同步时拒绝越界相对路径。
    while "//" in text:
        text = text.replace("//", "/")
    return text


def path_contains(base: str, candidate: str) -> bool:
    """判断目录 base 是否包含 candidate（包含自身）；仅用于实例来源冲突检测。"""
    left = clean_text(base).replace("\\", "/").rstrip("/") or "/"
    right = clean_text(candidate).replace("\\", "/").rstrip("/") or "/"
    if left == "/":
        return right.startswith("/")
    return right == left or right.startswith(left + "/")


@dataclass
class SyncInstance:
    """一个独立的同步实例，只有一个方向。"""

    id: str = ""
    name: str = ""
    enabled: bool = True
    direction: str = DIRECTION_CLOUD_TO_LOCAL
    source_path: str = ""
    target_path: str = ""
    start_time: int = 0

    @classmethod
    def from_dict(cls, data: Any, index: int = 0) -> "SyncInstance":
        if not isinstance(data, dict):
            return cls(id=f"instance-{index + 1}", enabled=False)
        direction = clean_text(data.get("direction"))
        if direction not in VALID_DIRECTIONS:
            direction = DIRECTION_CLOUD_TO_LOCAL
        instance_id = clean_text(data.get("id")) or f"instance-{index + 1}"
        if direction == DIRECTION_CLOUD_TO_LOCAL:
            source_path = normalize_cloud_path(data.get("source_path"))
            target_path = normalize_local_path(data.get("target_path"))
        else:
            source_path = normalize_local_path(data.get("source_path"))
            target_path = normalize_cloud_path(data.get("target_path"))
        start = max(0, as_int(data.get("start_time"), 0))
        return cls(
            id=instance_id,
            name=clean_text(data.get("name")) or f"同步实例 {index + 1}",
            enabled=as_bool(data.get("enabled"), True),
            direction=direction,
            source_path=source_path,
            target_path=target_path,
            start_time=start,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "enabled": bool(self.enabled),
            "direction": self.direction,
            "source_path": self.source_path,
            "target_path": self.target_path,
            "start_time": int(self.start_time),
        }

    def validate(self) -> list[str]:
        errors: list[str] = []
        if self.direction not in VALID_DIRECTIONS:
            errors.append("方向无效")
        if not self.source_path:
            errors.append("来源文件夹为空")
        if not self.target_path:
            errors.append("目标文件夹为空")
        if self.direction == DIRECTION_CLOUD_TO_LOCAL:
            if self.source_path and not self.source_path.startswith("/"):
                errors.append("115 来源文件夹必须是 / 开头的绝对路径")
            if self.target_path and not self.target_path.startswith("/"):
                errors.append("本地目标文件夹必须是绝对路径")
        else:
            if self.target_path and not self.target_path.startswith("/"):
                errors.append("115 目标文件夹必须是 / 开头的绝对路径")
        if self.start_time < 0:
            errors.append("起始更新时间不能为负数")
        return errors


@dataclass
class PluginConfig:
    """插件全局配置。"""

    enabled: bool = False
    notify_enabled: bool = False
    notify_language: str = DEFAULT_LANGUAGE
    storage_id: str = ""

    scrape_enabled: bool = False
    # 全局监听 MP TransferComplete 成功事件；按事件目录匹配来源实例（最长前缀优先）。
    mp_transfer_listen: bool = False
    # 115 保留的文件类型（云→本地时生成 STRM；本地→115 时上传）
    cloud_extensions: tuple[str, ...] = split_extensions(DEFAULT_MEDIA_EXT)
    # 本地保留的文件类型（strm 固定；其余作为同目录附件下载，不参与上传回环）
    local_extensions: tuple[str, ...] = split_extensions(DEFAULT_LOCAL_EXT)
    blacklist: tuple[str, ...] = DEFAULT_BLACKLIST
    min_file_size: int = 0
    bluray_mode: str = BLURAY_SKIP

    url_format: str = "pickcode"
    url_encode: bool = False
    filename_template_enabled: bool = False
    filename_template: str = ""
    filename_template_custom: str = ""
    moviepilot_address: str = ""

    instances: list[SyncInstance] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Any) -> "PluginConfig":
        raw = data if isinstance(data, dict) else {}
        language = clean_text(raw.get("notify_language")).lower() or DEFAULT_LANGUAGE
        if language not in {"zh", "en"}:
            language = DEFAULT_LANGUAGE
        raw_instances = raw.get("instances")
        legacy_mp_listen = bool(
            isinstance(raw_instances, list)
            and any(isinstance(item, dict) and as_bool(item.get("mp_target"), False) for item in raw_instances)
        )
        instances: list[SyncInstance] = []
        if isinstance(raw_instances, list):
            for index, item in enumerate(raw_instances[:MAX_INSTANCES]):
                instances.append(SyncInstance.from_dict(item, index))
        url_format = clean_text(raw.get("url_format")) or "pickcode"
        if url_format not in {"pickcode", "pickname"}:
            url_format = "pickcode"
        bluray_mode = clean_text(raw.get("bluray_mode")).lower() or BLURAY_SKIP
        if bluray_mode not in VALID_BLURAY_MODES:
            bluray_mode = BLURAY_SKIP
        if "cloud_extensions" in raw:
            cloud_extensions = split_extensions(raw.get("cloud_extensions"), DEFAULT_MEDIA_EXT)
        else:
            cloud_extensions = split_extensions(raw.get("media_extensions"), DEFAULT_MEDIA_EXT)
        if "local_extensions" in raw:
            local_extensions = split_extensions(raw.get("local_extensions"), DEFAULT_LOCAL_EXT)
        elif "sync_sidecars" in raw and not as_bool(raw.get("sync_sidecars"), False):
            # 旧版关闭了附件同步：迁移时只保留固定的 strm，不要擅自开始下载附件。
            local_extensions = (FIXED_LOCAL_EXT,)
        else:
            legacy_local = [
                *split_extensions(raw.get("subtitle_extensions")),
                *split_extensions(raw.get("audio_extensions")),
                *split_extensions(raw.get("metadata_extensions")),
            ]
            if legacy_local:
                local_extensions = tuple(["strm", *[ext for ext in legacy_local if ext != "strm"]])
            else:
                local_extensions = split_extensions(DEFAULT_LOCAL_EXT)
        if FIXED_LOCAL_EXT not in local_extensions:
            local_extensions = (FIXED_LOCAL_EXT, *local_extensions)
        return cls(
            enabled=as_bool(raw.get("enabled"), False),
            notify_enabled=as_bool(raw.get("notify_enabled"), False),
            notify_language=language,
            storage_id=clean_text(raw.get("storage_id")),
            scrape_enabled=as_bool(raw.get("scrape_enabled"), False),
            mp_transfer_listen=(
                as_bool(raw.get("mp_transfer_listen"), False)
                if "mp_transfer_listen" in raw else legacy_mp_listen
            ),
            cloud_extensions=cloud_extensions,
            local_extensions=local_extensions,
            blacklist=split_lines(raw.get("blacklist")),
            min_file_size=max(0, as_int(raw.get("min_file_size"), 0)),
            bluray_mode=bluray_mode,
            url_format=url_format,
            url_encode=as_bool(raw.get("url_encode"), False),
            filename_template_enabled=as_bool(raw.get("filename_template_enabled"), False),
            filename_template=clean_text(raw.get("filename_template")),
            filename_template_custom=clean_text(raw.get("filename_template_custom")),
            moviepilot_address=clean_text(raw.get("moviepilot_address")),
            instances=instances,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "notify_enabled": bool(self.notify_enabled),
            "notify_language": self.notify_language,
            "storage_id": self.storage_id,
            "scrape_enabled": bool(self.scrape_enabled),
            "mp_transfer_listen": bool(self.mp_transfer_listen),
            "cloud_extensions": ",".join(self.cloud_extensions),
            "local_extensions": ",".join(self.local_extensions),
            "blacklist": "\n".join(self.blacklist),
            "min_file_size": int(self.min_file_size),
            "bluray_mode": self.bluray_mode,
            "url_format": self.url_format,
            "url_encode": bool(self.url_encode),
            "filename_template_enabled": bool(self.filename_template_enabled),
            "filename_template": self.filename_template,
            "filename_template_custom": self.filename_template_custom,
            "moviepilot_address": self.moviepilot_address,
            "instances": [item.to_dict() for item in self.instances],
        }

    def clone(self) -> "PluginConfig":
        return PluginConfig.from_dict(copy.deepcopy(self.to_dict()))

    def enabled_instances(self) -> list[SyncInstance]:
        return [item for item in self.instances if item.enabled and item.source_path and item.target_path]

    def validation_messages(self) -> list[str]:
        messages: list[str] = []
        seen: set[str] = set()
        for instance in self.instances:
            if instance.id in seen:
                messages.append(f"同步实例 ID 重复：{instance.id}")
            seen.add(instance.id)
            if instance.enabled:
                for error in instance.validate():
                    messages.append(f"{instance.name}：{error}")
        if len(self.instances) > MAX_INSTANCES:
            messages.append(f"同步实例最多 {MAX_INSTANCES} 个")
        cloud = {ext.lower() for ext in self.cloud_extensions}
        local = {ext.lower() for ext in self.local_extensions}
        overlap = sorted(cloud & local)
        if overlap:
            messages.append(
                "扩展名不能同时保留在 115 和本地：" + ", ".join(overlap)
            )
        if not cloud:
            messages.append("115 保留的文件类型不能为空")
        if "strm" not in local:
            messages.append("本地保留的文件类型必须包含 strm")
        for direction in VALID_DIRECTIONS:
            scoped = [item for item in self.instances if item.direction == direction and item.source_path]
            for index, first in enumerate(scoped):
                for second in scoped[index + 1:]:
                    if path_contains(first.source_path, second.source_path) or path_contains(second.source_path, first.source_path):
                        messages.append(
                            f"实例来源目录不能有包含关系：{first.name}（{first.source_path}）"
                            f" 与 {second.name}（{second.source_path}）"
                        )
        return messages


def default_config_dict() -> dict[str, Any]:
    return PluginConfig().to_dict()
