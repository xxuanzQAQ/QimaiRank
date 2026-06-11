"""Qimai iOS grossing rank query plugin."""

from __future__ import annotations

import re
import ssl
import json
import math
import time
import shlex
import base64
import asyncio
from html import escape
from typing import Any
from datetime import datetime, timezone, timedelta
from dataclasses import dataclass
from urllib.error import URLError, HTTPError
from urllib.parse import urlparse, urlencode
from http.cookiejar import CookieJar
from urllib.request import Request, ProxyHandler, HTTPCookieProcessor, build_opener

from gsuid_core.sv import SL, SV, Plugins
from gsuid_core.bot import Bot
from gsuid_core.logger import logger
from gsuid_core.models import Event
from gsuid_core.utils.html_render import render_html_to_bytes

from .config import get_proxy_url, get_qimai_cookie

QIMAI_FORCE_PREFIX = ["ls"]

if "QimaiRank" not in SL.plugins:
    Plugins(name="QimaiRank", force_prefix=QIMAI_FORCE_PREFIX, allow_empty_prefix=False)
sv_qimai_rank = SV("七麦畅销榜", priority=5)
if (
    sv_qimai_rank.plugins.prefix
    or sv_qimai_rank.plugins.force_prefix != QIMAI_FORCE_PREFIX
    or sv_qimai_rank.plugins.disable_force_prefix
    or sv_qimai_rank.plugins.allow_empty_prefix
):
    sv_qimai_rank.plugins.set(
        prefix=[],
        force_prefix=QIMAI_FORCE_PREFIX.copy(),
        disable_force_prefix=False,
        allow_empty_prefix=False,
    )

API_BASE = "https://api.qimai.cn"
API_PATH_TEMPLATE = "/rank/indexPlus/brand_id/{brand_id}"
RANK_PAGE_URL = (
    "https://www.qimai.cn/rank/index/country/{country}/brand/{brand}/"
    "device/iphone/genre/36/date/{date}"
)
SIGN_KEY_SOURCE = "qimai@2022&Technology"
SIGN_EPOCH = 1661224081041
PAGE_SIZE = 20
MAX_TOP_LIMIT = 100
MAX_COMPARE_ITEMS = 8
MAX_SEARCH_PAGES = 10
CACHE_TTL_SECONDS = 180
ICON_CACHE_TTL_SECONDS = 3600
MAX_ICON_BYTES = 512 * 1024
CHINA_TZ = timezone(timedelta(hours=8))
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36"
)


def _alias_pairs(groups: dict[str, tuple[str, ...]]) -> tuple[tuple[str, str], ...]:
    return tuple((alias, value) for value, aliases in groups.items() for alias in aliases)


DEFAULT_CHART_KEY = "grossing"
DEFAULT_COUNTRY_CODE = "cn"
RANK_CHARTS: dict[str, dict[str, str]] = {
    "grossing": {"brand": "grossing", "brand_id": "2", "label": "畅销榜"},
    "free": {"brand": "free", "brand_id": "1", "label": "免费榜"},
    "paid": {"brand": "paid", "brand_id": "0", "label": "付费榜"},
}
CHART_ALIASES = _alias_pairs(
    {
        "grossing": ("总畅销榜", "畅销总榜", "畅销榜", "畅销", "grossing", "收入榜"),
        "free": ("总免费榜", "免费榜", "免费", "free"),
        "paid": ("总付费榜", "付费榜", "付费", "paid"),
    }
)
COUNTRIES: dict[str, str] = {
    "cn": "中国",
    "us": "美国",
    "gb": "英国",
    "jp": "日本",
    "kr": "韩国",
    "hk": "中国香港",
    "tw": "中国台湾",
    "mo": "中国澳门",
    "ca": "加拿大",
    "au": "澳大利亚",
    "sg": "新加坡",
    "de": "德国",
    "fr": "法国",
    "ru": "俄罗斯",
    "in": "印度",
    "th": "泰国",
    "my": "马来西亚",
    "vn": "越南",
    "id": "印度尼西亚",
    "ph": "菲律宾",
    "br": "巴西",
    "mx": "墨西哥",
    "it": "意大利",
    "es": "西班牙",
    "nl": "荷兰",
    "tr": "土耳其",
    "sa": "沙特阿拉伯",
}
COUNTRY_ALIASES = _alias_pairs(
    {
        "hk": ("中国香港", "香港", "hong kong", "hk"),
        "tw": ("中国台湾", "台湾", "taiwan", "tw"),
        "mo": ("中国澳门", "澳门", "macau", "mo"),
        "cn": ("中国", "大陆", "china", "cn"),
        "us": ("美国", "usa", "america", "us"),
        "gb": ("英国", "uk", "gb", "britain"),
        "jp": ("日本", "japan", "jp"),
        "kr": ("韩国", "korea", "kr"),
        "ca": ("加拿大", "canada", "ca"),
        "au": ("澳大利亚", "澳洲", "australia", "au"),
        "sg": ("新加坡", "singapore", "sg"),
        "de": ("德国", "germany", "de"),
        "fr": ("法国", "france", "fr"),
        "ru": ("俄罗斯", "russia", "ru"),
        "id": ("印度尼西亚", "印尼", "indonesia"),
        "in": ("印度", "india", "in"),
        "th": ("泰国", "thailand", "th"),
        "my": ("马来西亚", "malaysia", "my"),
        "vn": ("越南", "vietnam", "vn"),
        "ph": ("菲律宾", "philippines", "ph"),
        "br": ("巴西", "brazil", "br"),
        "mx": ("墨西哥", "mexico", "mx"),
        "it": ("意大利", "italy", "it"),
        "es": ("西班牙", "spain", "es"),
        "nl": ("荷兰", "netherlands", "nl"),
        "tr": ("土耳其", "turkey", "tr"),
        "sa": ("沙特阿拉伯", "沙特", "saudi arabia", "sa"),
    }
)

COMMAND_PATTERN = (
    r"(?i)^(?P<command>ios(?:畅销榜|免费榜|付费榜)|"
    r"iphone(?:畅销榜|免费榜|付费榜)|"
    r"畅销榜|畅销总榜|总畅销榜|免费榜|总免费榜|付费榜|总付费榜)"
    r"(?P<args>.*)$"
)
COMMAND_RE = re.compile(COMMAND_PATTERN)
DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
TOP_RE = re.compile(r"(?i)top\s*(\d{1,3})\b|前\s*(\d{1,3})\s*名?")
COMPARE_RE = re.compile(r"(?i)(对比|比较|\bpk\b|\bvs\.?\b)")
COMPARE_LABELS = {"search": "精确匹配", "partial": "包含匹配"}

_CACHE: dict[tuple[str, str, str, int], tuple[float, dict[str, Any]]] = {}
_ICON_CACHE: dict[str, tuple[float, str]] = {}
_HTMLKIT_DISABLED = False


class QimaiRankError(Exception):
    """A user-facing Qimai rank error."""


@dataclass(frozen=True, slots=True)
class RankQuery:
    date: str
    keyword: str
    limit: int
    chart_key: str = DEFAULT_CHART_KEY
    country_code: str = DEFAULT_COUNTRY_CODE
    compare_keywords: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CompareItem:
    keyword: str
    kind: str
    row: dict[str, Any] | None = None
    partial_rows: tuple[dict[str, Any], ...] = ()
    scanned: int = 0


@dataclass(frozen=True, slots=True)
class RankResult:
    date: str
    kind: str
    rows: tuple[dict[str, Any], ...]
    chart_key: str = DEFAULT_CHART_KEY
    country_code: str = DEFAULT_COUNTRY_CODE
    keyword: str = ""
    limit: int = 20
    scanned: int = 0
    compare_items: tuple[CompareItem, ...] = ()


def _fnv_hash(text: str) -> str:
    value = 2166136261
    for char in text:
        value = (
            (value ^ ord(char))
            + ((value << 1) + (value << 4) + (value << 7) + (value << 8) + (value << 24))
        ) & 0xFFFFFFFF
    return ("xyz" + format(value, "x") + "efgh")[-16:]


SIGN_KEY = _fnv_hash(SIGN_KEY_SOURCE)


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _xor_qimai(text: str, key: str = SIGN_KEY) -> str:
    return "".join(chr(ord(char) ^ ord(key[(index + 10) % len(key)])) for index, char in enumerate(text))


def _chart_meta(chart_key: str) -> dict[str, str]:
    return RANK_CHARTS.get(chart_key, RANK_CHARTS[DEFAULT_CHART_KEY])


def _api_path(chart_key: str) -> str:
    return API_PATH_TEMPLATE.format(brand_id=_chart_meta(chart_key)["brand_id"])


def _chart_label(chart_key: str) -> str:
    return _chart_meta(chart_key)["label"]


def _country_label(country_code: str) -> str:
    return COUNTRIES.get(country_code, country_code.upper())


def _rank_title(chart_key: str, country_code: str) -> str:
    return f"iPhone/iOS {_country_label(country_code)}{_chart_label(chart_key)}"


def _signed_url(params: dict[str, str], path: str) -> str:
    values = "".join(sorted(str(value) for key, value in params.items() if key != "analysis"))
    offset = int(time.time() * 1000) - SIGN_EPOCH
    source = f"{_b64(values)}@#{path}@#{offset}@#3"
    signed_params = dict(params)
    signed_params["analysis"] = _b64(_xor_qimai(source))
    return f"{API_BASE}{path}?{urlencode(signed_params)}"


def _unsigned_url(params: dict[str, str], path: str) -> str:
    return f"{API_BASE}{path}?{urlencode(params)}"


def _headers(date: str, chart_key: str, country_code: str) -> dict[str, str]:
    chart = _chart_meta(chart_key)
    headers = {
        "User-Agent": UA,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Origin": "https://www.qimai.cn",
        "Referer": RANK_PAGE_URL.format(
            brand=chart["brand"],
            country=country_code,
            date=date,
        ),
    }
    cookie = get_qimai_cookie()
    if cookie:
        headers["Cookie"] = cookie
    return headers


def _build_opener() -> Any:
    proxy_url = get_proxy_url()
    handlers: list[Any] = [HTTPCookieProcessor(CookieJar())]
    if proxy_url:
        parsed_proxy = urlparse(proxy_url)
        if parsed_proxy.scheme not in {"http", "https"} or not parsed_proxy.netloc:
            raise QimaiRankError("代理地址格式不正确，请填写 http://host:port 或 https://host:port")
        handlers.append(ProxyHandler({"http": proxy_url, "https": proxy_url}))
    else:
        handlers.append(ProxyHandler({}))
    return build_opener(*handlers)


def _read_json(url: str, date: str, chart_key: str, country_code: str) -> dict[str, Any]:
    req = Request(url, headers=_headers(date, chart_key, country_code))
    try:
        with _build_opener().open(req, timeout=15) as resp:
            raw = resp.read()
            charset = resp.headers.get_content_charset() or "utf-8"
    except HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:120]
        except Exception:
            detail = str(exc)
        raise QimaiRankError(f"七麦接口 HTTP {exc.code}: {detail}") from exc
    except URLError as exc:
        reason = getattr(exc, "reason", exc)
        raise QimaiRankError(f"七麦接口连接失败: {reason}") from exc
    except TimeoutError as exc:
        raise QimaiRankError("七麦接口请求超时") from exc
    except ssl.SSLError as exc:
        raise QimaiRankError(f"七麦接口 TLS 失败: {exc}") from exc

    try:
        return json.loads(raw.decode(charset, errors="replace"))
    except json.JSONDecodeError as exc:
        raise QimaiRankError("七麦接口返回不是 JSON") from exc


def _validate_payload(data: dict[str, Any]) -> None:
    code = data.get("code")
    if code in {10000, "10000"}:
        return
    msg = data.get("msg") or data.get("message") or "未知错误"
    if "登录" in str(msg):
        if get_qimai_cookie():
            raise QimaiRankError("七麦要求登录，当前 Cookie 可能已失效或账号权限不足")
        raise QimaiRankError("七麦限制较早历史榜单，请在 QimaiRank 配置 qimai_cookie 后重试")
    raise QimaiRankError(f"七麦接口返回异常: {msg}")


def _is_login_required_error(error: Exception) -> bool:
    message = str(error)
    return "登录" in message or "qimai_cookie" in message or "Cookie" in message


def _fetch_rank_page(
    date: str,
    page: int,
    chart_key: str = DEFAULT_CHART_KEY,
    country_code: str = DEFAULT_COUNTRY_CODE,
) -> list[dict[str, Any]]:
    now = time.time()
    cache_key = (chart_key, country_code, date, page)
    cached = _CACHE.get(cache_key)
    if cached and now - cached[0] < CACHE_TTL_SECONDS:
        data = cached[1]
    else:
        chart = _chart_meta(chart_key)
        path = _api_path(chart_key)
        params = {
            "brand": chart["brand"],
            "genre": "36",
            "device": "iphone",
            "country": country_code,
            "date": date,
            "page": str(page),
        }
        try:
            data = _read_json(_signed_url(params, path), date, chart_key, country_code)
            _validate_payload(data)
        except QimaiRankError as signed_error:
            if _is_login_required_error(signed_error):
                raise
            logger.warning(f"[QimaiRank] 带签名请求失败，尝试无签名接口: {signed_error}")
            data = _read_json(_unsigned_url(params, path), date, chart_key, country_code)
            _validate_payload(data)
        _CACHE[cache_key] = (now, data)

    rows = data.get("list")
    if not isinstance(rows, list):
        raise QimaiRankError("七麦接口缺少榜单数据")
    return [row for row in rows if isinstance(row, dict)]


def _today() -> str:
    return datetime.now(CHINA_TZ).strftime("%Y-%m-%d")


def _compact_args(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip(" ,，;；/")


def _alias_regex(alias: str, allow_prefix: bool = False) -> str:
    escaped = re.escape(alias)
    if alias.isascii():
        return rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])"

    prefix_guard = "" if allow_prefix else r"(?<![\u4e00-\u9fffA-Za-z0-9])"
    return rf"{prefix_guard}{escaped}(?![\u4e00-\u9fffA-Za-z0-9])"


def _extract_alias(
    args: str,
    aliases: tuple[tuple[str, str], ...],
    default: str,
    prefixes: tuple[str, ...] = (),
) -> tuple[str, str]:
    value = default
    ordered_aliases = sorted(aliases, key=lambda item: len(item[0]), reverse=True)

    for alias, alias_value in ordered_aliases:
        alias_pattern = _alias_regex(alias, allow_prefix=True)
        for prefix in prefixes:
            pattern = rf"(?<![\u4e00-\u9fffA-Za-z0-9]){prefix}[:：=]?\s*{alias_pattern}"
            match = re.search(pattern, args, flags=re.IGNORECASE)
            if match:
                args = _compact_args(f"{args[: match.start()]} {args[match.end() :]}")
                return alias_value, args

    for alias, alias_value in ordered_aliases:
        match = re.search(_alias_regex(alias), args, flags=re.IGNORECASE)
        if match:
            args = _compact_args(f"{args[: match.start()]} {args[match.end() :]}")
            value = alias_value
            break

    return value, args


def _chart_key_from_text(text: str) -> str:
    text = text.lower()
    for alias, chart_key in CHART_ALIASES:
        if alias.lower() in text:
            return chart_key
    return DEFAULT_CHART_KEY


def _split_compare_keywords(text: str) -> tuple[str, ...]:
    normalized = re.sub(r"(?i)\bvs\.?\b", " ", text)
    normalized = re.sub(r"[、,，/|;；]+", " ", normalized)
    try:
        parts = shlex.split(normalized)
    except ValueError:
        parts = normalized.split()
    keywords: list[str] = []
    for part in parts:
        keyword = part.strip(" 《》「」『』\"'")
        if keyword:
            keywords.append(keyword)
    return tuple(dict.fromkeys(keywords))


def _extract_compare_keywords(args: str) -> tuple[tuple[str, ...], str]:
    match = COMPARE_RE.search(args)
    if not match:
        return (), args

    compare_text = _compact_args(f"{args[: match.start()]} {args[match.end() :]}")
    return _split_compare_keywords(compare_text), ""


def _parse_query(text: str) -> RankQuery:
    match = COMMAND_RE.match(text or "")
    if not match:
        raise QimaiRankError("命令格式不正确")

    command = match.group("command") or ""
    args = (match.group("args") or "").strip()
    chart_key = _chart_key_from_text(command)
    country_code = DEFAULT_COUNTRY_CODE
    date = _today()
    date_match = DATE_RE.search(args)
    if date_match:
        date = date_match.group(1)
        args = (args[: date_match.start()] + args[date_match.end() :]).strip()
        try:
            datetime.strptime(date, "%Y-%m-%d")
        except ValueError as exc:
            raise QimaiRankError("日期格式应为 YYYY-MM-DD") from exc

    limit = 20
    top_match = TOP_RE.search(args)
    if top_match:
        limit = int(top_match.group(1) or top_match.group(2))
        args = (args[: top_match.start()] + args[top_match.end() :]).strip()

    chart_key, args = _extract_alias(args, CHART_ALIASES, chart_key, ("榜单类型", "榜单", "类型", "brand"))
    country_code, args = _extract_alias(
        args,
        COUNTRY_ALIASES,
        country_code,
        ("地区", "国家", "区服", "region", "country"),
    )

    compare_keywords, args = _extract_compare_keywords(args)
    if compare_keywords:
        if len(compare_keywords) < 2:
            raise QimaiRankError("对比至少需要两个应用名，例如：畅销榜 对比 鸣潮 原神")
        if len(compare_keywords) > MAX_COMPARE_ITEMS:
            raise QimaiRankError(f"一次最多对比 {MAX_COMPARE_ITEMS} 个应用")

    args = _compact_args(args)
    if args.isdigit():
        limit = int(args)
        args = ""

    limit = max(1, min(limit, MAX_TOP_LIMIT))
    keyword = args.strip(" 《》「」『』\"'")
    return RankQuery(
        date=date,
        keyword=keyword,
        limit=limit,
        chart_key=chart_key,
        country_code=country_code,
        compare_keywords=compare_keywords,
    )


def _parse_event_query(ev: Event) -> RankQuery:
    regex_dict = ev.regex_dict or {}
    command = regex_dict.get("command") or ""
    args = regex_dict.get("args") or ""
    if command:
        return _parse_query(f"{command}{args}")

    text = ev.text or ""
    if COMMAND_RE.match(text):
        return _parse_query(text)

    raw_text = ev.raw_text or ""
    for prefix in sv_qimai_rank.plugins.force_prefix or QIMAI_FORCE_PREFIX:
        if raw_text.startswith(prefix):
            return _parse_query(raw_text.replace(prefix, "", 1))

    return _parse_query(text)


def _app_info(row: dict[str, Any]) -> dict[str, Any]:
    app = row.get("appInfo")
    return app if isinstance(app, dict) else {}


def _app_name(row: dict[str, Any]) -> str:
    return str(_app_info(row).get("appName") or "").strip()


def _app_subtitle(row: dict[str, Any]) -> str:
    return str(_app_info(row).get("subtitle") or "").strip()


def _publisher(row: dict[str, Any]) -> str:
    return str(_app_info(row).get("publisher") or "未知").strip()


def _app_id(row: dict[str, Any]) -> str:
    return str(_app_info(row).get("appId") or "未知").strip()


def _genre(row: dict[str, Any]) -> str:
    return str(row.get("appGenre") or row.get("genre") or "未知").strip()


def _rank(row: dict[str, Any]) -> Any:
    return row.get("index") or "?"


def _format_change(value: Any) -> str:
    if value in {None, ""}:
        return "未知"
    try:
        change = int(value)
    except (TypeError, ValueError):
        return str(value)
    if change > 0:
        return f"上升{change}"
    if change < 0:
        return f"下降{abs(change)}"
    return "持平"


def _category_rank(row: dict[str, Any]) -> str:
    class_info = row.get("class")
    if isinstance(class_info, dict) and class_info.get("ranking") not in {None, ""}:
        return f"#{class_info.get('ranking')}"
    return "未知"


def _change_class(value: Any) -> str:
    try:
        change = int(value)
    except (TypeError, ValueError):
        return "unknown"
    if change > 0:
        return "up"
    if change < 0:
        return "down"
    return "flat"


def _html_text(value: Any) -> str:
    return escape(str(value), quote=True)


def _fetch_icon_data_uri(url: str) -> str:
    if not url:
        return ""

    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""

    now = time.time()
    cached = _ICON_CACHE.get(url)
    if cached and now - cached[0] < ICON_CACHE_TTL_SECONDS:
        return cached[1]

    req = Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Referer": "https://www.qimai.cn/",
        },
    )
    try:
        with _build_opener().open(req, timeout=8) as resp:
            content_type = resp.headers.get_content_type() or "image/png"
            if not content_type.startswith("image/"):
                return ""
            raw = resp.read(MAX_ICON_BYTES + 1)
            if len(raw) > MAX_ICON_BYTES:
                return ""
    except Exception as exc:
        logger.debug(f"[QimaiRank] App 图标获取失败: {exc}")
        return ""

    data_uri = f"data:{content_type};base64,{base64.b64encode(raw).decode('ascii')}"
    _ICON_CACHE[url] = (now, data_uri)
    return data_uri


def _icon_markup(row: dict[str, Any], class_name: str = "app-icon") -> str:
    app = _app_info(row)
    icon_url = str(app.get("icon") or "").strip()
    icon_uri = _fetch_icon_data_uri(icon_url)
    if icon_uri:
        return f'<img class="{class_name}" src="{_html_text(icon_uri)}" alt="" />'

    name = _app_name(row) or "?"
    return f'<div class="{class_name} icon-fallback">{_html_text(name[:1])}</div>'


def _title_lines(result: RankResult, suffix: str = "") -> list[str]:
    return [f"七麦 {_rank_title(result.chart_key, result.country_code)}{suffix}", f"日期：{result.date}"]


def _format_search_result(row: dict[str, Any], result: RankResult) -> str:
    name = _app_name(row) or "未知应用"
    change = _format_change(row.get("change"))
    return "\n".join(
        [
            *_title_lines(result),
            "",
            f"{name}",
            f"排名：#{_rank(row)}",
            f"分类：{_genre(row)} {_category_rank(row)}",
            f"变化：{change}",
            f"开发商：{_publisher(row)}",
            f"App ID：{_app_id(row)}",
        ]
    )


def _format_top_row(row: dict[str, Any]) -> str:
    name = _app_name(row) or "未知应用"
    return f"{_rank(row)}. {name}（{_genre(row)} / 类目{_category_rank(row)} / {_format_change(row.get('change'))}）"


def _rank_result(
    query: RankQuery,
    kind: str,
    rows: tuple[dict[str, Any], ...] = (),
    scanned: int = 0,
    keyword: str | None = None,
    compare_items: tuple[CompareItem, ...] = (),
) -> RankResult:
    return RankResult(
        date=query.date,
        kind=kind,
        rows=rows,
        chart_key=query.chart_key,
        country_code=query.country_code,
        keyword=query.keyword if keyword is None else keyword,
        limit=query.limit,
        scanned=scanned,
        compare_items=compare_items,
    )


def _search_rank_hit(query: RankQuery, keyword: str) -> CompareItem:
    normalized = keyword.lower()
    scanned = 0
    partial_matches: list[dict[str, Any]] = []

    for page in range(1, MAX_SEARCH_PAGES + 1):
        rows = _fetch_rank_page(query.date, page, query.chart_key, query.country_code)
        if not rows:
            break
        scanned += len(rows)
        for row in rows:
            name = _app_name(row)
            if name.lower() == normalized:
                return CompareItem(keyword=keyword, kind="search", row=row, scanned=scanned)
            if normalized in name.lower():
                partial_matches.append(row)

    if partial_matches:
        return CompareItem(
            keyword=keyword,
            kind="partial",
            row=partial_matches[0],
            partial_rows=tuple(partial_matches[:5]),
            scanned=scanned,
        )

    return CompareItem(keyword=keyword, kind="not_found", scanned=scanned)


def _search_rank_result(query: RankQuery) -> RankResult:
    hit = _search_rank_hit(query, query.keyword)
    if hit.kind == "search" and hit.row:
        return _rank_result(query, "search", (hit.row,), hit.scanned)

    if hit.kind == "partial" and hit.partial_rows:
        return _rank_result(query, "partial", hit.partial_rows, hit.scanned)

    return _rank_result(query, "not_found", scanned=hit.scanned)


def _top_rank_result(query: RankQuery) -> RankResult:
    pages = max(1, math.ceil(query.limit / PAGE_SIZE))
    rows: list[dict[str, Any]] = []
    for page in range(1, pages + 1):
        page_rows = _fetch_rank_page(query.date, page, query.chart_key, query.country_code)
        if not page_rows:
            break
        rows.extend(page_rows)
        if len(rows) >= query.limit:
            break

    rows = rows[: query.limit]
    return _rank_result(query, "top" if rows else "empty", tuple(rows), len(rows))


def _compare_rank_result(query: RankQuery) -> RankResult:
    items = tuple(_search_rank_hit(query, keyword) for keyword in query.compare_keywords)
    rows = tuple(item.row for item in items if item.row)
    scanned = max((item.scanned for item in items), default=0)
    return _rank_result(
        query,
        "compare",
        rows,
        scanned,
        "、".join(query.compare_keywords),
        items,
    )


def _handle_query_result(query: RankQuery) -> RankResult:
    if query.compare_keywords:
        return _compare_rank_result(query)
    if query.keyword:
        return _search_rank_result(query)
    return _top_rank_result(query)


def _format_result_text(result: RankResult) -> str:
    if result.kind == "search" and result.rows:
        return _format_search_result(result.rows[0], result)

    if result.kind == "partial" and result.rows:
        lines = [*_title_lines(result), f"找到 {len(result.rows)} 个匹配，显示前 5 个：", ""]
        lines.extend(_format_top_row(row) for row in result.rows)
        return "\n".join(lines)

    if result.kind == "not_found":
        return f"未在前 {result.scanned} 名找到「{result.keyword}」。\n日期：{result.date}"

    if result.kind == "empty":
        return "\n".join(_title_lines(result, "暂无数据。"))

    if result.kind == "compare":
        lines = [*_title_lines(result, " 对比"), f"已扫描前 {result.scanned} 名", ""]
        for item in result.compare_items:
            if item.row:
                prefix = "包含匹配" if item.kind == "partial" else "精确匹配"
                lines.append(
                    f"{item.keyword}: #{_rank(item.row)} "
                    f"{_app_name(item.row) or '未知应用'}（{prefix} / "
                    f"{_genre(item.row)} / {_category_rank(item.row)} / "
                    f"{_format_change(item.row.get('change'))}）"
                )
            else:
                lines.append(f"{item.keyword}: 未在前 {item.scanned} 名找到")
        return "\n".join(lines)

    lines = [*_title_lines(result, f" TOP {len(result.rows)}"), ""]
    lines.extend(_format_top_row(row) for row in result.rows)
    return "\n".join(lines)


CARD_CSS = """
* {
  box-sizing: border-box;
}
html,
body {
  margin: 0;
  padding: 0;
  background: #dfe7e4;
  color: #142322;
  font-family: "Noto Sans CJK SC", "Microsoft YaHei", "PingFang SC", sans-serif;
  letter-spacing: 0;
}
.qimai-card {
  width: 860px;
  background: #f7f8f3;
  border: 1px solid #cfd8d3;
  border-radius: 8px;
  overflow: hidden;
}
.header {
  background: #0f2d2e;
  color: #f8f5e9;
  padding: 30px 34px 28px;
  display: table;
  width: 100%;
}
.header-main,
.header-side {
  display: table-cell;
  vertical-align: top;
}
.header-side {
  width: 190px;
  text-align: right;
}
.eyebrow {
  display: inline-block;
  padding: 4px 10px;
  border: 1px solid rgba(248, 245, 233, 0.28);
  border-radius: 8px;
  font-size: 12px;
  color: #d6b36b;
  line-height: 1.4;
}
.title {
  margin: 12px 0 7px;
  font-size: 34px;
  line-height: 1.18;
  font-weight: 800;
}
.subtitle-line {
  font-size: 16px;
  line-height: 1.5;
  color: #c6d8d4;
}
.date-box {
  display: inline-block;
  min-width: 156px;
  padding: 12px 14px;
  border-radius: 8px;
  background: #f8f5e9;
  color: #0f2d2e;
}
.date-label {
  font-size: 12px;
  color: #60736f;
  line-height: 1.3;
}
.date-value {
  margin-top: 4px;
  font-size: 19px;
  font-weight: 800;
  line-height: 1.2;
  font-variant-numeric: tabular-nums;
}
.body {
  padding: 30px 34px 28px;
}
.spotlight {
  display: table;
  width: 100%;
  border-bottom: 1px solid #d8dfd9;
  padding-bottom: 26px;
}
.spot-icon,
.spot-info,
.spot-rank {
  display: table-cell;
  vertical-align: middle;
}
.spot-icon {
  width: 118px;
}
.app-icon-large,
.app-icon {
  object-fit: cover;
  background: #e9ece7;
}
.app-icon-large {
  width: 94px;
  height: 94px;
  border-radius: 8px;
  border: 1px solid #cad3ce;
}
.app-icon {
  width: 36px;
  height: 36px;
  border-radius: 8px;
  border: 1px solid #d1d9d5;
}
.icon-fallback {
  display: inline-block;
  text-align: center;
  color: #0f2d2e;
  font-weight: 800;
  background: #e7d6aa;
}
.app-icon-large.icon-fallback {
  line-height: 94px;
  font-size: 38px;
}
.app-icon.icon-fallback {
  line-height: 36px;
  font-size: 16px;
}
.app-name {
  font-size: 31px;
  line-height: 1.22;
  font-weight: 800;
  color: #142322;
  word-break: break-word;
}
.app-subtitle {
  margin-top: 6px;
  font-size: 15px;
  line-height: 1.45;
  color: #536763;
}
.publisher {
  margin-top: 12px;
  font-size: 14px;
  line-height: 1.45;
  color: #314945;
}
.spot-rank {
  width: 190px;
  text-align: right;
}
.rank-label {
  font-size: 13px;
  color: #536763;
  line-height: 1.4;
}
.rank-number {
  margin-top: 4px;
  font-size: 52px;
  line-height: 1;
  font-weight: 900;
  color: #c88b2e;
  font-variant-numeric: tabular-nums;
}
.metric-row {
  display: table;
  width: 100%;
  margin-top: 22px;
  border-top: 1px solid #d8dfd9;
  border-bottom: 1px solid #d8dfd9;
}
.metric {
  display: table-cell;
  width: 25%;
  padding: 15px 18px;
  border-right: 1px solid #d8dfd9;
}
.metric:last-child {
  border-right: 0;
}
.metric-label {
  font-size: 12px;
  color: #657772;
  line-height: 1.3;
}
.metric-value {
  margin-top: 6px;
  font-size: 18px;
  line-height: 1.35;
  font-weight: 800;
  color: #142322;
  word-break: break-word;
}
.change.up {
  color: #237a57;
}
.change.down {
  color: #b64035;
}
.change.flat {
  color: #466b94;
}
.section-heading {
  margin: 0 0 16px;
  font-size: 23px;
  line-height: 1.3;
  font-weight: 800;
}
.rank-table {
  width: 100%;
  border-collapse: collapse;
  border-top: 1px solid #d8dfd9;
  border-bottom: 1px solid #d8dfd9;
}
.rank-table th {
  padding: 10px 12px;
  background: #e9eee8;
  color: #536763;
  font-size: 12px;
  line-height: 1.3;
  text-align: left;
  font-weight: 700;
}
.rank-table td {
  padding: 11px 12px;
  border-top: 1px solid #d8dfd9;
  font-size: 14px;
  line-height: 1.35;
  vertical-align: middle;
}
.rank-col {
  width: 82px;
  font-weight: 900;
  color: #0f2d2e;
  font-size: 17px;
  font-variant-numeric: tabular-nums;
}
.app-cell {
  display: table;
  width: 100%;
}
.app-cell-icon,
.app-cell-text {
  display: table-cell;
  vertical-align: middle;
}
.app-cell-icon {
  width: 48px;
}
.row-name {
  font-size: 15px;
  font-weight: 800;
  color: #142322;
}
.row-meta {
  margin-top: 3px;
  font-size: 12px;
  color: #657772;
}
.category-col {
  width: 150px;
}
.class-col {
  width: 86px;
  font-weight: 800;
  color: #314945;
}
.change-col {
  width: 92px;
  font-weight: 800;
}
.podium td {
  background: #fff8e6;
}
.match-state {
  display: inline-block;
  margin-top: 5px;
  padding: 3px 7px;
  border-radius: 8px;
  background: #e9eee8;
  color: #536763;
  font-size: 12px;
  line-height: 1.2;
  font-weight: 800;
}
.match-state.exact {
  background: #dcebdc;
  color: #237a57;
}
.match-state.partial {
  background: #fff0c9;
  color: #8a5b13;
}
.match-state.miss {
  background: #f2d9d6;
  color: #b64035;
}
.query-col {
  width: 138px;
  font-weight: 800;
  color: #142322;
}
.empty-state {
  padding: 38px 30px;
  border-top: 1px solid #d8dfd9;
  border-bottom: 1px solid #d8dfd9;
  text-align: center;
}
.empty-title {
  font-size: 28px;
  line-height: 1.3;
  font-weight: 800;
  color: #142322;
}
.empty-desc {
  margin-top: 10px;
  color: #536763;
  font-size: 16px;
  line-height: 1.6;
}
.footer {
  padding: 15px 34px 18px;
  background: #edf1ec;
  border-top: 1px solid #d8dfd9;
  color: #657772;
  font-size: 12px;
  line-height: 1.5;
}
.footer strong {
  color: #314945;
}
"""


def _generated_at() -> str:
    return datetime.now(CHINA_TZ).strftime("%Y-%m-%d %H:%M")


def _card_header(result: RankResult, subtitle: str) -> str:
    return f"""
    <div class="header">
      <div class="header-main">
        <div class="eyebrow">QIMAI APP STORE DATA</div>
        <div class="title">{_html_text(_rank_title(result.chart_key, result.country_code))}</div>
        <div class="subtitle-line">{_html_text(subtitle)}</div>
      </div>
      <div class="header-side">
        <div class="date-box">
          <div class="date-label">榜单日期</div>
          <div class="date-value">{_html_text(result.date)}</div>
        </div>
      </div>
    </div>
    """


def _card_footer() -> str:
    return (
        '<div class="footer">'
        '<strong>数据源</strong> 七麦数据 api.qimai.cn'
        f' · <strong>生成时间</strong> {_html_text(_generated_at())}'
        "</div>"
    )


def _visible_subtitle(row: dict[str, Any]) -> str:
    subtitle = _app_subtitle(row)
    return subtitle if subtitle and subtitle != "暂无数据" else ""


def _row_meta(row: dict[str, Any]) -> str:
    return _visible_subtitle(row) or _publisher(row)


def _metric_html(label: str, value: Any, class_name: str = "") -> str:
    class_attr = f" {class_name}" if class_name else ""
    return (
        '<div class="metric">'
        f'<div class="metric-label">{_html_text(label)}</div>'
        f'<div class="metric-value{class_attr}">{_html_text(value)}</div>'
        "</div>"
    )


def _app_cell_html(row: dict[str, Any], include_icon: bool = True, meta: str | None = None) -> str:
    icon_cell = f'<div class="app-cell-icon">{_icon_markup(row, "app-icon")}</div>' if include_icon else ""
    return (
        '<div class="app-cell">'
        f"{icon_cell}"
        '<div class="app-cell-text">'
        f'<div class="row-name">{_html_text(_app_name(row) or "未知应用")}</div>'
        f'<div class="row-meta">{_html_text(_row_meta(row) if meta is None else meta)}</div>'
        "</div></div>"
    )


def _search_body(result: RankResult) -> str:
    row = result.rows[0]
    subtitle = _visible_subtitle(row)
    subtitle_html = f'<div class="app-subtitle">{_html_text(subtitle)}</div>' if subtitle else ""
    change_class = _change_class(row.get("change"))
    metrics = "".join(
        (
            _metric_html("分类", _genre(row)),
            _metric_html("分类排名", _category_rank(row)),
            _metric_html("排名变化", _format_change(row.get("change")), f"change {change_class}"),
            _metric_html("App ID", _app_id(row)),
        )
    )
    return f"""
    <div class="body">
      <div class="spotlight">
        <div class="spot-icon">{_icon_markup(row, "app-icon-large")}</div>
        <div class="spot-info">
          <div class="app-name">{_html_text(_app_name(row) or "未知应用")}</div>
          {subtitle_html}
          <div class="publisher">{_html_text(_publisher(row))}</div>
        </div>
        <div class="spot-rank">
          <div class="rank-label">榜单排名</div>
          <div class="rank-number">#{_html_text(_rank(row))}</div>
        </div>
      </div>
      <div class="metric-row">{metrics}</div>
    </div>
    """


def _rank_row_html(row: dict[str, Any], include_icon: bool) -> str:
    rank_value = _rank(row)
    try:
        rank_int = int(rank_value)
    except (TypeError, ValueError):
        rank_int = 9999
    row_class = "podium" if rank_int <= 3 else ""
    change_class = _change_class(row.get("change"))
    return f"""
      <tr class="{row_class}">
        <td class="rank-col">#{_html_text(rank_value)}</td>
        <td>{_app_cell_html(row, include_icon)}</td>
        <td class="category-col">{_html_text(_genre(row))}</td>
        <td class="class-col">{_html_text(_category_rank(row))}</td>
        <td class="change-col change {change_class}">{_html_text(_format_change(row.get("change")))}</td>
      </tr>
    """


def _table_body(result: RankResult, heading: str) -> str:
    include_icons = len(result.rows) <= 20
    rows_html = "".join(_rank_row_html(row, include_icons) for row in result.rows)
    return f"""
    <div class="body">
      <div class="section-heading">{_html_text(heading)}</div>
      <table class="rank-table">
        <thead>
          <tr>
            <th class="rank-col">排名</th>
            <th>应用</th>
            <th class="category-col">分类</th>
            <th class="class-col">类目</th>
            <th class="change-col">变化</th>
          </tr>
        </thead>
        <tbody>{rows_html}</tbody>
      </table>
    </div>
    """


def _compare_state_label(kind: str) -> str:
    return COMPARE_LABELS.get(kind, "未命中")


def _compare_row_html(item: CompareItem) -> str:
    state_class = "exact" if item.kind == "search" else item.kind
    if not item.row:
        return f"""
      <tr>
        <td class="query-col">
          {_html_text(item.keyword)}
          <div class="match-state miss">未命中</div>
        </td>
        <td colspan="5">未在前 {_html_text(item.scanned)} 名找到</td>
      </tr>
        """

    row = item.row
    change_class = _change_class(row.get("change"))
    return f"""
      <tr>
        <td class="query-col">
          {_html_text(item.keyword)}
          <div class="match-state {state_class}">{_html_text(_compare_state_label(item.kind))}</div>
        </td>
        <td class="rank-col">#{_html_text(_rank(row))}</td>
        <td>{_app_cell_html(row, meta=_publisher(row))}</td>
        <td class="category-col">{_html_text(_genre(row))}</td>
        <td class="class-col">{_html_text(_category_rank(row))}</td>
        <td class="change-col change {change_class}">{_html_text(_format_change(row.get("change")))}</td>
      </tr>
    """


def _compare_body(result: RankResult) -> str:
    rows_html = "".join(_compare_row_html(item) for item in result.compare_items)
    return f"""
    <div class="body">
      <div class="section-heading">应用排名对比</div>
      <table class="rank-table">
        <thead>
          <tr>
            <th class="query-col">查询词</th>
            <th class="rank-col">排名</th>
            <th>应用</th>
            <th class="category-col">分类</th>
            <th class="class-col">类目</th>
            <th class="change-col">变化</th>
          </tr>
        </thead>
        <tbody>{rows_html}</tbody>
      </table>
    </div>
    """


def _empty_body(result: RankResult, title: str, desc: str) -> str:
    return f"""
    <div class="body">
      <div class="empty-state">
        <div class="empty-title">{_html_text(title)}</div>
        <div class="empty-desc">{_html_text(desc)}</div>
      </div>
    </div>
    """


def _build_rank_html(result: RankResult) -> str:
    if result.kind == "search" and result.rows:
        body = _search_body(result)
        subtitle = f"应用查询 · {result.keyword}"
    elif result.kind == "partial" and result.rows:
        body = _table_body(result, f"关键词「{result.keyword}」匹配结果")
        subtitle = f"匹配结果 · 已扫描前 {result.scanned} 名"
    elif result.kind == "not_found":
        body = _empty_body(
            result,
            f"未找到「{result.keyword}」",
            f"已扫描前 {result.scanned} 名，可换日期或缩短关键词再查。",
        )
        subtitle = "应用查询 · 未命中"
    elif result.kind == "empty":
        body = _empty_body(
            result,
            "暂无榜单数据",
            f"七麦接口当前没有返回该日期的{_country_label(result.country_code)}{_chart_label(result.chart_key)}数据。",
        )
        subtitle = "榜单列表 · 暂无数据"
    elif result.kind == "compare":
        body = _compare_body(result)
        subtitle = f"应用对比 · {len(result.compare_items)} 项 · 已扫描前 {result.scanned} 名"
    else:
        body = _table_body(result, f"TOP {len(result.rows)}")
        subtitle = f"榜单列表 · TOP {len(result.rows)}"

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <style>{CARD_CSS}</style>
</head>
<body>
  <div class="qimai-card">
    {_card_header(result, subtitle)}
    {body}
    {_card_footer()}
  </div>
</body>
</html>"""


async def _render_result_image(result: RankResult) -> bytes:
    global _HTMLKIT_DISABLED

    html = await asyncio.to_thread(_build_rank_html, result)
    if not _HTMLKIT_DISABLED:
        try:
            return await render_html_to_bytes(
                html,
                max_width=860,
                device_height=1800,
                default_font_size=16,
                font_name="sans-serif",
                allow_refit=True,
                image_format="png",
                lang="zh",
            )
        except Exception as exc:
            _HTMLKIT_DISABLED = True
            logger.warning(f"[QimaiRank] htmlkit 渲染失败，后续改用 Playwright: {exc}")

    return await _render_html_with_playwright(html)


async def _render_html_with_playwright(html: str) -> bytes:
    try:
        from playwright.async_api import async_playwright
    except Exception as exc:
        raise RuntimeError("未安装 Playwright，无法渲染图片") from exc

    browser = None
    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            page = await browser.new_page(
                viewport={"width": 860, "height": 1800},
                device_scale_factor=2,
            )
            await page.set_content(html, wait_until="load")
            card = page.locator(".qimai-card")
            await card.wait_for(timeout=3000)
            size = await card.evaluate(
                """(el) => {
                    const rect = el.getBoundingClientRect();
                    return {
                        width: Math.ceil(Math.max(rect.width, el.scrollWidth)),
                        height: Math.ceil(Math.max(rect.height, el.scrollHeight))
                    };
                }"""
            )
            if size and size.get("width") and size.get("height"):
                await page.set_viewport_size(
                    {
                        "width": max(1, int(size["width"])),
                        "height": max(1, int(size["height"])),
                    }
                )
            return await card.screenshot(type="png")
    finally:
        if browser is not None:
            await browser.close()


@sv_qimai_rank.on_regex(COMMAND_PATTERN, block=True)
async def query_qimai_rank(bot: Bot, ev: Event) -> None:
    try:
        query = _parse_event_query(ev)
        result = await asyncio.to_thread(_handle_query_result, query)
    except QimaiRankError as exc:
        logger.warning(f"[QimaiRank] 查询失败: {exc}")
        return await bot.send(f"查询失败: {exc}")
    except Exception as exc:
        logger.exception(f"[QimaiRank] 未预期错误: {exc}")
        return await bot.send("查询失败: 七麦接口返回异常")

    try:
        image = await _render_result_image(result)
    except Exception as exc:
        logger.exception(f"[QimaiRank] 图片渲染失败，回退文本: {exc}")
        return await bot.send(_format_result_text(result))

    return await bot.send(image)
