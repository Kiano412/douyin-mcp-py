"""Web-surface search with graceful degradation."""
from __future__ import annotations

import logging
import re
from urllib.parse import quote

from .. import selectors as sel
from ..browser import BROWSER, goto

log = logging.getLogger(__name__)


async def _parse_cards(page, limit: int) -> list[dict]:
    for selector in sel.SEARCH_CARD_SELECTORS:
        try:
            cards = page.locator(selector)
            count = await cards.count()
        except Exception:
            continue
        if count == 0:
            continue
        results = []
        for i in range(min(count, limit)):
            card = cards.nth(i)
            try:
                text = (await card.inner_text(timeout=3000)).strip()
                link = None
                anchor = card.locator("a[href*='/video/']").first
                if await anchor.count() > 0:
                    link = await anchor.get_attribute("href")
                lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
                results.append(
                    {
                        "title": lines[0] if lines else "",
                        "raw_lines": lines[:6],
                        "link": link,
                    }
                )
            except Exception:
                continue
        if results:
            return results
    return []


async def search_posts(keyword: str, limit: int = 10) -> dict:
    """Search Douyin web for videos matching keyword."""
    limit = max(1, min(limit, 30))
    url = sel.WEB_SEARCH.format(keyword=quote(keyword))
    page = await BROWSER.new_page()
    try:
        try:
            await goto(page, url)
        except Exception as exc:
            return {
                "keyword": keyword,
                "results": [],
                "error": f"navigation failed: {type(exc).__name__}: {exc}",
            }
        await page.wait_for_timeout(3000)
        results = await _parse_cards(page, limit)
        if results:
            return {"keyword": keyword, "count": len(results), "results": results}
        # Degrade: return a raw text summary so the caller still gets signal.
        try:
            body = await page.inner_text("body", timeout=5000)
        except Exception:
            body = ""
        body = re.sub(r"\n{3,}", "\n\n", body).strip()
        return {
            "keyword": keyword,
            "count": 0,
            "results": [],
            "degraded": True,
            "url": page.url,
            "raw_text_summary": body[:2000],
            "hint": "Card selectors matched nothing; layout may have changed "
            "or login/verification is required.",
        }
    finally:
        await page.close()
