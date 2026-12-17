import asyncio
from datetime import datetime, timedelta

import pytest

from douyin_mcp.config import CONFIG
from douyin_mcp.safety import CONFIRM_STORE, SafetyError
from douyin_mcp.tools.publish import prepare_publish_image_text, prepare_publish_video
from douyin_mcp.tools.publish_settings import BEIJING_TZ, PUBLISH_TIME_FORMAT


@pytest.mark.parametrize("prepare, filename, media", [
    (prepare_publish_image_text, "test.png", ["test.png"]),
    (prepare_publish_video, "test.mp4", "test.mp4"),
])
def test_publish_settings_are_bound_to_the_confirmation(tmp_path, monkeypatch, prepare, filename, media):
    monkeypatch.setattr(CONFIG, "media_dir", tmp_path)
    (tmp_path / filename).touch()
    publish_at = (datetime.now(BEIJING_TZ) + timedelta(days=1)).strftime(PUBLISH_TIME_FORMAT)
    preview = asyncio.run(prepare("标题", media, visibility="friends", allow_download=False, publish_at=publish_at))
    kind = "image_text" if isinstance(media, list) else "video"
    confirmed = CONFIRM_STORE.consume(preview["confirm_token"], kind)
    assert confirmed["visibility"] == "friends"
    assert confirmed["allow_download"] is False
    assert confirmed["publish_at"] == publish_at


@pytest.mark.parametrize("publish_at", ["2026-12-17T15:20", "2026-02-30 15:20", "2000-01-01 15:20"])
def test_invalid_schedule_is_rejected_before_preparing_media(publish_at):
    with pytest.raises(SafetyError, match="publish_at"):
        asyncio.run(prepare_publish_image_text("标题", ["unused.png"], publish_at=publish_at))
