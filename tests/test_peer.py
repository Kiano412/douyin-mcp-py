import asyncio
import json
from unittest.mock import AsyncMock, Mock

from douyin_mcp.tools import peer


def test_analyze_peer_data_reads_saved_works(tmp_path, monkeypatch):
    monkeypatch.setattr(peer.CONFIG, "media_dir", tmp_path / "media")
    work_dir = tmp_path / "peer"
    work_dir.mkdir()
    works = [
        {"title": "#装修 A", "like_count": 10},
        {"title": "#装修 B", "like_count": 30},
        {"title": "#日常 C", "like_count": 20},
    ]
    (work_dir / "peer-data.json").write_text(json.dumps({"works": works}), encoding="utf-8")

    result = peer.analyze_peer_data(top_n=1)

    assert result["ok"] is True
    assert result["count"] == 3
    assert result["median_like"] == 20
    assert result["top_hashtags"][0] == ("装修", 2)
    assert result["top_works"] == [works[1]]


def test_analyze_peer_data_without_a_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(peer.CONFIG, "media_dir", tmp_path / "media")
    assert peer.analyze_peer_data() == {
        "ok": False,
        "error": "no peer data yet; run collect_peer_data first",
    }


def test_collect_reports_graphical_verification_before_scrolling_or_saving(tmp_path, monkeypatch):
    monkeypatch.setattr(peer.CONFIG, "media_dir", tmp_path / "media")
    monkeypatch.setattr(peer.CONFIG, "screenshot_dir", tmp_path / "screenshots")
    prompt = Mock()
    prompt.count = AsyncMock(return_value=1)
    prompt.first.inner_text = AsyncMock(return_value="点击两个形状相同的物体")
    frame = Mock()
    frame.get_by_text.return_value.and_.return_value = prompt
    page = Mock(frames=[frame])
    page.is_closed.return_value = False
    page.close = AsyncMock()
    page.screenshot = AsyncMock()
    monkeypatch.setattr(peer.BROWSER, "new_page", AsyncMock(return_value=page))
    monkeypatch.setattr(peer, "goto", AsyncMock())
    scroll = AsyncMock()
    monkeypatch.setattr(peer, "human_scroll", scroll)

    result = asyncio.run(peer.collect_peer_data("OPC"))

    assert result["risk"]["risk_code"] == "verification_required"
    assert result["persisted"] is False
    assert not (tmp_path / "peer").exists()
    scroll.assert_not_awaited()
    page.screenshot.assert_awaited_once()


def test_parse_peer_item_uses_structured_hashtags_when_available():
    work = peer.parse_peer_item({
        "aweme_id": "123",
        "desc": "标题 #旧话题",
        "author": {"nickname": "作者"},
        "statistics": {"digg_count": 0},
        "text_extra": [
            {"type": 1, "hashtag_name": "OPC"},
            {"type": 1, "hashtag_name": "OPC"},
            {"type": 0, "hashtag_name": "作者"},
        ],
    })

    assert work["hashtags"] == ["OPC"]
    assert work["like_count"] == 0


def test_keyword_video_candidates_exclude_photos_and_rank_across_search_pages(monkeypatch):
    page = Mock(frames=[])
    page.is_closed.return_value = False
    page.close = AsyncMock()
    page.wait_for_timeout = AsyncMock()
    monkeypatch.setattr(peer.BROWSER, "new_page", AsyncMock(return_value=page))

    def item(work_id, likes, **fields):
        return {"aweme_id": work_id, "desc": "opc 视频", "statistics": {"digg_count": likes},
                "video": {"duration": 23000}, **fields}

    async def emit(items):
        on_response = page.on.call_args.args[1]
        await on_response(Mock(url="https://www.douyin.com/aweme/v1/web/search/item/",
                               headers={"content-type": "application/json"},
                               json=AsyncMock(return_value=items)))

    async def enter(*args):
        await emit([item("1", 100), item("2", 8000, aweme_type=68, images=[{}])])

    async def scroll(*args):
        await emit([item("3", 250), item("4", None)])

    monkeypatch.setattr(peer, "goto", enter)
    monkeypatch.setattr(peer, "human_scroll", scroll)

    result = asyncio.run(peer.collect_peer_data("OPC", limit=2, sort_by="likes", video_only=True, persist=False))

    assert [work["video_id"] for work in result["works"]] == ["3", "1"]
    assert result["candidates_scanned"] == 3
    assert result["works"][0]["video_url"] == "https://www.douyin.com/video/3"
    assert result["works"][0]["duration_seconds"] == 23
    assert result["persisted"] is False


def test_peer_search_persists_by_id_without_mixing_in_other_page_responses(tmp_path, monkeypatch):
    monkeypatch.setattr(peer.CONFIG, "media_dir", tmp_path / "media")
    store = peer._peer_dir() / "peer-data.json"
    store.write_text(json.dumps({"works": [
        {"video_id": "10", "title": "old"}, {"video_id": "20", "title": "saved"},
    ]}), encoding="utf-8")
    page = Mock(frames=[])
    page.is_closed.return_value = False
    page.close = AsyncMock()
    page.wait_for_timeout = AsyncMock()
    monkeypatch.setattr(peer.BROWSER, "new_page", AsyncMock(return_value=page))

    async def goto_with_responses(*args):
        on_response = page.on.call_args.args[1]
        new = {"aweme_id": "10", "desc": "OPC 工作", "statistics": {"digg_count": 50}}
        for path, items in [
            ("/aweme/v1/web/aweme/favorite/", [{**new, "aweme_id": "99"}]),
            ("/aweme/v1/web/search/item/", [new, new]),
        ]:
            await on_response(Mock(url=f"https://www.douyin.com{path}",
                                   headers={"content-type": "application/json"},
                                   json=AsyncMock(return_value=items)))

    monkeypatch.setattr(peer, "goto", goto_with_responses)
    monkeypatch.setattr(peer, "human_scroll", AsyncMock())

    result = asyncio.run(peer.collect_peer_data("OPC", limit=1, persist=True))
    stored = json.loads(store.read_text(encoding="utf-8"))["works"]

    assert result["collected"] == 1 and result["total_stored"] == 2
    assert {(work["video_id"], work["title"]) for work in stored} == {("10", "OPC 工作"), ("20", "saved")}


def test_analysis_even_sample_medians_and_normalized_topics(tmp_path, monkeypatch):
    monkeypatch.setattr(peer.CONFIG, "media_dir", tmp_path / "media")
    store = peer._peer_dir() / "peer-data.json"
    store.write_text(json.dumps({"works": [
        {"title": "旧记录 #OPC #OPC", "like_count": 10, "comment_count": 0},
        {"title": "带结构化话题", "hashtags": ["opc"], "like_count": 13, "comment_count": 1},
    ]}), encoding="utf-8")

    result = peer.analyze_peer_data(top_n=1)

    assert result["median_like"] == 11.5
    assert result["median_comment"] == 0.5
    assert result["top_hashtags"] == [("OPC", 2)]
    assert result["top_works"][0]["like_count"] == 13
