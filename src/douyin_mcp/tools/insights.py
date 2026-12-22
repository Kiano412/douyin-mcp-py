"""Read-only analytics for an owned work in the Creator Center."""
from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

from playwright.async_api import Error, Page, Response

from ..browser import BROWSER, bring_page_to_front, browser_action
from ..config import CONFIG
from ..safety import OPERATION_LOCK
from ..selectors import CREATOR_WORK_DETAIL
from .collect import parse_work
from .comments import _extract_comments, parse_comment
from .risk import risk_none, risk_unknown, risk_verification

Section = Literal["overview", "traffic", "audience", "comment_keywords", "comments"]
TABS: dict[Section, str] = {
    "overview": "总览", "traffic": "流量分析", "audience": "观众分析",
    "comment_keywords": "评论热词", "comments": "评论管理",
}
WORK_SEARCH = "/janus/douyin/creator/pc/work_search"
ACCOUNT = "/aweme/v1/creator/pc/user/info"
TREND = "/janus/douyin/creator/data/item_analysis/metrics_trend"
RETENTION = "/janus/douyin/creator/data/realtime/analysis/data_center"
PLAY_SOURCES = "/janus/douyin/creator/data/item/play/source"
SEARCH_TERMS = "/janus/douyin/creator/data/item_analysis/search/keyword"
AUDIENCE = "/janus/douyin/creator/data/fans/item/portrait"
AUDIENCE_INTERESTS = "/janus/douyin/creator/data/fans/item/others"
KEYWORDS = "/aweme/v1/creator/data/item/wordCloud"
COMMENTS_PREFIX = "/aweme/v1/creator/comment/"
CREATOR_COMMENT_LIST = "/web/api/third_party/aweme/api/comment/read/aweme/v1/web/comment/list/select"
ENDPOINTS = {
    WORK_SEARCH, ACCOUNT, TREND, RETENTION, PLAY_SOURCES, SEARCH_TERMS, AUDIENCE, AUDIENCE_INTERESTS, KEYWORDS,
    CREATOR_COMMENT_LIST,
}
SECTION_ENDPOINTS = {
    "traffic": (PLAY_SOURCES, RETENTION, SEARCH_TERMS),
    "audience": (AUDIENCE, AUDIENCE_INTERESTS),
    "comment_keywords": (KEYWORDS,),
}

METRIC_LABELS: dict[Section, dict[str, str]] = {
    "overview": {
        "播放量": "play_count", "点赞量": "like_count", "评论量": "comment_count",
        "分享量": "share_count", "收藏量": "collect_count", "弹幕量": "danmaku_count",
        "完播率": "completion_rate", "2s跳出率": "bounce_rate_2s",
        "涨粉量": "follow_count", "脱粉量": "unfollow_count", "粉丝播放占比": "follower_play_share",
    },
    "traffic": {
        "完播率": "completion_rate", "平均播放时长": "average_watch_time",
        "2s跳出率": "bounce_rate_2s", "5s完播率": "completion_rate_5s",
        "平均播放占比": "average_watch_share", "点赞率": "like_rate", "评论率": "comment_rate",
        "分享率": "share_rate", "收藏率": "collect_rate", "弹幕量": "danmaku_count",
        "不感兴趣率": "not_interested_rate",
    },
    "audience": {
        "涨粉量": "follow_count", "涨粉率": "follow_rate", "脱粉量": "unfollow_count",
        "脱粉率": "unfollow_rate", "不感兴趣量": "not_interested_count", "不感兴趣率": "not_interested_rate",
    },
}
VERIFICATION = re.compile(r"点击两个形状相同的物体|拖动滑块|接收短信验证码|使用原设备扫码|为确保是本人操作|请完成(?:本人|安全)?验证|^(?:本人验证|安全验证|账号异常)$")
EMPTY = re.compile(r"^暂无(?:更多评论|数据|评论|热词分析)$|暂未收到|未达到.*暂无|超过\s*\d+\s*后[，,]?\s*展示数据")

# The currently selected tab renders one visible set of these metric cards.
# Restrict extraction to structured cards, tables, and known platform notices.
READ_PANEL = r"""() => {
  const visible = node => node.getClientRects().length && getComputedStyle(node).visibility !== "hidden";
  const lines = node => node.innerText.split(/\n/).map(line => line.trim()).filter(Boolean);
  const cards = [...document.querySelectorAll('[class*="metric-item__title-"]')].filter(visible)
    .map(node => [node.innerText.trim(), lines(node.parentElement).slice(1).join(" ")]);
  const tables = [...document.querySelectorAll("table")].filter(visible)
    .map(table => [...table.rows].filter(visible)
      .map(row => [...row.cells].map(cell => lines(cell).join(" "))));
  const messages = lines(document.body).filter(line => /^(?:暂无(?:更多评论|数据|评论|热词分析)|未找到相关作品)$|暂未收到|未达到.*暂无|超过\s*\d+\s*后[，,]?\s*展示数据/.test(line)).slice(0, 24);
  return {cards, tables, messages};
}"""


def _metric(display: str) -> dict | None:
    compact = "".join(display.split()).replace(",", "").replace("％", "%")
    match = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)(%|秒|万|亿)?", compact)
    if not match:
        return None
    number, unit = match.groups()
    value = None if unit in ("万", "亿") else float(number) if "." in number else int(number)
    return {"value": value, "unit": unit, "display": compact}


def _metric_cards(section: Section, rows: list) -> dict:
    values = {label: _metric(text) for label, text in rows if label in METRIC_LABELS[section]}
    return {key: values.get(label) for label, key in METRIC_LABELS[section].items()}


def _source_rows(tables: list) -> list[dict]:
    return [
        {"source": row[0], "share": _metric(row[1]), "comparison_7d": _metric(row[2])}
        for table in tables if table and table[0][1:3] == ["来源占比", "对比7日"]
        for row in table[1:] if len(row) >= 3 and row[0]
    ]


def _has_data(value) -> bool:
    if isinstance(value, dict):
        return any(_has_data(child) for child in value.values())
    if isinstance(value, list):
        return any(_has_data(child) for child in value)
    return value is not None and value != ""


def _metric_block(data: dict, message: str | None = None, *, loaded: bool = False) -> dict:
    populated = _has_data(data)
    return {
        "status": "ok" if populated else "no_data" if message or loaded else "unavailable",
        "data": data if populated else None,
        "platform_message": message,
    }


def _aggregate(value):
    """Keep aggregate fields, excluding account IDs, links, and request metadata."""
    if isinstance(value, dict):
        output = {}
        for key, child in value.items():
            normalized = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key).lower()
            if normalized in {"user", "users", "author", "authors", "nick_name"} or (
                set(normalized.split("_")) & {"uid", "id", "url", "uri", "avatar", "token", "cookie",
                                                "signature", "logid", "nickname"}
            ):
                continue
            output[key] = _aggregate(child)
        return output
    if isinstance(value, list):
        return [_aggregate(child) for child in value]
    return value


def _select_aggregate(payload: dict, *keys: str) -> dict:
    return _aggregate({key: payload[key] for key in keys if key in payload})


def _trend_period(trends: dict) -> dict | None:
    dates = [
        point["date_time"]
        for series in trends.values() if isinstance(series, dict)
        for points in series.values() if isinstance(points, list)
        for point in points if isinstance(point, dict) and isinstance(point.get("date_time"), str)
    ]
    return {"first_point": min(dates), "last_point": max(dates)} if dates else None


def _same_owner(item: dict, account_uid: str) -> bool:
    author = item.get("author") or {}
    owner = author.get("uid") or item.get("author_user_id")
    return bool(account_uid and owner and str(owner) == account_uid)


class _PageData:
    def __init__(self, work_id: str):
        self.work_id = work_id
        self.account_uid = ""
        self.work: dict | None = None
        self.search_loaded = False
        self.payloads: dict[str, dict] = {}
        self.trends: dict = {}

    async def receive(self, response: Response) -> None:
        address = urlsplit(response.url)
        path = address.path.rstrip("/")
        if address.scheme != "https" or address.netloc != "creator.douyin.com":
            return
        if path not in ENDPOINTS and not path.startswith(COMMENTS_PREFIX):
            return
        if not response.ok:
            return
        try:
            body = await response.json()
        except (Error, ValueError):
            return
        if not isinstance(body, dict) or body.get("status_code", 0) != 0:
            return
        if path == ACCOUNT:
            self.account_uid = str(body.get("uid") or "")
        elif path == WORK_SEARCH:
            self.search_loaded = True
            self.work = next((
                item for item in (body.get("aweme_list") or [])
                if str(item.get("aweme_id") or item.get("item_id")) == self.work_id
            ), None)
        elif path == TREND:
            trends = body.get("trend_map")
            if isinstance(trends, dict):
                self.trends.update(trends)
        else:
            self.payloads[path] = body

    def section(self, section: Section, panel: dict) -> dict:
        messages = panel["messages"]
        result = {"source": "creator_work_detail", "platform_messages": messages}
        if section in METRIC_LABELS:
            result["metrics"] = _metric_cards(section, panel["cards"])
            result["missing_fields"] = [key for key, value in result["metrics"].items() if value is None]
        if section == "overview":
            result["trends"] = _aggregate(self.trends)
            result["trend_period"] = _trend_period(self.trends)
        elif section == "traffic":
            result["sources"] = _source_rows(panel["tables"]) or None
            result["source_breakdown"] = _metric_block(
                _select_aggregate(self.payloads.get(PLAY_SOURCES, {}), "play_source"),
                loaded=PLAY_SOURCES in self.payloads,
            )
            result["retention"] = _metric_block(
                _select_aggregate(self.payloads.get(RETENTION, {}), "analysis_trend", "valley_list"),
                next((msg for msg in messages if "展示数据" in msg), None),
                loaded=RETENTION in self.payloads,
            )
            result["search_keywords"] = _metric_block(
                _select_aggregate(self.payloads.get(SEARCH_TERMS, {}), "inspire_search", "show_from"),
                next((msg for msg in messages if EMPTY.match(msg) and "超过" not in msg), None),
                loaded=SEARCH_TERMS in self.payloads,
            )
        elif section == "audience":
            result["distributions"] = _metric_block(
                _select_aggregate(self.payloads.get(AUDIENCE, {}), "gender", "age", "province", "active"),
                next((msg for msg in messages if msg == "暂无数据"), None),
                loaded=AUDIENCE in self.payloads,
            )
            result["interests"] = _metric_block(
                _select_aggregate(self.payloads.get(AUDIENCE_INTERESTS, {}), "audience_preference", "audience_search_most_keywords"),
                next((msg for msg in messages if "热词" in msg), None),
                loaded=AUDIENCE_INTERESTS in self.payloads,
            )
        elif section == "comment_keywords":
            raw = self.payloads.get(KEYWORDS, {})
            result.update(_metric_block(
                _aggregate({key: value for key, value in raw.items() if key not in {"status_code", "status_msg", "extra"}}),
                next(iter(messages), None),
                loaded=KEYWORDS in self.payloads,
            ))
            return result
        elif section == "comments":
            found = {}
            for path, payload in self.payloads.items():
                if path == CREATOR_COMMENT_LIST or path.startswith(COMMENTS_PREFIX):
                    for item in _extract_comments(payload):
                        comment = parse_comment(item)
                        if comment["comment_id"] and comment["text"]:
                            found[comment["comment_id"]] = comment
            listed = (self.work or {}).get("statistics") or {}
            total = listed.get("comment_count")
            result.update(count=len(found), comments=list(found.values()), scope="loaded_page",
                          reported_comment_count=total)
            result["status"] = "ok" if found else "no_data" if messages and total in (0, None) else "unavailable"
            if result["status"] == "unavailable":
                result["reason"] = "comment_list_not_captured"
            return result
        has_metrics = any(value is not None for value in result["metrics"].values())
        has_secondary_data = bool(result.get("sources") or result.get("trends")) or any(
            isinstance(block, dict) and block.get("status") == "ok" for block in result.values()
        )
        result["status"] = "ok" if has_metrics or has_secondary_data else "no_data" if messages else "unavailable"
        return result


class _Blocked(Exception):
    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status


async def _check_page(page: Page) -> None:
    prompt = None
    for frame in page.frames:
        match = frame.get_by_text(VERIFICATION).and_(frame.locator(":visible")).first
        if await match.is_visible():
            prompt = (await match.inner_text(timeout=1500)).strip()
            break
    if prompt:
        raise _Blocked("verification_required", prompt)
    if re.search(r"/(?:login|passport|sso)(?:[/?#]|$)", page.url):
        raise _Blocked("login_required", "Sign in to the Creator Center before reading work insights.")


async def _read_section(page: Page, data: _PageData, section: Section) -> dict:
    tab = page.get_by_role("tab", name=TABS[section], exact=True)
    await _check_page(page)
    if not await tab.is_visible():
        return {"status": "unavailable", "reason": "tab_not_found"}
    if await tab.get_attribute("aria-selected") != "true":
        await browser_action(tab.click, timeout=5000)
    deadline = time.monotonic() + 9
    result = {"status": "unavailable", "reason": "no_confirmed_panel_data"}
    while True:
        await _check_page(page)
        if await tab.get_attribute("aria-selected") == "true":
            result = data.section(section, await page.evaluate(READ_PANEL))
            # The data panels load asynchronously after their selected tab changes.
            loaded = all(path in data.payloads for path in SECTION_ENDPOINTS.get(section, ()))
            if section == "traffic":
                loaded = loaded and (result.get("sources") or result["source_breakdown"]["status"] == "no_data")
                retention = result["retention"]
                loaded = loaded and (retention["status"] == "ok" or retention["platform_message"])
            elif section == "audience":
                distributions = result["distributions"]
                interests = result["interests"]
                loaded = loaded and (distributions["status"] == "ok" or distributions["platform_message"])
                loaded = loaded and (interests["status"] == "ok" or interests["platform_message"])
            if loaded and result["status"] != "unavailable":
                return result
        if time.monotonic() >= deadline:
            return result
        await asyncio.sleep(0.3)


async def get_own_work_insights(work_id: str, sections: list[Section] | None = None) -> dict:
    """Read one owned work's Creator Center overview, traffic, audience, keywords and comments.

    Pass the numeric work_id from collect_snapshot. Select sections to reduce
    browser work. The tool reports platform data, not interpretation. Comments
    cover the batch loaded by Comment Management. For more top-level comments,
    use fetch_own_work_comments. Platform thresholds and missing values are
    separate from zero. No files are persisted, except a verification screenshot.
    """
    if not re.fullmatch(r"[0-9]{1,22}", work_id):
        return {"ok": False, "status": "invalid_work_id", "risk": risk_none()}
    requested = list(dict.fromkeys(TABS if sections is None else sections))
    if not requested or any(section not in TABS for section in requested):
        return {"ok": False, "status": "invalid_sections", "risk": risk_none()}
    target = CREATOR_WORK_DETAIL.format(work_id=work_id)
    result = {
        "ok": False, "work_id": work_id, "source_url": target, "sections": {},
        "collected_at": datetime.now().astimezone().isoformat(timespec="seconds"), "risk": risk_none(),
    }
    data = _PageData(work_id)
    async with OPERATION_LOCK:
        page = None
        keep_page = False
        try:
            page = await BROWSER.new_page()
            page.on("response", data.receive)
            await browser_action(page.goto, target, wait_until="domcontentloaded", timeout=20000)
            deadline = time.monotonic() + 12
            overview = page.get_by_role("tab", name=TABS["overview"], exact=True)
            while True:
                await _check_page(page)
                if data.work and data.account_uid and not _same_owner(data.work, data.account_uid):
                    return {**result, "status": "not_owned"}
                if data.work and data.account_uid and await overview.is_visible():
                    break
                if time.monotonic() >= deadline:
                    status = "work_not_found" if data.search_loaded and not data.work else "ownership_or_detail_unavailable"
                    return {**result, "status": status}
                await asyncio.sleep(0.3)
            matched = parse_work(data.work)
            result["work"] = {key: matched[key] for key in (
                "title", "create_time", "aweme_type", "publish_status", "audit_status", "visibility"
            )}
            for section in requested:
                result["sections"][section] = await _read_section(page, data, section)
            states = {section["status"] for section in result["sections"].values()}
            status = "unavailable" if states == {"unavailable"} else "partial" if "unavailable" in states else "ok"
            return {**result, "ok": status != "unavailable", "status": status}
        except _Blocked as exc:
            failure = {**result, "status": exc.status, "message": str(exc)}
            if exc.status == "verification_required":
                failure["risk"] = risk_verification(str(exc))
                keep_page = not page.is_closed()
                failure["browser_open"] = keep_page
                shot = CONFIG.screenshot_dir / f"insights-verification-{time.time_ns()}.png"
                try:
                    shot.parent.mkdir(parents=True, exist_ok=True)
                    await page.screenshot(path=str(shot), timeout=2500)
                except (Error, OSError):
                    pass
                else:
                    failure["screenshot"] = str(shot)
                if keep_page:
                    try:
                        await bring_page_to_front(page, "manual insights verification")
                    except Error:
                        pass
                    failure["browser_open"] = not page.is_closed()
            return failure
        except Error as exc:
            return {**result, "status": "detail_unavailable", "risk": risk_unknown(type(exc).__name__)}
        finally:
            if page is not None and not page.is_closed():
                page.remove_listener("response", data.receive)
                if not keep_page:
                    await page.close()
