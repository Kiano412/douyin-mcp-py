"""Login-state tools: status check, QR code capture, logout."""
from __future__ import annotations

import base64
import logging
import time

from mcp.server.fastmcp import Image
from playwright.async_api import Page

from .. import selectors as sel
from ..browser import BROWSER, bring_page_to_front, goto
from ..config import CONFIG
from ..operation_log import audit_write, describe_operation
from ..safety import CONFIRM_STORE, OPERATION_LOCK, SafetyError

log = logging.getLogger(__name__)
_login_pages: dict[str, Page] = {}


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
    """Verify login, including after a user scans the QR code in the open browser."""
    url = _surface_url(surface)
    async with OPERATION_LOCK:
        scan_page = _login_pages.get(surface)
        if scan_page is not None and not scan_page.is_closed():
            info = await _detect_login(scan_page)
            if info["logged_in"]:
                _login_pages.pop(surface)
                await scan_page.close()
            else:
                info["login_page_open"] = True
            return {"surface": surface, **info}
        _login_pages.pop(surface, None)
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
    """Open a login page and keep it available for the user to scan the QR code.

    Ask the user to scan with their Douyin app and confirm on their phone.
    Then call check_login_status with the same surface. Call again for a
    fresh page if the QR code expires.
    """
    url = _surface_url(surface)
    async with OPERATION_LOCK:
        previous = _login_pages.pop(surface, None)
        if previous is not None and not previous.is_closed():
            await previous.close()
        return await _open_login_page(surface, url)


async def _capture_qrcode(page: Page) -> bytes | None:
    for selector in sel.QRCODE_SELECTORS:
        try:
            image = page.locator(selector).first
            if await image.count() > 0 and await image.is_visible():
                return await image.screenshot()
        except Exception:
            continue

    # Creator Center also renders the QR as an inline image with generated
    # classes. Only use a unique, visible square in the scan-login view.
    prompt = page.get_by_text("扫码登录").and_(page.locator(":visible"))
    if await prompt.count():
        images = page.locator("img[src^='data:image/']:visible")
        matches = await images.evaluate_all("""images => images.flatMap((image, index) => {
            const {width, height} = image.getBoundingClientRect();
            return width >= 110 && width <= 260 && Math.abs(width - height) < 10
                ? [index] : [];
        })""")
        if len(matches) == 1:
            return await images.nth(matches[0]).screenshot()
    return None


async def _open_login_page(surface: str, url: str) -> list:
    page = await BROWSER.new_page(foreground=True)
    try:
        await goto(page, url)
        # QR login needs the user's eyes: surface the window on purpose.
        await bring_page_to_front(page, "QR login")
        await page.wait_for_timeout(3000)
        info = await _detect_login(page)
        if info["logged_in"]:
            return [f"Already logged in on {surface} (nickname: {info['nickname']})."]
        if png := await _capture_qrcode(page):
            _login_pages[surface] = page
            return [
                "Scan the QR code in the browser or below using the Douyin app. "
                "After confirming on your phone, call check_login_status.",
                Image(data=png, format="png"),
            ]
        # Fallback: full-page screenshot for debugging.
        CONFIG.ensure_dirs()
        shot = CONFIG.screenshot_dir / f"login-{surface}-{int(time.time())}.png"
        png = await page.screenshot(path=str(shot))
        _login_pages[surface] = page
        return [
            "The login page is open. Use the browser to locate the QR code or "
            "complete any verification shown, then call check_login_status. "
            f"Full-page screenshot saved to {shot}.",
            Image(data=png, format="png"),
        ]
    finally:
        if _login_pages.get(surface) is not page:
            await page.close()


async def prepare_delete_cookies() -> dict:
    """Preview a logout and return a one-time confirm token.

    Does NOT log out. Review, then call delete_cookies(confirm_token)
    within 10 minutes. Same two-step pattern as publishing, so a stray
    or mistaken tool call cannot wipe the login state.
    """
    token = CONFIRM_STORE.prepare("delete_cookies", {"action": "wipe_profile"})
    return {
        "preview": {
            "action": "wipe browser profile (log out completely)",
            "effect": "login state is deleted; next use needs a fresh QR login",
        },
        "confirm_token": token,
        "expires_in_seconds": CONFIRM_STORE.ttl,
        "next_step": "Review, then call delete_cookies(confirm_token).",
    }


@audit_write("delete_cookies")
async def delete_cookies(confirm_token: str = "") -> dict:
    """Log out completely by wiping the browser profile (login state).

    Requires the one-time token from prepare_delete_cookies. Runs under
    the same lock as publishing, so it can never land mid-publish, and
    refuses while a submission is still pending verification.
    """
    if not confirm_token:
        return {
            "ok": False,
            "status": "confirmation_required",
            "message": (
                "delete_cookies is two-step: call prepare_delete_cookies "
                "first, review the preview, then pass its confirm_token."
            ),
        }
    describe_operation(summary="Clear the dedicated browser profile and sign out.")
    async with OPERATION_LOCK:
        # Import here to avoid a module cycle at import time.
        from . import publish

        expired = await publish._expire_pending_if_needed()
        if publish._pending_publish is not None:
            return {
                "ok": False,
                "status": "pending_publish",
                "publish_id": publish._pending_publish.publish_id,
                "message": (
                    "A submission is still pending verification; logging "
                    "out now would strand it. Resolve it via "
                    "check_publish_status first (or force_clear it after "
                    "verifying in content management)."
                ),
            }
        try:
            CONFIRM_STORE.consume(confirm_token, "delete_cookies")
        except SafetyError as exc:
            return {"ok": False, "status": "invalid_token", "message": str(exc)}
        await BROWSER.wipe_profile()
        _login_pages.clear()
    result = {"ok": True, "message": "Browser profile wiped; next use needs a fresh QR login."}
    if expired is not None:
        result["expired_pending"] = expired
    return result


# Kept for callers that prefer plain base64 text over MCP image content.
def png_to_base64(png: bytes) -> str:
    return base64.b64encode(png).decode("ascii")
