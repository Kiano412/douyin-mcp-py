"""同类品牌数据采集与分析（peer brand data).

Collect: keyword search page, passively intercept the page's own API
responses, keep items matching keyword rules + metric threshold.
Browse pacing is randomized. Collection only reads search responses.

Analyze: aggregate stored peer data into topic/metric patterns that
feed content planning. AI classification of topics happens outside
the MCP (the caller reads the stored JSON); this module provides
the deterministic statistics layer.
"""
from __future__ import annotations

import json
import logging
import random
import re
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from typing import Literal
from urllib.parse import quote, urlsplit

from playwright.async_api import Error

from .. import selectors as sel
from .human import human_scroll
from ..browser import BROWSER, goto
from ..config import CONFIG
from .risk import risk_verification

log = logging.getLogger(__name__)
_VERIFICATION_PROMPT = re.compile(
    r"点击两个形状相同的物体|拖动滑块|接收短信验证码|使用原设备扫码|本人验证|安全验证|账号异常|请完成验证"
)


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _peer_dir() -> Path:
    d = Path(CONFIG.media_dir).parent / "peer"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _extract_items(payload) -> list[dict]:
    """Find work items in any nested API payload shape."""
    found = []
    if isinstance(payload, dict):
        if payload.get("aweme_id") and isinstance(payload.get("statistics"), dict):
            found.append(payload)
        for v in payload.values():
            found.extend(_extract_items(v))
    elif isinstance(payload, list):
        for v in payload:
            found.extend(_extract_items(v))
    return found


def _title_hashtags(title: str) -> list[str]:
    return re.findall(r"#(\w+)", title)


def parse_peer_item(item: dict) -> dict:
    stats = item.get("statistics") or {}
    author = item.get("author") or {}
    title = (item.get("desc") or "").strip()
    video_id = str(item.get("aweme_id"))
    video = item.get("video") or {}
    kind = str(item.get("aweme_type"))
    duration_ms = video.get("duration") or item.get("duration")
    duration = duration_ms / 1000 if isinstance(duration_ms, (int, float)) and duration_ms > 0 else None
    images = item.get("images") or (item.get("image_post_info") or {}).get("images")
    is_video = not images and kind not in {"2", "68"} and (
        duration is not None or (kind in {"0", "4"} and bool(video.get("play_addr")))
    )
    hashtags = [tag["hashtag_name"] for tag in item.get("text_extra") or []
                if isinstance(tag, dict) and tag.get("type") == 1 and tag.get("hashtag_name")]
    return {
        "video_id": video_id,
        "video_url": f"https://www.douyin.com/video/{video_id}" if is_video and video_id.isascii() and video_id.isdigit() else None,
        "duration_seconds": duration if is_video else None,
        "title": title,
        "author": author.get("nickname"),
        "hashtags": list(dict.fromkeys(hashtags or _title_hashtags(title))),
        "author_followers": author.get("follower_count"),
        "create_time": item.get("create_time"),
        "play_count": stats.get("play_count"),
        "like_count": stats.get("digg_count"),
        "comment_count": stats.get("comment_count"),
        "collect_count": stats.get("collect_count"),
        "share_count": stats.get("share_count"),
    }


def _matches(work: dict, keywords: list[str], min_likes: int) -> bool:
    title = (work.get("title") or "").casefold()
    if keywords and not any(k.casefold() in title for k in keywords):
        return False
    likes = work.get("like_count")
    return likes is None or likes >= min_likes


async def _verification_on(page) -> dict | None:
    for frame in page.frames:
        try:
            prompt = frame.get_by_text(_VERIFICATION_PROMPT).and_(frame.locator(":visible"))
            if not await prompt.count():
                continue
            message = await prompt.first.inner_text(timeout=1000)
        except Error:
            continue
        result = {"ok": False, "status": "verification_required", "risk": risk_verification(message),
                  "persisted": False}
        shot = CONFIG.screenshot_dir / f"peer-verification-{time.time_ns()}.png"
        try:
            CONFIG.screenshot_dir.mkdir(parents=True, exist_ok=True)
            await page.screenshot(path=str(shot), timeout=4000)
            result["screenshot"] = str(shot)
        except (Error, OSError):
            log.info("Could not save the peer search verification screenshot")
        return result
    return None


async def collect_peer_data(keyword: str, limit: int = 20,
                            min_likes: int = 0,
                            match_keywords: list[str] | None = None,
                            persist: bool = True,
                            sort_by: Literal["relevance", "likes"] = "relevance",
                            video_only: bool = False) -> dict:
    """Search keyword, collect peer-brand works matching the rules.

    Random 3-8s pacing between scrolls. Stores merged deduped data
    under data/peer/ for analysis. With video_only=True, keep items with
    a video_url suitable for capture_video_audio. sort_by="likes" ranks
    a bounded sample of matching search results by displayed likes. Use
    video_id to join these metrics to capture and transcription work_id.
    """
    limit = max(1, min(limit, 50))
    keywords = match_keywords or [keyword]
    sample_size = min(50, max(20, limit * 2)) if sort_by == "likes" else limit
    payloads: list = []

    async def on_response(response):
        try:
            path = urlsplit(response.url).path
            if path.startswith("/aweme/v1/web/search/") and "json" in (response.headers.get("content-type") or ""):
                payloads.append(await response.json())
        except Exception:
            pass

    page = await BROWSER.new_page()
    try:
        page.on("response", on_response)
        await goto(page, sel.WEB_SEARCH.format(keyword=quote(keyword)))
        if verification := await _verification_on(page):
            return verification
        works: dict[str, dict] = {}
        for iteration in range(6):
            await page.wait_for_timeout(random.randint(3000, 8000))
            if verification := await _verification_on(page):
                return verification
            for payload in payloads:
                for item in _extract_items(payload):
                    work = parse_peer_item(item)
                    if (not video_only or work["video_url"]) and _matches(work, keywords, min_likes):
                        works[work["video_id"]] = work
            payloads.clear()
            if len(works) >= sample_size or iteration == 5:
                break
            try:
                await human_scroll(page)
            except Error:
                break
        candidates = list(works.values())
        if sort_by == "likes":
            candidates.sort(key=lambda work: work["like_count"] if work["like_count"] is not None else -1, reverse=True)
        result = candidates[:limit]
    finally:
        if not page.is_closed():
            await page.close()

    summary = {"ok": True, "keyword": keyword, "collected": len(result), "works": result,
               "sort_by": sort_by, "candidates_scanned": len(candidates)}
    if not persist:
        return {**summary, "persisted": False}
    if not result:
        return {**summary, "persisted": False,
                "note": "No matching results were captured. The saved data was left untouched."}
    store = _peer_dir() / "peer-data.json"
    existing = []
    if store.exists():
        try:
            existing = json.loads(store.read_text(encoding="utf-8")).get("works", [])
        except (ValueError, OSError):
            existing = []
    merged = {w["video_id"]: w for w in existing}
    for w in result:
        merged[w["video_id"]] = {**w, "keyword": keyword, "collected_at": _now()}
    store.write_text(json.dumps(
        {"updated_at": _now(), "works": list(merged.values())},
        ensure_ascii=False, indent=1), encoding="utf-8")
    return {**summary, "total_stored": len(merged), "persisted": True, "path": str(store)}


def analyze_peer_data(top_n: int = 10) -> dict:
    """Aggregate stored peer data: top works, title terms, metric medians."""
    store = _peer_dir() / "peer-data.json"
    if not store.exists():
        return {"ok": False, "error": "no peer data yet; run collect_peer_data first"}
    works = json.loads(store.read_text(encoding="utf-8")).get("works", [])
    if not works:
        return {"ok": False, "error": "peer data empty"}

    def metric_median(key):
        vals = [w[key] for w in works if isinstance(w.get(key), (int, float))]
        return median(vals) if vals else None

    terms = Counter()
    names = {}
    for w in works:
        hashtags = w.get("hashtags") or _title_hashtags(w.get("title") or "")
        for tag in hashtags:
            names.setdefault(tag.casefold(), tag)
        terms.update(dict.fromkeys(tag.casefold() for tag in hashtags).keys())
    top = sorted(works, key=lambda w: w.get("like_count") or 0,
                 reverse=True)[:top_n]
    return {
        "ok": True, "count": len(works),
        "median_like": metric_median("like_count"),
        "median_comment": metric_median("comment_count"),
        "median_collect": metric_median("collect_count"),
        "top_hashtags": [(names[key], count) for key, count in terms.most_common(15)],
        "top_works": top,
        "hint": "Feed top_works titles to AI for topic/hook analysis; "
                "compare against own collect_snapshot deltas.",
    }
