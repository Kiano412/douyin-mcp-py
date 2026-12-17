"""Read-only comment fetching via passive response interception.

Opens the work's web page with the logged-in profile and captures
the comment-list JSON the page itself requests. No forged requests,
no signing, no cookie access. Needs local verification of the
comment endpoint shape on first run (fields parsed defensively).
"""
from __future__ import annotations

import json
import random
from pathlib import Path

from ..browser import BROWSER, goto
from ..config import CONFIG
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
    limit = max(1, min(limit, 200))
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
        await goto(page, f"https://www.douyin.com/video/{work_id}")
        for _ in range(8):
            await page.wait_for_timeout(random.randint(2500, 5000))
            for payload in payloads:
                for item in _extract_comments(payload):
                    c = parse_comment(item)
                    if c["comment_id"] and c["text"]:
                        found[c["comment_id"]] = c
            payloads.clear()
            if len(found) >= limit:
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
            "note": "0 comments may mean login wall, comments closed, "
                    "or endpoint shape changed; verify manually."}
