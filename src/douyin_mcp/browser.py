"""Playwright persistent-context manager.

One long-lived browser context backed by an on-disk profile so the QR
login survives restarts. The profile directory contains login state and
must be treated like a credential (gitignored, 0700).

Focus policy (headed mode): automation must not steal OS focus.
Routine paths never call ``bring_to_front``; Chromium launches with
background-throttling disabled so an unfocused window still renders,
page focus is emulated over CDP, and on Windows the previously
foreground window is restored after launch / new-tab creation if
Chrome grabbed focus. QR login and manual verification are the
deliberate exceptions (see :func:`bring_page_to_front`).
Disable with ``DOUYIN_AVOID_FOCUS_STEAL=0``.
"""
from __future__ import annotations

import asyncio
import logging
import random
import shutil
import sys
from collections.abc import Awaitable, Callable
from typing import ParamSpec, TypeVar

from playwright.async_api import BrowserContext, Page, async_playwright

from .config import CONFIG

log = logging.getLogger(__name__)
P = ParamSpec("P")
T = TypeVar("T")
_action_lock = asyncio.Lock()


async def browser_action(action: Callable[P, Awaitable[T]], /, *args: P.args, **kwargs: P.kwargs) -> T:
    """Space out browser actions, including actions from concurrent tool calls."""
    async with _action_lock:
        await asyncio.sleep(random.uniform(0.8, 1.5))
        return await action(*args, **kwargs)


def _no_focus_steal_enabled() -> bool:
    return bool(CONFIG.avoid_focus_steal) and not CONFIG.headless


def launch_args() -> list[str]:
    """Chromium flags for headed-but-unfocused operation.

    Deliberately NOT ``--start-minimized`` / headless: the window stays
    a normal visible window, it just should not take focus, and the
    page must not be throttled for being in the background.
    """
    if not _no_focus_steal_enabled():
        return []
    return [
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-timer-throttling",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
    ]


def _capture_foreground_window() -> int | None:
    """Windows: handle of the currently-foreground window, else None."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        return int(ctypes.windll.user32.GetForegroundWindow()) or None
    except Exception:
        return None


def _restore_foreground_window(hwnd: int | None) -> bool:
    """Windows best-effort: give focus back to ``hwnd`` if Chrome took it.

    No-op on non-Windows or when focus never moved. Never raises.
    AttachThreadInput is the standard workaround for Windows refusing
    SetForegroundWindow from a background process.
    """
    if not hwnd or sys.platform != "win32":
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        if user32.GetForegroundWindow() == hwnd or not user32.IsWindow(hwnd):
            return False
        fg_thread = user32.GetWindowThreadProcessId(
            user32.GetForegroundWindow(), None
        )
        target_thread = user32.GetWindowThreadProcessId(hwnd, None)
        current_thread = kernel32.GetCurrentThreadId()
        attached = []
        for thread in {fg_thread, target_thread}:
            if thread and thread != current_thread:
                if user32.AttachThreadInput(current_thread, thread, True):
                    attached.append(thread)
        try:
            user32.BringWindowToTop(hwnd)
            return bool(user32.SetForegroundWindow(hwnd))
        finally:
            for thread in attached:
                user32.AttachThreadInput(current_thread, thread, False)
    except Exception:
        log.debug("foreground restore failed", exc_info=True)
        return False


async def bring_page_to_front(page: Page, reason: str = "") -> None:
    """Deliberately surface the browser (QR login / verification only)."""
    log.info("bringing browser to front (%s)", reason or "manual attention")
    await browser_action(page.bring_to_front)


class BrowserManager:
    def __init__(self):
        self._playwright = None
        self._context: BrowserContext | None = None
        self._lock = asyncio.Lock()
        self._cdp_sessions: list = []

    async def context(self) -> BrowserContext:
        async with self._lock:
            if self._context is None:
                CONFIG.ensure_dirs()
                previous_foreground = (
                    _capture_foreground_window()
                    if _no_focus_steal_enabled()
                    else None
                )
                self._playwright = await async_playwright().start()
                kwargs = dict(
                    user_data_dir=str(CONFIG.profile_dir),
                    headless=CONFIG.headless,
                    no_viewport=True,  # real window size; a fixed viewport is a fingerprint
                    locale="zh-CN",
                    timezone_id="Asia/Shanghai",
                )
                args = launch_args()
                if CONFIG.audio_capture and not CONFIG.headless:
                    # Only this Playwright debugging pipe controls unpacked extensions.
                    args.append("--enable-unsafe-extension-debugging")
                    kwargs["ignore_default_args"] = ["--disable-extensions"]
                if args:
                    kwargs["args"] = args
                if CONFIG.channel:
                    kwargs["channel"] = CONFIG.channel
                self._context = await self._playwright.chromium.launch_persistent_context(
                    **kwargs
                )
                if previous_foreground:
                    # Chrome activates its window on launch; hand focus
                    # back. Activation can land a beat after launch
                    # returns, so retry once shortly after.
                    _restore_foreground_window(previous_foreground)
                    asyncio.get_running_loop().call_later(
                        0.6, _restore_foreground_window, previous_foreground
                    )
                log.info(
                    "browser started (headless=%s channel=%s "
                    "avoid_focus_steal=%s)",
                    CONFIG.headless,
                    CONFIG.channel or "chromium",
                    _no_focus_steal_enabled(),
                )
            return self._context

    async def new_page(self, *, foreground: bool = False) -> Page:
        """Open a tab without stealing OS focus (unless foreground=True).

        ``foreground=True`` is reserved for pages the user must see
        and act on (QR login, manual verification).
        """
        ctx = await self.context()
        background = _no_focus_steal_enabled() and not foreground
        previous_foreground = (
            _capture_foreground_window() if background else None
        )
        page = await browser_action(ctx.new_page)
        page.set_default_timeout(CONFIG.nav_timeout_ms)
        page.set_default_navigation_timeout(CONFIG.nav_timeout_ms)
        if background:
            await self._emulate_focus(page)
            if previous_foreground:
                _restore_foreground_window(previous_foreground)
        return page

    async def _emulate_focus(self, page: Page) -> None:
        """Make the page behave as focused while its window is not.

        Best-effort: failure must not break the tool call.
        """
        try:
            session = await page.context.new_cdp_session(page)
            await session.send(
                "Emulation.setFocusEmulationEnabled", {"enabled": True}
            )
            self._cdp_sessions.append(session)
        except Exception:
            log.debug("focus emulation unavailable", exc_info=True)

    async def close(self) -> None:
        async with self._lock:
            self._cdp_sessions.clear()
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
    await browser_action(page.goto, url, wait_until="domcontentloaded")
    try:
        await page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:
        pass  # busy pages (video feeds) may never go idle; proceed anyway
