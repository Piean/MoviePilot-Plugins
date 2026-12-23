"""
模型输出的规范化数据结构与校验。

这里的结构是插件内部合同，不等同于 MoviePilot 的完整 MediaInfo；
模型只提供候选身份与展示文本，最终媒体数据由 MP 精确 ID 识别返回。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

SOURCE_DOUBAN = "douban"
SOURCE_TMDB = "themoviedb"
SOURCE_ALIASES = {
    "douban": SOURCE_DOUBAN,
    "tmdb": SOURCE_TMDB,
    "themoviedb": SOURCE_TMDB,
}
TYPE_MOVIE = "movie"
TYPE_TV = "tv"
_IMDB_RE = re.compile(r"^tt\d+$", re.IGNORECASE)
_YEAR_RE = re.compile(r"\d{4}")


class ResponseValidationError(ValueError):
    """模型 JSON 不符合内部输出合同。"""


def _source_value(value: Any) -> Any:
    return getattr(value, "value", value)


def normalize_source(value: Any) -> Optional[str]:
    """把 MediaSource 枚举、别名或字符串规范为插件内部来源值。"""
    if value is None:
        return None
    raw = str(_source_value(value) or "").strip().lower()
    return SOURCE_ALIASES.get(raw)


def normalize_media_type(value: Any) -> Optional[str]:
    """把 MP / Agent / 模型常见的媒体类型写法规范为 movie / tv。"""
    raw_value = _source_value(value)
    if raw_value is None:
        return None
    raw = str(raw_value).strip().lower()
    if raw in {"movie", "film", "电影", "电影（movie）"}:
        return TYPE_MOVIE
    if raw in {"tv", "series", "show", "电视剧", "剧集", "电视剧（tv）"}:
        return TYPE_TV
    if raw in {"unknown", "未知", "none", "null", ""}:
        return None
    # 某些枚举使用 MediaType.MOVIE 之类的名称；统一按英文名兜底
    raw_name = str(getattr(value, "name", "") or "").strip().lower()
    if raw_name == "movie":
        return TYPE_MOVIE
    if raw_name == "tv":
        return TYPE_TV
    return None


def _clean_text(value: Any, *, limit: Optional[int] = None) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if limit is not None and len(text) > limit:
        return text[:limit]
    return text


def _as_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = int(value)
    except (TypeError, ValueError):
        return None
    return result


def _as_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


def _as_year(value: Any) -> Optional[str]:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    match = _YEAR_RE.search(text)
    return match.group(0) if match else None


def _as_media_id(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, float) and not value.is_integer():
        return ""
    text = str(value).strip()
    if not text.isdigit() or int(text) == 0:
        return ""
    return text


def _as_imdb_id(value: Any) -> Optional[str]:
    text = _clean_text(value)
    if not text or not _IMDB_RE.fullmatch(text):
        return None
    return text.lower()


def _as_text_list(value: Any, *, item_limit: int = 100) -> list[str]:
    """只接受字符串数组（也兼容对象中的 name/title），用于可选展示字段。"""
    if not isinstance(value, (list, tuple)):
        return []
    result: list[str] = []
    for item in value[:item_limit]:
        if isinstance(item, dict):
            item = item.get("name") or item.get("title")
        text = _clean_text(item, limit=300)
        if text and text not in result:
            result.append(text)
    return result


@dataclass
class SourceMediaInfo:
    """单个来源的模型候选 mediainfo（内部规范化结构）。"""

    media_source: str
    media_id: str
    type: str
    title: str
    original_title: Optional[str] = None
    year: Optional[str] = None
    season: Optional[int] = None
    episode_start: Optional[int] = None
    episode_end: Optional[int] = None
    imdb_id: Optional[str] = None
    overview: Optional[str] = None
    genres: list[str] = field(default_factory=list)
    countries: list[str] = field(default_factory=list)
    directors: list[str] = field(default_factory=list)
    actors: list[str] = field(default_factory=list)
    rating: Optional[float] = None
    number_of_seasons: Optional[int] = None
    number_of_episodes: Optional[int] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "media_source": self.media_source,
            "media_id": self.media_id,
            "type": self.type,
            "title": self.title,
            "original_title": self.original_title,
            "year": self.year,
            "season": self.season,
            "episode_start": self.episode_start,
            "episode_end": self.episode_end,
            "imdb_id": self.imdb_id,
            "overview": self.overview,
            "genres": list(self.genres),
            "countries": list(self.countries),
            "directors": list(self.directors),
            "actors": list(self.actors),
            "rating": self.rating,
            "number_of_seasons": self.number_of_seasons,
            "number_of_episodes": self.number_of_episodes,
        }

    def summary(self) -> dict[str, Any]:
        """状态页记录的短摘要（不包含长简介）。"""
        return {
            "media_source": self.media_source,
            "media_id": self.media_id,
            "type": self.type,
            "title": self.title,
            "year": self.year,
            "season": self.season,
            "episode_start": self.episode_start,
            "episode_end": self.episode_end,
            "imdb_id": self.imdb_id,
        }


@dataclass
class ModelRecognition:
    """一次模型响应中的双源候选及同一影视判定。"""

    same_media: bool
    douban: Optional[SourceMediaInfo]
    tmdb: Optional[SourceMediaInfo]
    comparison: str = ""

    def candidate_for(self, source: str) -> Optional[SourceMediaInfo]:
        if source == SOURCE_DOUBAN:
            return self.douban
        if source == SOURCE_TMDB:
            return self.tmdb
        return None


def _parse_source(
    payload: Any,
    expected_source: str,
    *,
    strict: bool,
) -> Optional[SourceMediaInfo]:
    if not isinstance(payload, dict):
        if strict:
            raise ResponseValidationError(f"缺少 {expected_source} 的 mediainfo 对象")
        return None

    source = normalize_source(payload.get("media_source") or expected_source)
    if strict and source != expected_source:
        raise ResponseValidationError(
            f"{expected_source} mediainfo 的 media_source 无效：{payload.get('media_source')!r}"
        )
    media_id = _as_media_id(payload.get("media_id"))
    media_type = normalize_media_type(payload.get("type"))
    title = _clean_text(payload.get("title"), limit=500)

    if strict:
        if not media_id:
            raise ResponseValidationError(f"{expected_source} mediainfo 缺少合法 media_id")
        if not media_type:
            raise ResponseValidationError(f"{expected_source} mediainfo 缺少合法 type")
        if not title:
            raise ResponseValidationError(f"{expected_source} mediainfo 缺少 title")

    if not (source and media_id and media_type and title):
        return None

    season = _as_int(payload.get("season"))
    episode_start = _as_int(payload.get("episode_start"))
    episode_end = _as_int(payload.get("episode_end"))
    if episode_end is None and episode_start is not None:
        episode_end = episode_start
    if season is not None and season < 0:
        if strict:
            raise ResponseValidationError(f"{expected_source} mediainfo 的 season 非法")
        season = None
    if episode_start is not None and episode_start < 0:
        if strict:
            raise ResponseValidationError(f"{expected_source} mediainfo 的 episode_start 非法")
        episode_start = None
        episode_end = None
    if episode_start is None:
        episode_end = None
    elif episode_end is not None and episode_end < episode_start:
        if strict:
            raise ResponseValidationError(f"{expected_source} mediainfo 的 episode_end 小于 episode_start")
        episode_end = episode_start

    # 电影没有季集；保留模型其他字段，但把季集视为空。
    if media_type == TYPE_MOVIE:
        season = None
        episode_start = None
        episode_end = None

    overview = _clean_text(payload.get("overview"), limit=4000) or None
    return SourceMediaInfo(
        media_source=source,
        media_id=media_id,
        type=media_type,
        title=title,
        original_title=_clean_text(payload.get("original_title"), limit=500) or None,
        year=_as_year(payload.get("year")),
        season=season,
        episode_start=episode_start,
        episode_end=episode_end,
        imdb_id=_as_imdb_id(payload.get("imdb_id")),
        overview=overview,
        genres=_as_text_list(payload.get("genres")),
        countries=_as_text_list(payload.get("countries")),
        directors=_as_text_list(payload.get("directors")),
        actors=_as_text_list(payload.get("actors")),
        rating=_as_float(payload.get("rating")),
        number_of_seasons=_as_int(payload.get("number_of_seasons")),
        number_of_episodes=_as_int(payload.get("number_of_episodes")),
    )


def parse_model_response(payload: Any) -> ModelRecognition:
    """
    解析并校验模型返回对象。

    `same_media` 必须是真实 JSON 布尔值。当它为 false 时，即使两个候选
    不完整也返回一个 false 的 ModelRecognition，让上层把它当作模型阶段失败。
    当它为 true 时，两份 mediainfo 必须完整且合法。
    """
    if not isinstance(payload, dict):
        raise ResponseValidationError("模型响应顶层必须是 JSON object")
    if "same_media" not in payload or type(payload.get("same_media")) is not bool:
        raise ResponseValidationError("模型响应缺少布尔值 same_media")

    same_media = bool(payload["same_media"])
    comparison = _clean_text(payload.get("comparison"), limit=800)
    douban = _parse_source(payload.get("douban"), SOURCE_DOUBAN, strict=same_media)
    tmdb = _parse_source(payload.get("tmdb"), SOURCE_TMDB, strict=same_media)
    if same_media and (douban is None or tmdb is None):
        raise ResponseValidationError("same_media=true 时必须提供完整的 douban 与 tmdb mediainfo")
    return ModelRecognition(
        same_media=same_media,
        douban=douban,
        tmdb=tmdb,
        comparison=comparison,
    )
