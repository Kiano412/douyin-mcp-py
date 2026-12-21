import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from douyin_mcp.tools import audio_capture as capture
from douyin_mcp.tools.risk import risk_verification


@pytest.mark.parametrize("url", [
    "https://www.douyin.com.example.org/video/123",
    "https://user@www.douyin.com/video/123",
    "http://www.douyin.com/video/123",
    "https://www.douyin.com:8443/video/123",
    "https://www.douyin.com/note/123",
])
def test_non_video_or_untrusted_urls_are_rejected(url, monkeypatch):
    browser = AsyncMock()
    monkeypatch.setattr(capture.BROWSER, "new_page", browser)
    result = asyncio.run(capture.capture_video_audio(url))
    assert result["error_code"] == "invalid_url"
    browser.assert_not_awaited()


def test_short_link_redirect_cannot_fetch_an_external_host():
    response = Mock(status=302, headers={"location": "https://www.douyin.com.example.org/video/123"})
    response.dispose = AsyncMock()
    fetch = AsyncMock(return_value=response)
    context = Mock(request=Mock(get=fetch))
    with pytest.raises(capture.CaptureError, match="Douyin HTTPS"):
        asyncio.run(capture._resolve_short_link(context, "https://v.douyin.com/abc"))
    fetch.assert_awaited_once()
    response.dispose.assert_awaited_once()


def test_end_detection_requires_tail_progress_and_end_or_replay():
    assert capture._at_end({"current": 0.1, "ended": False}, 27.25, 27.4)
    assert capture._at_end({"current": 27.4, "ended": True}, 27.4, 27.4)
    assert not capture._at_end({"current": 0.1, "ended": True}, 12, 27.4)
    assert not capture._at_end({"current": 27.25, "ended": False}, 27.25, 27.4)


def test_silent_or_incomplete_capture_preserves_previous_audio(tmp_path, monkeypatch):
    monkeypatch.setattr(capture.CONFIG, "media_dir", tmp_path / "media")
    capture.CONFIG.audio_dir.mkdir()
    existing = capture.CONFIG.audio_dir / "123.webm"
    existing.write_bytes(b"previous capture")
    decode = AsyncMock(side_effect=[(27.4, False), (5.0, True), (27.6, True)])
    monkeypatch.setattr(capture, "_decoded_audio", decode)

    assert asyncio.run(capture._save_checked("123", b"silent", 27.4, "ffmpeg")) == (None, 27.4)
    with pytest.raises(capture.CaptureError, match="length"):
        asyncio.run(capture._save_checked("123", b"partial", 27.4, "ffmpeg"))
    assert existing.read_bytes() == b"previous capture"
    assert list(capture.CONFIG.audio_dir.iterdir()) == [existing]
    assert asyncio.run(capture._save_checked("123", b"new", 27.4, "ffmpeg")) == (existing, 27.6)
    assert existing.read_bytes() == b"new"


def test_verification_returns_structured_risk_without_saving(monkeypatch):
    monkeypatch.setattr(capture.CONFIG, "headless", False)
    monkeypatch.setattr(capture.CONFIG, "audio_capture", True)
    monkeypatch.setattr(capture.shutil, "which", lambda *args, **kwargs: "ffmpeg")
    risk = risk_verification("本人验证")
    monkeypatch.setattr(capture, "_record_checked", AsyncMock(side_effect=capture.CaptureError(
        "verification_required", "本人验证", risk,
    )))
    save = AsyncMock()
    monkeypatch.setattr(capture, "_save_checked", save)
    result = asyncio.run(capture.capture_video_audio("https://www.douyin.com/video/123"))
    assert result["error_code"] == "verification_required" and result["risk"] == risk
    assert result["status"] == "verification_required"
    assert result["work_id"] == "123" and result["audio_path"] is None
    save.assert_not_awaited()


def test_verification_releases_recording_and_leaves_manual_tab_open(tmp_path, monkeypatch):
    async def check():
        page = Mock()
        page.is_closed.return_value = False
        page.close = AsyncMock()
        page.screenshot = AsyncMock()
        monkeypatch.setattr(capture.CONFIG, "screenshot_dir", tmp_path)
        monkeypatch.setattr(capture.BROWSER, "new_page", AsyncMock(return_value=page))
        foreground = AsyncMock()
        monkeypatch.setattr(capture, "bring_page_to_front", foreground)
        started = asyncio.Event()
        released = asyncio.Event()

        async def record(*args):
            try:
                started.set()
                await asyncio.Future()
            finally:
                await asyncio.sleep(0)
                released.set()

        async def guard(_page):
            await started.wait()
            return capture.CaptureError("verification_required", "本人验证", risk_verification("本人验证"))

        monkeypatch.setattr(capture, "_record", record)
        monkeypatch.setattr(capture, "_watch_risk", guard)
        with pytest.raises(capture.CaptureError) as stop:
            await capture._record_checked("https://www.douyin.com/video/123", "123")
        assert released.is_set() and stop.value.browser_open
        page.close.assert_not_awaited()
        page.screenshot.assert_awaited_once()
        foreground.assert_awaited_once()

    asyncio.run(check())


def test_decode_timeout_removes_temporary_audio_without_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(capture.CONFIG, "media_dir", tmp_path / "media")
    monkeypatch.setattr(capture.CONFIG, "headless", False)
    monkeypatch.setattr(capture.CONFIG, "audio_capture", True)
    monkeypatch.setattr(capture.shutil, "which", lambda *args, **kwargs: "ffmpeg")
    record = AsyncMock(return_value=(b"pending", 27.4))
    decode = AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(capture, "_record_checked", record)
    monkeypatch.setattr(capture, "_decoded_audio", decode)

    result = asyncio.run(capture.capture_video_audio("https://www.douyin.com/video/123"))

    assert result["error_code"] == "capture_timeout" and result["audio_path"] is None
    assert not list(capture.CONFIG.audio_dir.iterdir())
    record.assert_awaited_once()
    decode.assert_awaited_once()
