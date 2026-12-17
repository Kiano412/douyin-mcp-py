"""Edit work visibility (public/private) via creator center.

Two-step like publishing: prepare_set_visibility previews and issues
a token, confirm_set_visibility executes. UI path is text-driven and
needs local verification on first run; every step fails closed with
a screenshot instead of guessing.
"""
from __future__ import annotations

import re
import time

from .. import selectors as sel
from ..browser import BROWSER, goto
from ..config import CONFIG
from ..safety import CONFIRM_STORE, OPERATION_LOCK, SafetyError
from .cover import _click_first_text, _wait
from .human import human_click
from .risk import risk_none, risk_unknown

LABELS = {"private": "仅自己可见", "public": "公开"}


async def prepare_set_visibility(work_id: str, visibility: str, title: str = "") -> dict:
    if visibility not in LABELS:
        raise SafetyError("visibility must be 'public' or 'private'")
    token = CONFIRM_STORE.prepare(
        "set_visibility",
        {"work_id": work_id, "visibility": visibility, "title": title})
    return {"ok": True, "preview": {"work_id": work_id,
            "visibility": visibility}, "confirm_token": token,
            "note": "call confirm_set_visibility with this token"}


async def confirm_set_visibility(confirm_token: str) -> dict:
    payload = CONFIRM_STORE.consume(confirm_token, "set_visibility")
    async with OPERATION_LOCK:
        page = await BROWSER.new_page()
        try:
            await goto(page, sel.CREATOR_MANAGE)
            await page.wait_for_timeout(3000)
            # Locate the work card by id link, open its action menu.
            # Manage cards carry no work-id link (verified 2026-12-17);
            # locate by title text, entry label is 设置权限.
            title = payload.get("title") or ""
            if title:
                card = page.get_by_text(title, exact=False).first
                if not await card.count():
                    return _fail(page, "work title not found on manage page")
                await card.scroll_into_view_if_needed()
                await _wait(page, 600)
            menu = None
            if title:
                # Scope to the card container holding this title so we
                # never click another work's 设置权限.
                for depth in ("xpath=ancestor::div[3]", "xpath=ancestor::div[5]"):
                    scope = page.get_by_text(title, exact=False).first.locator(depth)
                    cand = scope.get_by_text("设置权限", exact=True).first
                    if await cand.count() and await cand.is_visible():
                        menu = cand
                        break
            if menu is None:
                return _fail(page, "设置权限 not found in title card; "
                                   "pass exact title from collect_snapshot")
            if not await menu.count() or not await menu.is_visible():
                return _fail(page, "设置权限 entry not found")
            await human_click(page, menu)
            await _wait(page, 1000)
            label = LABELS[payload["visibility"]]
            option = page.locator("label").filter(
                has_text=re.compile(rf"^\s*{label}\s*$")).first
            if not await option.count():
                option = page.get_by_text(label, exact=True).first
            if not await option.count() or not await option.is_visible():
                return _fail(page, f"visibility option {label} not found")
            await human_click(page, option)
            await _wait(page, 600)
            if not await _click_first_text(page, ["确定", "确认", "保存"]):
                return _fail(page, "confirm button not found")
            await _wait(page, 2000)
            return {"ok": True, "work_id": payload["work_id"],
                    "visibility": payload["visibility"],
                    "risk": risk_none(),
                    "note": "verify via collect_snapshot status fields"}
        finally:
            if not page.is_closed():
                await page.close()


def _fail(page, detail: str) -> dict:
    return {"ok": False, "error": detail, "risk": risk_unknown(),
            "note": "nothing changed; screenshot the manage page and "
                    "report the actual menu texts"}
