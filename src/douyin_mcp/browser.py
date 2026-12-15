"""Playwright persistent-context manager.

One long-lived browser context backed by an on-disk profile so the QR
login survives restarts. The profile directory contains login state and
must be treated like a credential (gitignored, 0700).
"""
from __future__ import annotations

import asyncio
import logging
import shutil

from playwright.async_api import BrowserContext, Page, async_playwright

from .config import CONFIG

log = logging.getLogger(__name__)


class BrowserManager:
    def __init__(self):
        self._playwright = None
        self._context: BrowserContext | None = None
        self._lock = asyncio.Lock()

    async def context(self) -> BrowserContext:
        async with self._lock:
            if self._context is None:
                CONFIG.ensure_dirs()
                self._playwright = await async_playwright().start()
                kwargs = dict(
                    user_data_dir=str(CONFIG.profile_dir),
                    headless=CONFIG.headless,
                    viewport={"width": 1280, "height": 900},
                    locale="zh-CN",
                    timezone_id="Asia/Shanghai",
                )
                if CONFIG.channel:
                    kwargs["channel"] = CONFIG.channel
                self._context = await self._playwright.chromium.launch_persistent_context(
                    **kwargs
                )
                log.info(
                    "browser started (headless=%s channel=%s)",
                    CONFIG.headless,
                    CONFIG.channel or "chromium",
                )
            return self._context

    async def new_page(self) -> Page:
        ctx = await self.context()
        page = await ctx.new_page()
        page.set_default_timeout(CONFIG.nav_timeout_ms)
        page.set_default_navigation_timeout(CONFIG.nav_timeout_ms)
        return page

    async def close(self) -> None:
        async with self._lock:
            if self._context is not None:
                await self._context.close()
                self._context = None
            if self._playwright is not None:
                await self._playwright.stop()
                self._playwright = None

    async def wipe_profile(self) -> None:
        """Log out: close the browser and delete the profile directory."""
        await self.close()
        if CONFIG.profile_dir.exists():
            shutil.rmtree(CONFIG.profile_dir)
        CONFIG.ensure_dirs()


BROWSER = BrowserManager()


async def goto(page: Page, url: str) -> None:
    """Navigate, tolerating slow networks (DOM ready is enough)."""
    await page.goto(url, wait_until="domcontentloaded")
    try:
        await page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:
        pass  # busy pages (video feeds) may never go idle; proceed anyway
