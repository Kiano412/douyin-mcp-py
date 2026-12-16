"""Headed-but-polite: automation must not steal OS focus.

Routine paths never bring the window to front; QR login / manual
verification are the deliberate exceptions. Controlled by
DOUYIN_AVOID_FOCUS_STEAL (default on).
"""
import asyncio
from unittest.mock import AsyncMock, MagicMock

from douyin_mcp import browser as browser_mod
from douyin_mcp.browser import BrowserManager, launch_args
from douyin_mcp.config import Config


def test_avoid_focus_steal_defaults_on(monkeypatch):
    monkeypatch.delenv("DOUYIN_AVOID_FOCUS_STEAL", raising=False)
    assert Config().avoid_focus_steal is True


def test_avoid_focus_steal_env_can_disable(monkeypatch):
    monkeypatch.setenv("DOUYIN_AVOID_FOCUS_STEAL", "0")
    assert Config().avoid_focus_steal is False


def test_launch_args_background_friendly_not_minimized(monkeypatch):
    monkeypatch.setattr(browser_mod.CONFIG, "avoid_focus_steal", True)
    monkeypatch.setattr(browser_mod.CONFIG, "headless", False)
    args = launch_args()
    assert "--disable-background-timer-throttling" in args
    assert "--disable-renderer-backgrounding" in args
    # User explicitly wants a normal visible window, just unfocused.
    assert "--start-minimized" not in args
    assert not any("headless" in a for a in args)


def test_launch_args_empty_when_disabled_or_headless(monkeypatch):
    monkeypatch.setattr(browser_mod.CONFIG, "avoid_focus_steal", False)
    monkeypatch.setattr(browser_mod.CONFIG, "headless", False)
    assert launch_args() == []
    monkeypatch.setattr(browser_mod.CONFIG, "avoid_focus_steal", True)
    monkeypatch.setattr(browser_mod.CONFIG, "headless", True)
    assert launch_args() == []


def test_foreground_helpers_noop_off_windows(monkeypatch):
    monkeypatch.setattr(browser_mod.sys, "platform", "linux")
    assert browser_mod._capture_foreground_window() is None
    assert browser_mod._restore_foreground_window(12345) is False
    assert browser_mod._restore_foreground_window(None) is False


def _fake_manager(monkeypatch):
    manager = BrowserManager()
    page = MagicMock()
    page.context.new_cdp_session = AsyncMock(
        return_value=MagicMock(send=AsyncMock())
    )
    ctx = MagicMock()
    ctx.new_page = AsyncMock(return_value=page)
    manager._context = ctx
    monkeypatch.setattr(browser_mod, "browser_action", _passthrough)
    return manager, page


async def _passthrough(action, *args, **kwargs):
    return await action(*args, **kwargs)


def test_new_page_background_restores_focus_and_emulates(monkeypatch):
    monkeypatch.setattr(browser_mod.CONFIG, "avoid_focus_steal", True)
    monkeypatch.setattr(browser_mod.CONFIG, "headless", False)
    monkeypatch.setattr(browser_mod, "_capture_foreground_window", lambda: 999)
    restored = []
    monkeypatch.setattr(
        browser_mod, "_restore_foreground_window", restored.append
    )
    manager, page = _fake_manager(monkeypatch)
    result = asyncio.run(manager.new_page())
    assert result is page
    assert restored == [999]
    page.context.new_cdp_session.assert_awaited_once()
    page.bring_to_front.assert_not_called()


def test_new_page_foreground_skips_restore(monkeypatch):
    monkeypatch.setattr(browser_mod.CONFIG, "avoid_focus_steal", True)
    monkeypatch.setattr(browser_mod.CONFIG, "headless", False)
    monkeypatch.setattr(browser_mod, "_capture_foreground_window", lambda: 999)
    restored = []
    monkeypatch.setattr(
        browser_mod, "_restore_foreground_window", restored.append
    )
    manager, page = _fake_manager(monkeypatch)
    asyncio.run(manager.new_page(foreground=True))
    assert restored == []
    page.context.new_cdp_session.assert_not_awaited()


def test_focus_emulation_failure_is_best_effort(monkeypatch):
    monkeypatch.setattr(browser_mod.CONFIG, "avoid_focus_steal", True)
    monkeypatch.setattr(browser_mod.CONFIG, "headless", False)
    monkeypatch.setattr(browser_mod, "_capture_foreground_window", lambda: None)
    manager, page = _fake_manager(monkeypatch)
    page.context.new_cdp_session = AsyncMock(side_effect=RuntimeError("no cdp"))
    assert asyncio.run(manager.new_page()) is page
