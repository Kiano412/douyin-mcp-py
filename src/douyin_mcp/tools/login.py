"""Login-state tools: status check, QR code capture, logout."""
from __future__ import annotations

import base64
import logging
import time

from mcp.server.fastmcp import Image

from .. import selectors as sel
from ..browser import BROWSER, goto
from ..config import CONFIG

log = logging.getLogger(__name__)


def _surface_url(surface: str) -> str:
    if surface not in sel.SURFACES:
        raise ValueError(f"surface must be one of {list(sel.SURFACES)}, got {surface!r}")
    return sel.SURFACES[surface]


async def _detect_login(page) -> dict:
    """Heuristic login detection from page content. Never raises."""
    result = {"logged_in": False, "nickname": None, "url": page.url}
    try:
        title = await page.title()
        result["title"] = title
    except Exception:
        result["title"] = None
    # Redirected to a login/passport page => not logged in.
    if any(k in page.url for k in ("login", "passport", "sso")):
        return result
    try:
        body_text = await page.inner_text("body", timeout=5000)
    except Exception:
        body_text = ""
    for selector in sel.LOGGED_IN_SELECTORS:
        try:
            if await page.locator(selector).count() > 0:
                result["logged_in"] = True
                break
        except Exception:
            continue
    # The creator center currently renders its account avatar in a div,
    # rather than an img with an avatar class.
    if not result["logged_in"] and page.url.startswith(sel.CREATOR_HOME):
        try:
            avatar = page.locator("[class*='avatar-wrapper']").first
            if await avatar.count() > 0 and await avatar.is_visible():
                result["logged_in"] = True
        except Exception:
            pass
    if not result["logged_in"] and any(t in body_text for t in sel.LOGIN_PROMPT_TEXTS):
        result["logged_in"] = False
    if result["logged_in"]:
        for selector in sel.NICKNAME_SELECTORS:
            try:
                el = page.locator(selector).first
                if await el.count() > 0:
                    text = (await el.inner_text(timeout=2000)).strip()
                    if text:
                        result["nickname"] = text[:50]
                        break
            except Exception:
                continue
    return result


async def check_login_status(surface: str = "creator") -> dict:
    """Open the creator center (or web) and report login state."""
    url = _surface_url(surface)
    page = await BROWSER.new_page()
    try:
        try:
            await goto(page, url)
        except Exception as exc:  # network / risk-control interstitial etc.
            return {
                "surface": surface,
                "logged_in": False,
                "error": f"navigation failed: {type(exc).__name__}: {exc}",
                "hint": "Run locally with a real network; cloud IPs are often blocked.",
            }
        await page.wait_for_timeout(2000)
        info = await _detect_login(page)
        return {"surface": surface, **info}
    finally:
        await page.close()


async def get_login_qrcode(surface: str = "creator") -> list:
    """Open the login page and return the QR code image (base64 PNG).

    Scan it with the Douyin app of the account you own. QR codes expire
    quickly (typically a few minutes); call again for a fresh one.
    """
    url = _surface_url(surface)
    page = await BROWSER.new_page()
    try:
        await goto(page, url)
        await page.wait_for_timeout(3000)
        info = await _detect_login(page)
        if info["logged_in"]:
            return [f"Already logged in on {surface} (nickname: {info['nickname']})."]
        for selector in sel.QRCODE_SELECTORS:
            try:
                el = page.locator(selector).first
                if await el.count() > 0 and await el.is_visible():
                    png = await el.screenshot()
                    return [
                        "Scan this QR code with the Douyin app (expires in a few "
                        "minutes). Then call check_login_status to verify.",
                        Image(data=png, format="png"),
                    ]
            except Exception:
                continue
        # Fallback: full-page screenshot for debugging.
        CONFIG.ensure_dirs()
        shot = CONFIG.screenshot_dir / f"login-{surface}-{int(time.time())}.png"
        png = await page.screenshot(path=str(shot))
        return [
            "QR code element not found (page layout may have changed, or a "
            f"verification challenge is shown). URL: {page.url} "
            f"Title: {info.get('title')}. Full-page screenshot saved to {shot}.",
            Image(data=png, format="png"),
        ]
    finally:
        await page.close()


async def delete_cookies() -> dict:
    """Log out completely by wiping the browser profile (login state)."""
    await BROWSER.wipe_profile()
    return {"ok": True, "message": "Browser profile wiped; next use needs a fresh QR login."}


# Kept for callers that prefer plain base64 text over MCP image content.
def png_to_base64(png: bytes) -> str:
    return base64.b64encode(png).decode("ascii")
