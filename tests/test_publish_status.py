import asyncio
from unittest.mock import AsyncMock

from douyin_mcp.tools import publish
from douyin_mcp.tools.publish_status import PublishAttempt


def test_verification_keeps_page_and_blocks_second_submission(monkeypatch):
    async def check():
        page = AsyncMock()
        page.is_closed = lambda: False
        attempt = PublishAttempt(page, "Test post", (0, ""), "pending-id")
        read_status = AsyncMock(side_effect=[
            {"ok": False, "status": "verification_required", "publish_id": "pending-id"},
            {"ok": False, "status": "verification_required", "publish_id": "pending-id"},
            {"ok": False, "status": "under_review", "publish_id": "pending-id"},
        ])
        monkeypatch.setattr(PublishAttempt, "status", read_status)
        monkeypatch.setattr(publish.CONFIG, "headless", False)
        monkeypatch.setattr(publish, "_pending_publish", attempt)
        submit = AsyncMock()
        monkeypatch.setattr(publish, "_do_publish", submit)

        result = await publish.check_publish_status("pending-id")
        assert result["status"] == "verification_required" and result["browser_open"]
        blocked = await publish.confirm_publish("different-token")
        assert blocked["status"] == "previous_submission"
        submit.assert_not_called()
        page.close.assert_not_awaited()

        result = await publish.check_publish_status("pending-id")
        assert result["status"] == "under_review"
        page.close.assert_awaited_once()
        assert (await publish.check_publish_status("pending-id"))["status"] == "no_pending_publish"

    asyncio.run(check())


def test_status_by_title_reads_published_work_without_touching_pending(monkeypatch):
    work_status = {"publish_status": "published", "audit_status": "approved", "visibility": "private"}
    read_status = AsyncMock(return_value={"count": 1, "work_status": work_status})
    attempt = object()
    monkeypatch.setattr(publish, "management_status", read_status)
    monkeypatch.setattr(publish, "_pending_publish", attempt)

    result = asyncio.run(publish.check_publish_status(title="午后山湖"))

    assert result["ok"] and result["visibility"] == "private"
    assert result["risk"]["risk_code"] == "none"
    read_status.assert_awaited_once_with("午后山湖", report_risk=True)
    assert publish._pending_publish is attempt
    assert asyncio.run(publish.check_publish_status(title="午后山湖", force_clear=True))["status"] == "invalid_lookup"
    assert publish._pending_publish is attempt


def test_status_by_title_does_not_pick_from_duplicate_matches(monkeypatch):
    monkeypatch.setattr(publish, "management_status", AsyncMock(return_value={"count": 2}))

    result = asyncio.run(publish.check_publish_status(title="午后山湖"))

    assert result["status"] == "ambiguous_title"
    assert result["matches"] == 2
