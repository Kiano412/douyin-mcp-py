"""Read-only comment fetching via passive response interception.

Opens the work's web page with the logged-in profile and captures
the comment-list JSON the page itself requests. No forged requests,
no signing, no cookie access. Needs local verification of the
comment endpoint shape on first run (fields parsed defensively).
"""
from __future__ import annotations

import json
import random
import re
from pathlib import Path

from ..browser import BROWSER, browser_action, goto
from ..config import CONFIG
from .collect import list_works
from .human import human_scroll


def parse_comment(item: dict) -> dict:
    user = item.get("user") or {}
    return {
        "comment_id": str(item.get("cid") or item.get("comment_id") or ""),
        "text": item.get("text") or "",
        "author": user.get("nickname") or "",
        "like_count": item.get("digg_count"),
        "reply_count": item.get("reply_comment_total"),
        "create_time": item.get("create_time"),
        "ip_label": item.get("ip_label") or "",
    }


def _extract_comments(payload) -> list[dict]:
    out = []
    if isinstance(payload, dict):
        comments = payload.get("comments")
        if isinstance(comments, list):
            out.extend(c for c in comments if isinstance(c, dict))
        for v in payload.values():
            out.extend(_extract_comments(v))
    elif isinstance(payload, list):
        for v in payload:
            out.extend(_extract_comments(v))
    return out


async def fetch_own_work_comments(work_id: str, limit: int = 50) -> dict:
    """Fetch top-level comments of one of OUR OWN works, read-only.

    Scope is own works only: this feeds reply/ops analysis for the
    account we operate, not scraping other creators' comment sections.

    Persists to data/comments/<work_id>.json. Pacing: human scroll,
    stops at limit or when no new comments arrive.
    """
    if not re.fullmatch(r"[0-9]+", work_id):
        return {"ok": False, "error": "work_id must be a numeric Douyin work ID"}
    limit = max(1, min(limit, 200))
    own_works = await list_works(limit=100)
    work = next((w for w in own_works.get("works", []) if str(w["work_id"]) == work_id), None)
    kind = "note" if work and str(work.get("aweme_type")) in {"2", "68"} else "video"
    payloads: list = []

    async def on_response(response):
        try:
            if "comment" in response.url and "json" in (
                response.headers.get("content-type") or ""
            ):
                payloads.append(await response.json())
        except Exception:
            pass

    page = await BROWSER.new_page()
    found: dict[str, dict] = {}
    try:
        page.on("response", on_response)
        await goto(page, f"https://www.douyin.com/{kind}/{work_id}")
        # A photo post starts on Recommendations and fetches comments
        # only when the comments tab is selected.
        tab = page.get_by_text(re.compile(r"^评论\s*[(（]\s*[\d.]+\s*[万亿]?\s*[)）]$"))
        tab = tab.and_(page.locator(":visible"))
        if await tab.count() == 1:
            await browser_action(tab.click, timeout=6000)
        for _ in range(8):
            await page.wait_for_timeout(random.randint(2500, 5000))
            for payload in payloads:
                for item in _extract_comments(payload):
                    c = parse_comment(item)
                    if c["comment_id"] and c["text"]:
                        found[c["comment_id"]] = c
            has_more = next((p["has_more"] for p in reversed(payloads)
                             if isinstance(p, dict) and "has_more" in p), None)
            payloads.clear()
            if len(found) >= limit or has_more in (0, False):
                break
            await human_scroll(page)
    finally:
        if not page.is_closed():
            await page.close()

    comments = list(found.values())[:limit]
    out_dir = Path(CONFIG.media_dir).parent / "comments"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{work_id}.json").write_text(
        json.dumps({"work_id": work_id, "comments": comments},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": bool(comments), "work_id": work_id,
            "count": len(comments), "comments": comments,
            "scope": "top_level", "source": f"https://www.douyin.com/{kind}/{work_id}",
            "note": "0 comments may mean login wall, comments closed, "
                    "or endpoint shape changed; verify manually."}
