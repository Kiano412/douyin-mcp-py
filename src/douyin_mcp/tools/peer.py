"""同类品牌数据采集与分析（peer brand data).

Collect: keyword search page, passively intercept the page's own API
responses, keep items matching keyword rules + metric threshold.
Browse pacing is randomized; optional like/collect interactions are
off by default and low-probability when enabled.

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
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from playwright.async_api import Error

from .. import selectors as sel
from .human import human_scroll
from ..browser import BROWSER, browser_action, goto
from ..config import CONFIG

log = logging.getLogger(__name__)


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


def parse_peer_item(item: dict) -> dict:
    stats = item.get("statistics") or {}
    author = item.get("author") or {}
    return {
        "video_id": str(item.get("aweme_id")),
        "title": (item.get("desc") or "").strip(),
        "author": author.get("nickname"),
        "author_followers": author.get("follower_count"),
        "create_time": item.get("create_time"),
        "play_count": stats.get("play_count"),
        "like_count": stats.get("digg_count"),
        "comment_count": stats.get("comment_count"),
        "collect_count": stats.get("collect_count"),
        "share_count": stats.get("share_count"),
    }


def _matches(work: dict, keywords: list[str], min_likes: int) -> bool:
    title = work.get("title") or ""
    if keywords and not any(k in title for k in keywords):
        return False
    likes = work.get("like_count")
    return likes is None or likes >= min_likes


async def collect_peer_data(keyword: str, limit: int = 20,
                            min_likes: int = 0,
                            match_keywords: list[str] | None = None,
                            persist: bool = True) -> dict:
    """Search keyword, collect peer-brand works matching the rules.

    Random 3-8s pacing between scrolls. Stores merged deduped data
    under data/peer/ for analysis. Read-only: no like/collect here;
    interaction stays manual to keep account behavior clean.
    """
    limit = max(1, min(limit, 50))
    keywords = match_keywords or [keyword]
    payloads: list = []

    async def on_response(response):
        try:
            if "json" in (response.headers.get("content-type") or ""):
                payloads.append(await response.json())
        except Exception:
            pass

    page = await BROWSER.new_page()
    try:
        page.on("response", on_response)
        await goto(page, sel.WEB_SEARCH.format(keyword=quote(keyword)))
        works: dict[str, dict] = {}
        for _ in range(6):
            await page.wait_for_timeout(random.randint(3000, 8000))
            for payload in payloads:
                for item in _extract_items(payload):
                    work = parse_peer_item(item)
                    if _matches(work, keywords, min_likes):
                        works[work["video_id"]] = work
            payloads.clear()
            if len(works) >= limit:
                break
            try:
                await human_scroll(page)
            except Error:
                break
        result = list(works.values())[:limit]
    finally:
        if not page.is_closed():
            await page.close()

    if not persist:
        return {"ok": True, "keyword": keyword, "collected": len(result),
                "works": result, "persisted": False}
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
    return {"ok": True, "keyword": keyword, "collected": len(result),
            "total_stored": len(merged), "works": result,
            "note": "0 collected may mean login/verification required "
                    "or selectors/API changed; check manually, do not loop."}


def analyze_peer_data(top_n: int = 10) -> dict:
    """Aggregate stored peer data: top works, title terms, metric medians."""
    if not persist:
        return {"ok": True, "keyword": keyword, "collected": len(result),
                "works": result, "persisted": False}
    store = _peer_dir() / "peer-data.json"
    if not store.exists():
        return {"ok": False, "error": "no peer data yet; run collect_peer_data first"}
    works = json.loads(store.read_text(encoding="utf-8")).get("works", [])
    if not works:
        return {"ok": False, "error": "peer data empty"}

    def median(key):
        vals = sorted(w[key] for w in works if isinstance(w.get(key), (int, float)))
        return vals[len(vals) // 2] if vals else None

    terms = Counter()
    for w in works:
        for tag in re.findall(r"#(\S+)", w.get("title") or ""):
            terms[tag] += 1
    top = sorted(works, key=lambda w: w.get("like_count") or 0,
                 reverse=True)[:top_n]
    return {
        "ok": True, "count": len(works),
        "median_like": median("like_count"),
        "median_comment": median("comment_count"),
        "median_collect": median("collect_count"),
        "top_hashtags": terms.most_common(15),
        "top_works": top,
        "hint": "Feed top_works titles to AI for topic/hook analysis; "
                "compare against own collect_snapshot deltas.",
    }
