"""
STRM URL / 文件名格式化。

支持默认 pickcode/pickname URL，以及原 115 STRM 助手风格的 Jinja2
模板（有 Jinja2 时）或简单 {{ 变量 | 过滤器 }} 兼容模式。
"""
from __future__ import annotations

import posixpath
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

INVALID_FILENAME_CHARS = set('\\/:*?"<>|')
_EXPR_RE = re.compile(r"\{\{\s*(.*?)\s*\}\}")


def _sanitize(value: Any) -> str:
    text = str(value or "")
    return "".join("_" if ch in INVALID_FILENAME_CHARS else ch for ch in text)


def _apply_filter(value: Any, spec: str) -> str:
    text = str(value if value is not None else "")
    name = spec.strip()
    if name == "upper":
        return text.upper()
    if name == "lower":
        return text.lower()
    if name == "urlencode":
        return quote(text, safe="")
    if name == "path_encode":
        return quote(text, safe="/")
    if name == "sanitize":
        return _sanitize(text)
    return text


def _fallback_render(template: str, variables: dict[str, Any]) -> str:
    def replace(match: re.Match[str]) -> str:
        expression = match.group(1)
        pieces = [piece.strip() for piece in expression.split("|")]
        if not pieces:
            return ""
        key = pieces[0].strip()
        if key.startswith(("'", '"')) and key.endswith(("'", '"')):
            value: Any = key[1:-1]
        else:
            value = variables.get(key, "")
        for piece in pieces[1:]:
            value = _apply_filter(value, piece)
        return str(value)

    return _EXPR_RE.sub(replace, template)


def render_template(template: str, variables: dict[str, Any]) -> str:
    """优先使用宿主已有的 Jinja2；不存在时支持简单变量+过滤器模板。"""
    if not template:
        return ""
    try:
        from jinja2 import Environment  # type: ignore
    except Exception:
        return _fallback_render(template, variables)

    env = Environment(autoescape=False, trim_blocks=True, lstrip_blocks=True)
    env.filters.update(
        upper=lambda v: str(v or "").upper(),
        lower=lambda v: str(v or "").lower(),
        urlencode=lambda v: quote(str(v or ""), safe=""),
        path_encode=lambda v: quote(str(v or ""), safe="/"),
        sanitize=_sanitize,
    )
    try:
        return env.from_string(template).render(**variables)
    except Exception:
        return ""


def _parse_custom_rules(text: str) -> list[tuple[set[str], str]]:
    rules: list[tuple[set[str], str]] = []
    for line in (text or "").splitlines():
        if "=>" not in line:
            continue
        exts, template = line.split("=>", 1)
        ext_set = {ext.strip().lower().lstrip(".") for ext in exts.split(",") if ext.strip()}
        if ext_set and template.strip():
            rules.append((ext_set, template.strip()))
    return rules


def pick_template(base: str, custom_rules: str, ext: str) -> str:
    for exts, template in _parse_custom_rules(custom_rules):
        if ext.lower().lstrip(".") in exts:
            return template
    return base


def _url_variables(pickcode: str, file_name: str, file_path: str, file_id: str, base_url: str) -> dict[str, Any]:
    return {
        "pickcode": pickcode,
        "file_name": file_name,
        "file_path": file_path,
        "file_id": file_id,
        "base_url": base_url,
    }


def build_strm_url(
    *,
    pickcode: str,
    file_name: str,
    file_path: str,
    file_id: str,
    base_url: str,
    url_format: str,
    url_encode: bool,
    url_template_enabled: bool,
    url_template: str,
    url_template_custom: str,
) -> str:
    """返回 STRM 文件内容（URL 文本）。"""
    ext = Path(file_name).suffix.lower().lstrip(".")
    if url_template_enabled:
        template = pick_template(url_template or "", url_template_custom, ext)
        rendered = render_template(
            template,
            _url_variables(pickcode, file_name, file_path, file_id, base_url),
        )
        if rendered:
            return rendered

    # 默认 URL：本插件的 302 跳转接口（只传 pickcode，不传 Cookie）
    base = (base_url or "").strip().rstrip("/")
    url = f"{base}?pickcode={pickcode}"
    if url_format == "pickname":
        name = quote(file_name) if url_encode else file_name
        url += f"&file_name={name}"
    return url


def build_strm_filename(
    *,
    file_name: str,
    file_path: str,
    file_id: str,
    template_enabled: bool,
    filename_template: str,
    filename_template_custom: str,
) -> str:
    """返回原始媒体文件名对应的本地 .strm 文件名。"""
    if template_enabled:
        ext = Path(file_name).suffix.lower().lstrip(".")
        template = pick_template(filename_template or "", filename_template_custom, ext)
        variables = {
            "file_name": file_name,
            "file_path": file_path,
            "file_stem": Path(file_name).stem,
            "file_suffix": Path(file_name).suffix,
            "file_id": file_id,
            "ext": ext,
        }
        rendered = render_template(template, variables)
        if rendered:
            return rendered

    suffix = Path(file_name).suffix.lower()
    stem = Path(file_name).stem
    if suffix == ".iso":
        return f"{stem}.iso.strm"
    return f"{stem}.strm"


def classify_file(name: str, *, media_ext: set[str], sidecar_ext: set[str]) -> str:
    ext = Path(name).suffix.lower().lstrip(".")
    if ext in media_ext:
        return "media"
    if ext in sidecar_ext:
        return "sidecar"
    return ""


def is_temp_cloud_path(path: str) -> bool:
    """跳过 MP 整理临时目录、115 临时文件等中间产物。"""
    parts = [part for part in posixpath.normpath(path).split("/") if part]
    if any(part.startswith("mp-transfer-") for part in parts):
        return True
    name = parts[-1] if parts else ""
    lower = name.lower()
    return lower.endswith((".part", ".tmp", ".downloading", ".partial")) or lower.startswith("~$")


def is_temp_local_name(name: str) -> bool:
    lower = name.lower()
    return lower.startswith(".") or lower.endswith((".part", ".tmp", ".downloading", ".partial"))
