import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from douyin_mcp.safety import SafetyError
from douyin_mcp.tools import transcript


def test_favorites_preserve_ids_even_when_official_details_are_missing(monkeypatch):
    data = {
        "ItemIds": [100, 200, 100],
        "Items": [{"ItemInfo": {
            "BaseInfo": {"Id": 200, "Desc": "样例"},
            "StatisticsInfo": {"DiggCountI64": 0, "CommentCountI64": 2},
        }}],
    }
    monkeypatch.setattr(transcript, "_run_cli", lambda args: {"ok": True, "data": {"data": data}})
    result = asyncio.run(transcript.collect_favorites(limit=5))
    first, second = result["videos"]
    assert [first["video_id"], second["video_id"]] == ["100", "200"]
    assert first["missing_fields"] == ["desc", "like_count", "comment_count", "collect_count", "share_count"]
    assert first["desc"] is None
    assert second["like_count"] == 0
    assert second["missing_fields"] == ["collect_count", "share_count"]


def test_extract_reads_nested_cli_transcript(tmp_path, monkeypatch):
    monkeypatch.setattr(transcript.CONFIG, "media_dir", tmp_path / "media")
    monkeypatch.setattr(transcript, "_run_cli", lambda args: {
        "ok": True, "data": {"data": {"high_quality_text": "番茄炖牛肉"}},
    })
    result = asyncio.run(transcript.extract_transcript("123"))
    assert result["ok"] and result["text"] == "番茄炖牛肉"
    assert Path(result["path"]).read_text(encoding="utf-8").endswith("番茄炖牛肉\n")


def test_unavailable_video_is_distinct_from_empty_transcript(monkeypatch):
    monkeypatch.setattr(transcript, "_run_cli", lambda args: {
        "ok": False, "data": {"data": {"err_msg": "item_id not available"}}, "log_id": "receipt",
    })
    result = asyncio.run(transcript.extract_transcript("123"))
    assert not result["ok"] and result["status"] == "unavailable"
    assert result["error"] == "item_id not available"
    assert result["log_id"] == "receipt"


def test_transcribe_accepts_capture_path_without_widening_media_access(tmp_path, monkeypatch):
    media = tmp_path / "data" / "media"
    audio = media.parent / "audio" / "123.webm"
    audio.parent.mkdir(parents=True)
    audio.touch()
    outsider = tmp_path / "123.webm"
    outsider.touch()
    monkeypatch.setattr(transcript.CONFIG, "media_dir", media)
    monkeypatch.setattr(transcript.importlib.util, "find_spec", lambda name: True)
    worker = AsyncMock(return_value=Mock(returncode=0, communicate=AsyncMock(
        return_value=('{"segments":[{"start":4,"text":"說話太慢，觀眾抓不住重點。"}]}'.encode("utf-8"), b""),
    )))
    monkeypatch.setattr(transcript.asyncio, "create_subprocess_exec", worker)

    result = asyncio.run(transcript.transcribe_media(str(audio)))
    assert result["text"] == "[00:04] 说话太慢，观众抓不住重点。"
    assert result["language"] == "zh-Hans"
    assert result["work_id"] == "123"
    assert result["video_url"] == "https://www.douyin.com/video/123"
    assert Path(result["path"]).name == "123.md"
    saved = Path(result["path"]).read_text(encoding="utf-8")
    assert result["text"] in saved
    assert f"video_url: {result['video_url']}" in saved
    with pytest.raises(SafetyError):
        asyncio.run(transcript.transcribe_media(str(outsider)))
    worker.assert_awaited_once()
