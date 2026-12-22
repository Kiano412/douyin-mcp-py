import asyncio
import json
import logging
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

from douyin_mcp import operation_log
from douyin_mcp.config import parse_confirm_mode
from douyin_mcp.safety import ConfirmStore
from douyin_mcp.server import build_instructions
from douyin_mcp.tools import replies
from douyin_mcp.tools.risk import PlatformStop, risk_verification


def test_confirmation_mode_and_instruction_text(caplog):
    with caplog.at_level(logging.WARNING):
        assert parse_confirm_mode(None) == "manual"
        assert parse_confirm_mode("unknown") == "manual"
        assert parse_confirm_mode("manual") == "manual"
        assert parse_confirm_mode("auto") == "auto"
    assert ["unset" in line for line in caplog.messages] == [True, False]
    assert "invalid" in caplog.messages[1]

    manual = build_instructions("manual")
    auto = build_instructions("auto")
    assert "Wait for explicit confirmation" in manual
    assert "do not call the confirm tool" in manual
    assert "without waiting for manual approval" in auto
    for instructions in (manual, auto):
        assert "stop the current operation immediately" in instructions
        assert "neither stores nor reads persona files" in instructions
        assert "Scheduling recurring tasks is the Agent's responsibility" in instructions


def test_operation_log_appends_mode_result_and_risk(tmp_path, monkeypatch):
    @operation_log.audit_write("reply_comment")
    async def performed():
        operation_log.describe_operation(summary="测试回复\n第二行", target_id="456", work_id="123")
        return {"ok": False, "status": "verification_required", "risk": risk_verification("请完成验证")}

    for mode in ("manual", "auto"):
        monkeypatch.setattr(operation_log, "CONFIG", replace(operation_log.CONFIG, confirm_mode=mode))
        assert asyncio.run(performed())["ok"] is False

    path = tmp_path / "operation-log.jsonl"
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [record["mode"] for record in records] == ["manual", "auto"]
    assert records[1]["operation"] == "reply_comment"
    assert records[1]["summary"] == "测试回复 第二行"
    assert records[1]["target_id"] == "456" and records[1]["work_id"] == "123"
    assert records[1]["result"] == {"ok": False, "status": "verification_required"}
    assert records[1]["risk"]["risk_code"] == "verification_required"
    assert all(record["timestamp"] and "confirm_token" not in record for record in records)


def test_prepare_requires_nonempty_text_verified_ownership_and_existing_comment(monkeypatch):
    @asynccontextmanager
    async def missing(work_id, comment_id):
        raise replies.ReplyError("comment_not_found", "missing comment")
        yield

    store = ConfirmStore()
    monkeypatch.setattr(replies, "CONFIRM_STORE", store)
    monkeypatch.setattr(replies, "_open_comment", missing)
    assert asyncio.run(replies.prepare_reply_comment("abc", "456", "谢谢"))["status"] == "invalid_id"
    assert asyncio.run(replies.prepare_reply_comment("123", "456", "  "))["status"] == "empty_reply"
    assert asyncio.run(replies.prepare_reply_comment("123", "456", "谢谢"))["status"] == "comment_not_found"
    assert store.pending_count() == 0

    @asynccontextmanager
    async def foreign(work_id, comment_id):
        raise replies.ReplyError("not_owned", "foreign work")
        yield

    monkeypatch.setattr(replies, "_open_comment", foreign)
    assert asyncio.run(replies.prepare_reply_comment("123", "456", "谢谢"))["status"] == "not_owned"
    assert store.pending_count() == 0


def test_confirm_uses_prepared_payload_then_verifies_and_consumes_token(monkeypatch):
    owner, work_id, comment_id = "789", "123", "456"
    opened = []
    row, page = object(), object()
    readback = SimpleNamespace(matching_reply_id=lambda *_: None)
    visible = SimpleNamespace(count=AsyncMock(return_value=0))
    comment = {"author": "评论者", "text": "原评论"}
    prepared_reply = "谢谢留言。"

    @asynccontextmanager
    async def target(work, comment_id, expected_owner=None):
        opened.append((work, comment_id, expected_owner))
        yield page, owner, comment, readback

    async def wait_for(_page, condition, timeout):
        return await condition()

    sender = AsyncMock()
    verifier = AsyncMock(return_value=(True, "101"))
    monkeypatch.setattr(replies, "CONFIRM_STORE", ConfirmStore())
    monkeypatch.setattr(replies, "_open_comment", target)
    monkeypatch.setattr(replies, "_find_row", AsyncMock(return_value=row))
    monkeypatch.setattr(replies, "_wait_for", wait_for)
    monkeypatch.setattr(replies, "_visible_reply", lambda *_: visible)
    monkeypatch.setattr(replies, "_send_reply", sender)
    monkeypatch.setattr(replies, "_verify_reply", verifier)

    async def run():
        prepare = await replies.prepare_reply_comment(work_id, comment_id, " " + prepared_reply + " ")
        assert prepare["expires_in_seconds"] == 600
        assert prepare["preview"]["reply_text"] == prepared_reply
        assert "owner" not in prepare["preview"]
        assert not sender.called
        result = await replies.confirm_reply_comment(prepare["confirm_token"])
        assert result["success"] and result["reply_id"] == "101"
        assert result["readback"] == "comment_thread"
        assert (await replies.confirm_reply_comment(prepare["confirm_token"]))["status"] == "invalid_token"

    asyncio.run(run())
    assert opened == [(work_id, comment_id, None), (work_id, comment_id, owner)]
    sender.assert_awaited_once_with(page, row, "评论者", prepared_reply)
    verifier.assert_awaited_once_with(page, row, readback, prepared_reply, owner)


def test_confirm_stops_on_verification_before_sending(monkeypatch):
    @asynccontextmanager
    async def verification(*_):
        failure = PlatformStop(risk_verification("请完成验证"))
        failure.browser_open = True
        raise failure
        yield

    store = ConfirmStore()
    token = store.prepare("reply_comment", {"work_id": "123", "comment_id": "456", "owner": "789", "reply_text": "谢谢"})
    sender = AsyncMock()
    monkeypatch.setattr(replies, "CONFIRM_STORE", store)
    monkeypatch.setattr(replies, "_open_comment", verification)
    monkeypatch.setattr(replies, "_send_reply", sender)
    result = asyncio.run(replies.confirm_reply_comment(token))
    assert result["status"] == "verification_required"
    assert result["risk"]["operation_blocked"] and result["browser_open"]
    sender.assert_not_called()


def test_creator_reply_list_matches_parent_and_own_reply_id():
    responses = replies.CommentResponses("123", "456")
    response = SimpleNamespace(
        url=f"https://creator.douyin.com{replies.REPLY_LIST}/",
        request=SimpleNamespace(method="GET"),
        ok=True,
        json=AsyncMock(return_value={"status_code": 0, "comments": [
            {"cid": "111", "aweme_id": "123", "reply_id": "999", "text": "谢谢", "user": {"uid": "789"}},
            {"cid": "112", "aweme_id": "999", "reply_id": "456", "text": "谢谢", "user": {"uid": "789"}},
            {"cid": "113", "aweme_id": "123", "reply_id": "456", "text": "谢谢", "user": {"uid": "555"}},
            {"cid": "114", "aweme_id": "123", "reply_id": "456", "text": "谢谢", "user": {"uid": "789"}},
        ]}),
    )
    asyncio.run(responses.receive(response))
    assert responses.matching_reply_id("谢谢", "789") == "114"
