import json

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
