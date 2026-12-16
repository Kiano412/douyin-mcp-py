import asyncio
import importlib.util
from pathlib import Path


spec = importlib.util.spec_from_file_location(
    "probe_data_api", Path(__file__).resolve().parents[1] / "scripts" / "probe_data_api.py"
)
probe_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe_module)


def test_work_metrics_are_readable_and_missing_is_distinct_from_zero():
    works = probe_module.extract_works({"aweme_list": [{
        "aweme_id": "123", "desc": "测试作品",
        "statistics": {"play_count": 12345, "digg_count": 0, "comment_count": "12"},
    }]})
    text = probe_module.render_works(works, show_titles=True)
    assert "测试作品" in text
    assert "播放 12,345" in text
    assert "点赞 0" in text
    assert "评论 12" in text
    assert "收藏 未获取" in text
    assert "测试作品" not in probe_module.render_works(works, show_titles=False)


def test_metrics_fallback_and_display_precision():
    works = probe_module.extract_works({"items": [{
        "id": "1", "description": "标题",
        "metrics": {"view_count": "1.2万", "like_count": "23", "favorite_count": 3},
    }]})
    assert works[0]["metrics"]["play"] == "1.2万"
    assert works[0]["metrics"]["like"] == "23"
    assert works[0]["metrics"]["collect"] == "3"
    assert probe_module.display_count(True) is None
    assert probe_module.display_count("异常") is None


def test_paginated_responses_collect_and_deduplicate():
    class Request:
        method = "GET"

    class Response:
        request = Request()
        status = 200
        headers = {"content-type": "application/json"}

        def __init__(self, cursor, items):
            self.url = f"https://creator.douyin.com{probe_module.WORK_LIST_PATH}?cursor={cursor}"
            self.items = items

        async def json(self):
            return {"aweme_list": self.items}

    async def run():
        probe = probe_module.Probe()
        await probe.on_response(Response(1, [
            {"aweme_id": "1", "statistics": {"play_count": 10}},
        ]))
        await probe.on_response(Response(2, [
            {"aweme_id": "1", "statistics": {"digg_count": 2}},
            {"aweme_id": "2", "statistics": {"play_count": 20}},
        ]))
        assert len(probe.responses) == 1
        assert len(probe.works) == 2
        assert probe.works[0]["metrics"]["play"] == "10"
        assert probe.works[0]["metrics"]["like"] == "2"
        assert probe.works[1]["metrics"]["play"] == "20"
        assert all("id" not in work for work in probe.works)

    asyncio.run(run())


def test_analysis_uses_only_known_exact_counts():
    works = [
        {"title": "第一条", "metrics": {
            "play": "1,000", "like": "50", "comment": "2", "collect": "3", "share": "5",
        }},
        {"title": "第二条", "metrics": {
            "play": "1.2万", "like": "0", "comment": None, "collect": None, "share": None,
        }},
    ]
    text = probe_module.render_analysis(works, show_titles=True)
    assert "播放合计 1,000" in text
    assert "精确数据 1/2 条" in text
    assert "点赞合计 50" in text
    assert "互动率最高 作品 1，6.00%" in text
    assert "第一条" in text
    assert "第一条" not in probe_module.render_analysis(works, show_titles=False)
    assert "暂无作品数据" in probe_module.render_analysis([], show_titles=False)


def test_finish_reports_status_and_writes_readable_files(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(probe_module, "__file__", str(tmp_path / "scripts" / "probe_data_api.py"))
    probe = probe_module.Probe()
    probe.collect_works({"aweme_list": [{
        "aweme_id": "private-id", "desc": "私密标题",
        "statistics": {"play_count": 100, "digg_count": 5},
    }]})
    assert asyncio.run(probe_module.finish({"pages": {}, "responses": []}, probe)) == 0
    output = capsys.readouterr().out
    assert "私密标题" in output and "播放合计 100" in output
    folder = tmp_path / "data" / "probe"
    texts = "".join(p.read_text(encoding="utf-8") for p in folder.glob("*.txt"))
    assert "播放 100" in texts and "点赞合计 5" in texts
    assert "私密标题" not in texts and "private-id" not in texts
    assert asyncio.run(probe_module.finish(
        {"pages": {"home": {"stopped": True}}, "responses": []}, probe_module.Probe()
    )) == 2
    assert asyncio.run(probe_module.finish(
        {"pages": {}, "responses": []}, probe_module.Probe()
    )) == 1
