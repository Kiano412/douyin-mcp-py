import asyncio
from unittest.mock import AsyncMock

from playwright.async_api import Locator, Page

from douyin_mcp.tools import login


def test_scan_page_stays_open_until_login_is_verified(monkeypatch):
    scan_page = AsyncMock(spec=Page)
    scan_page.is_closed.return_value = False
    qr = AsyncMock(spec=Locator)
    scan_page.locator.return_value.first = qr
    qr.count.return_value = 1
    qr.is_visible.return_value = True
    qr.screenshot.return_value = b"test QR"
    monkeypatch.setattr(login, "_login_pages", {})
    monkeypatch.setattr(login, "goto", AsyncMock())
    monkeypatch.setattr(login, "bring_page_to_front", AsyncMock())
    new_page = AsyncMock(return_value=scan_page)
    monkeypatch.setattr(login.BROWSER, "new_page", new_page)
    monkeypatch.setattr(login, "_detect_login", AsyncMock(side_effect=[
        {"logged_in": False},
        {"logged_in": False},
        {"logged_in": True, "nickname": "测试账号"},
    ]))

    async def check():
        reply = await login.get_login_qrcode()
        assert isinstance(reply[1], login.Image)
        scan_page.close.assert_not_awaited()
        assert (await login.check_login_status())["login_page_open"] is True
        scan_page.close.assert_not_awaited()
        assert await login.check_login_status() == {
            "surface": "creator", "logged_in": True, "nickname": "测试账号",
        }
        scan_page.close.assert_awaited_once()
        new_page.assert_awaited_once()
        assert login._login_pages == {}

    asyncio.run(check())


def test_new_qr_replaces_the_previous_page(monkeypatch):
    previous = AsyncMock(spec=Page)
    previous.is_closed.return_value = False
    monkeypatch.setattr(login, "_login_pages", {"web": previous})
    open_page = AsyncMock(return_value=["new QR"])
    monkeypatch.setattr(login, "_open_login_page", open_page)

    assert asyncio.run(login.get_login_qrcode("web")) == ["new QR"]
    previous.close.assert_awaited_once()
    open_page.assert_awaited_once_with("web", login.sel.WEB_HOME)
