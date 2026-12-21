import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from playwright.async_api import Page

from douyin_mcp.tools import comments


def test_photo_post_opens_comment_tab_and_saves_top_level_rows(tmp_path, monkeypatch):
    page = AsyncMock(spec=Page)
    page.is_closed.return_value = False
    tab = MagicMock()
    tab.and_.return_value = tab
    tab.count = AsyncMock(return_value=1)
    page.get_by_text.return_value = tab
    payload = {"has_more": 0, "comments": [{
        "cid": "comment", "text": "美之韵", "digg_count": 0,
        "user": {"nickname": "作者"},
    }]}

    async def click(**kwargs):
        _, on_response = page.on.call_args.args
        await on_response(SimpleNamespace(
            url="https://www.douyin.com/aweme/v1/web/comment/list/",
            headers={"content-type": "application/json"},
            json=AsyncMock(return_value=payload),
        ))

    tab.click = AsyncMock(side_effect=click)
    async def browser_action(action, **kwargs):
        return await action(**kwargs)

    monkeypatch.setattr(comments, "browser_action", browser_action)
    goto = AsyncMock()
    monkeypatch.setattr(comments, "goto", goto)
    monkeypatch.setattr(comments.BROWSER, "new_page", AsyncMock(return_value=page))
    monkeypatch.setattr(comments, "list_works", AsyncMock(return_value={
        "works": [{"work_id": "123", "aweme_type": 2}],
    }))
    scroll = AsyncMock()
    monkeypatch.setattr(comments, "human_scroll", scroll)
    monkeypatch.setattr(comments.CONFIG, "media_dir", tmp_path / "media")

    result = asyncio.run(comments.fetch_own_work_comments("123", limit=20))
    goto.assert_awaited_once_with(page, "https://www.douyin.com/note/123")
    tab.click.assert_awaited_once()
    scroll.assert_not_awaited()
    assert result["scope"] == "top_level" and result["count"] == 1
    assert result["comments"][0]["author"] == "作者"
    assert result["comments"][0]["text"] == "美之韵"
    assert result["comments"][0]["like_count"] == 0
    assert json.loads((tmp_path / "comments/123.json").read_text(encoding="utf-8"))["comments"] == result["comments"]
