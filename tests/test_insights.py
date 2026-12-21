import asyncio

import pytest

from douyin_mcp.tools import insights


class Response:
    ok = True

    def __init__(self, path, payload, site="creator.douyin.com"):
        self.url = f"https://{site}{path}?ignored=query"
        self.payload = payload

    async def json(self):
        return self.payload


def panel(*cards, tables=(), messages=()):
    return {"cards": cards, "tables": tables, "messages": messages}


def test_platform_counters_distinguish_zero_missing_and_rounded_display():
    result = insights._PageData("123").section("overview", panel(
        ("播放量", "1.2 万"), ("点赞量", "0"), ("评论量", "—"), ("完播率", "0.00 %"),
    ))
    assert result["metrics"]["play_count"] == {"value": None, "unit": "万", "display": "1.2万"}
    assert result["metrics"]["like_count"]["value"] == 0
    assert result["metrics"]["completion_rate"] == {"value": 0.0, "unit": "%", "display": "0.00%"}
    assert result["metrics"]["comment_count"] is None
    assert "comment_count" in result["missing_fields"]
    assert "play_count" not in result["missing_fields"]


def test_traffic_reads_source_table_and_reports_retention_threshold():
    data = insights._PageData("123")
    data.payloads[insights.RETENTION] = {"analysis_trend": {"current_item": []}}
    result = data.section("traffic", panel(
        ("平均播放时长", "2 秒"), ("2s跳出率", "60.00 %"),
        tables=[[["抖音 App", "来源占比", "对比7日"], ["个人主页", "100%", "+46%"]]],
        messages=["播放量 超过200后，展示数据"],
    ))
    assert result["metrics"]["average_watch_time"]["value"] == 2
    assert result["sources"][0]["source"] == "个人主页"
    assert result["sources"][0]["comparison_7d"]["value"] == 46
    assert result["retention"] == {
        "status": "no_data", "data": None, "platform_message": "播放量 超过200后，展示数据",
    }


def test_only_creator_responses_and_matching_owner_are_accepted():
    async def run():
        data = insights._PageData("123")
        await data.receive(Response(insights.ACCOUNT, {"uid": "456"}, site="www.douyin.com"))
        assert not data.account_uid
        await data.receive(Response(insights.ACCOUNT + "/", {"uid": "456", "status_code": 0}))
        await data.receive(Response(insights.WORK_SEARCH, {"aweme_list": [
            {"aweme_id": "999", "author": {"uid": "456"}},
            {"aweme_id": "123", "author": {"uid": "789"}},
        ]}))
        assert not insights._same_owner(data.work, data.account_uid)
        await data.receive(Response(insights.WORK_SEARCH, {"aweme_list": [
            {"aweme_id": "123", "author": {"uid": "456"}},
        ]}))
        assert insights._same_owner(data.work, data.account_uid)
        await data.receive(Response(insights.AUDIENCE, {"status_code": 1, "gender": ["bad"]}))
        assert insights.AUDIENCE not in data.payloads

    asyncio.run(run())


def test_audience_returns_aggregate_counts_without_person_ids():
    data = insights._PageData("123")
    data.payloads[insights.AUDIENCE] = {
        "age": {"ratio_list": [{"label": "25-34", "user_count": 0, "userId": "456"}]},
        "gender": {"ratio_list": []},
    }
    result = data.section("audience", panel(messages=["粉丝量未达到1000，暂无热词分析"]))
    assert result["distributions"]["data"]["age"]["ratio_list"] == [{"label": "25-34", "user_count": 0}]
    assert result["status"] == "ok"
    assert result["interests"]["status"] == "no_data"


def test_comment_count_and_one_loaded_batch_are_reported_separately():
    data = insights._PageData("123")
    data.work = {"statistics": {"comment_count": 15}}
    result = data.section("comments", panel(messages=["暂无更多评论"]))
    assert result["status"] == "unavailable"
    assert result["reported_comment_count"] == 15
    data.payloads[insights.COMMENTS_PREFIX + "info"] = {"comments": [{
        "cid": "19", "text": "有用", "digg_count": 0, "user": {"nickname": "示例用户", "sec_uid": "hidden"},
    }]}
    result = data.section("comments", panel(messages=["暂无更多评论"]))
    assert result["status"] == "ok"
    assert result["count"] == 1 and result["reported_comment_count"] == 15
    assert result["comments"][0]["author"] == "示例用户"
    assert "hidden" not in str(result)


def test_traffic_waits_for_secondary_data_after_metric_cards_render():
    class Tab:
        async def is_visible(self):
            return True

        async def get_attribute(self, _):
            return "true"

    class Page:
        frames = ()
        url = "https://creator.douyin.com/creator-micro/work-management/work-detail/123"

        def __init__(self, data):
            self.reads = 0
            self.data = data

        def get_by_role(self, role, *, name, exact):
            assert role == "tab" and name == "流量分析" and exact
            return Tab()

        async def evaluate(self, _):
            self.reads += 1
            if self.reads == 1:
                return panel(("平均播放时长", "2 秒"))
            self.data.payloads.update({
                insights.PLAY_SOURCES: {"play_source": [{"key": "homepage", "value": 1}]},
                insights.SEARCH_TERMS: {"show_from": []},
                insights.RETENTION: {"analysis_trend": {"current_item": []}},
            })
            return panel(
                ("平均播放时长", "2 秒"),
                tables=[[["抖音 App", "来源占比", "对比7日"], ["个人主页", "100%", "0%"]]],
                messages=["播放量超过200后，展示数据"],
            )

    data = insights._PageData("123")
    page = Page(data)
    result = asyncio.run(insights._read_section(page, data, "traffic"))
    assert page.reads == 2
    assert result["sources"][0]["source"] == "个人主页"
    assert result["retention"]["status"] == "no_data"


def test_verification_stops_before_opening_another_section(monkeypatch):
    async def verification(_):
        raise insights._Blocked("verification_required", "请完成安全验证")

    class Page:
        def get_by_role(self, role, *, name, exact):
            return object()

        async def evaluate(self, _):
            raise AssertionError("must stop before reading any panel")

    monkeypatch.setattr(insights, "_check_page", verification)
    with pytest.raises(insights._Blocked, match="请完成安全验证"):
        asyncio.run(insights._read_section(Page(), insights._PageData("123"), "comments"))


def test_verification_keeps_browser_for_manual_handoff(monkeypatch, tmp_path):
    closed = []
    focused = []

    class Page:
        def on(self, event, handler):
            assert event == "response"

        def remove_listener(self, event, handler):
            assert event == "response"

        def get_by_role(self, *args, **kwargs):
            return object()

        async def goto(self, *args, **kwargs):
            return None

        async def screenshot(self, *, path, timeout):
            assert str(tmp_path) in path

        def is_closed(self):
            return bool(closed)

        async def close(self):
            closed.append(True)

    page = Page()

    async def new_page():
        return page

    async def browser_action(method, *args, **kwargs):
        return await method(*args, **kwargs)

    async def blocked(_):
        raise insights._Blocked("verification_required", "请完成安全验证")

    async def bring_to_front(target, _reason):
        focused.append(target)

    monkeypatch.setattr(insights.BROWSER, "new_page", new_page)
    monkeypatch.setattr(insights, "browser_action", browser_action)
    monkeypatch.setattr(insights, "_check_page", blocked)
    monkeypatch.setattr(insights, "bring_page_to_front", bring_to_front)
    monkeypatch.setattr(insights.CONFIG, "screenshot_dir", tmp_path)
    result = asyncio.run(insights.get_own_work_insights("123"))
    assert result["status"] == "verification_required"
    assert result["browser_open"] and not page.is_closed()
    assert focused == [page]


def test_invalid_work_id_fails_before_opening_browser(monkeypatch):
    async def should_not_open():
        raise AssertionError("invalid work IDs should never start browser navigation")

    monkeypatch.setattr(insights.BROWSER, "new_page", should_not_open)
    assert asyncio.run(insights.get_own_work_insights("../456"))["status"] == "invalid_work_id"
