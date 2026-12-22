"""Prepare and verify one reply in the Creator Center's own-work comments."""
from __future__ import annotations

import asyncio
import re
import time
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from playwright.async_api import Error, Page, Response

from ..browser import BROWSER, bring_page_to_front, browser_action
from ..config import CONFIG
from ..operation_log import audit_write, describe_operation
from ..safety import CONFIRM_STORE, OPERATION_LOCK, SafetyError
from ..selectors import CREATOR_WORK_DETAIL
from .comments import parse_comment
from .human import human_click, human_type
from .insights import CREATOR_COMMENT_LIST, TABS, _PageData, _same_owner
from .risk import PlatformStop, risk_from_message, risk_none, risk_unknown, stop_on_platform_risk

ID = re.compile(r"[0-9]{1,22}")
KIND = "reply_comment"
COMMENT_ROWS = '[class*="comment-item-"]:visible'
COMMENT_MAIN = ':scope > [class*="comment-main-"]'
COMMENT_API = "/web/api/third_party/aweme/api/comment/"
REPLY_LIST = COMMENT_API + "read/aweme/v1/web/comment/list/reply"


class ReplyError(Exception):
    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status


class CommentResponses:
    def __init__(self, work_id: str, comment_id: str):
        self.work_id = work_id
        self.comment_id = comment_id
        self.items: dict[str, dict] = {}
        self.replies: list[dict] = []
        self.has_more: bool | None = None
        self.writes: list[dict] = []

    async def receive(self, response: Response) -> None:
        url = urlsplit(response.url)
        if url.scheme != "https" or url.netloc != "creator.douyin.com":
            return
        path = url.path.rstrip("/")
        is_list = path == CREATOR_COMMENT_LIST
        is_write = response.request.method == "POST" and (
            path.startswith(COMMENT_API + "write/") or
            path.startswith("/aweme/v1/creator/comment/") and any(
                key in path for key in ("/publish", "/reply", "/create")
            )
        )
        if not (is_list or is_write or path == REPLY_LIST):
            return
        try:
            payload = await response.json()
        except (Error, ValueError):
            return
        if not isinstance(payload, dict):
            return
        if is_write:
            self.writes.append(payload)
        elif response.ok and payload.get("status_code") == 0:
            entries = [item for item in payload.get("comments") or () if isinstance(item, dict)]
            if is_list:
                self.has_more = bool(payload["has_more"]) if "has_more" in payload else None
                for item in entries:
                    if str(item.get("aweme_id")) == self.work_id and item.get("cid"):
                        self.items[str(item["cid"])] = item
            else:
                self.replies.extend(
                    item for item in entries if str(item.get("reply_id")) == self.comment_id
                    and (not item.get("aweme_id") or str(item["aweme_id"]) == self.work_id)
                )

    def matching_reply_id(self, text: str, owner_id: str) -> str | None:
        parent = self.items.get(self.comment_id, {})
        children = [*(parent.get("reply_comment") or ()), *self.replies]
        for response in self.writes:
            if response.get("status_code") == 0:
                payload = response.get("data") or response
                if isinstance(payload, dict):
                    children.append(payload.get("comment"))
        for child in children:
            if not isinstance(child, dict) or (child.get("text") or "").strip() != text:
                continue
            author = child.get("user") or {}
            if author.get("uid") and str(author["uid"]) != owner_id:
                continue
            if child.get("reply_id") and str(child["reply_id"]) != self.comment_id:
                continue
            value = str(child.get("cid") or child.get("comment_id") or "")
            if ID.fullmatch(value):
                return value
        return None


async def _wait_for(page: Page, condition, seconds: float):
    end = time.monotonic() + seconds
    while True:
        await stop_on_platform_risk(page)
        if value := await condition():
            return value
        if time.monotonic() >= end:
            return None
        await asyncio.sleep(0.3)


async def _find_row(page: Page, comment: dict):
    text, author = comment["text"], comment["author"]
    if not text or not author:
        raise ReplyError("comment_unavailable", "The target comment is missing its visible author or text.")
    rows = []
    for row in await page.locator(COMMENT_ROWS).all():
        main = row.locator(COMMENT_MAIN)
        if await main.get_by_text(text, exact=True).count() and await main.get_by_text(author, exact=True).count():
            rows.append(row)
    if len(rows) > 1:
        raise ReplyError("ambiguous_comment", "Several visible comments match the target author and text.")
    return rows[0] if rows else None


@asynccontextmanager
async def _open_comment(work_id: str, comment_id: str, expected_owner: str | None = None):
    page = await BROWSER.new_page()
    detail, comments = _PageData(work_id), CommentResponses(work_id, comment_id)
    keep_page = False
    try:
        page.on("response", detail.receive)
        page.on("response", comments.receive)
        await browser_action(page.goto, CREATOR_WORK_DETAIL.format(work_id=work_id),
                             wait_until="domcontentloaded", timeout=20000)
        tab = page.get_by_role("tab", name=TABS["comments"], exact=True)

        async def own_work_ready():
            if re.search(r"/(?:login|passport|sso)(?:[/?#]|$)", page.url):
                raise ReplyError("login_required", "Sign in to the Creator Center before replying.")
            return detail.account_uid and detail.search_loaded

        if not await _wait_for(page, own_work_ready, 12):
            raise ReplyError("login_or_ownership_unconfirmed", "Could not verify the signed-in account and work ownership.")
        if not detail.work or not _same_owner(detail.work, detail.account_uid):
            raise ReplyError("not_owned", "The requested work does not belong to the signed-in account.")
        if expected_owner and detail.account_uid != expected_owner:
            raise ReplyError("account_changed", "The account changed after preparing the reply.")
        if not await _wait_for(page, tab.is_visible, 7):
            raise ReplyError("comment_panel_unavailable", "The Creator Center comment tab was not found.")
        await stop_on_platform_risk(page)
        await tab.scroll_into_view_if_needed(timeout=4000)
        await human_click(page, tab)

        async def comment_loaded():
            return comments.items.get(comment_id) or comments.has_more is False

        for _ in range(8):
            if await _wait_for(page, comment_loaded, 3):
                break
            rows = page.locator(COMMENT_ROWS)
            if comments.has_more and await rows.count():
                await rows.last.scroll_into_view_if_needed(timeout=4000)
                await page.wait_for_timeout(650)
            else:
                break
        raw = comments.items.get(comment_id)
        if raw is None:
            status = "comment_not_found" if comments.has_more is False else "comment_unavailable"
            raise ReplyError(status, "Could not locate that comment on this work.")
        comment = parse_comment(raw)
        yield page, detail.account_uid, comment, comments
    except PlatformStop as exc:
        keep_page = exc.risk["risk_code"] == "verification_required" and not CONFIG.headless and not page.is_closed()
        if not page.is_closed():
            shot = CONFIG.screenshot_dir / f"reply-risk-{time.time_ns()}.png"
            try:
                shot.parent.mkdir(parents=True, exist_ok=True)
                await page.screenshot(path=str(shot), timeout=2500)
            except (Error, OSError):
                pass
            else:
                exc.screenshot = str(shot)
        if keep_page:
            try:
                await bring_page_to_front(page, "manual comment verification")
            except Error:
                pass
        exc.browser_open = keep_page and not page.is_closed()
        raise
    finally:
        if not page.is_closed():
            page.remove_listener("response", detail.receive)
            page.remove_listener("response", comments.receive)
            if not keep_page:
                await page.close()


def _failure(status: str, message: str, *, result: dict | None = None, risk: dict | None = None) -> dict:
    return {**(result or {}), "ok": False, "success": False, "status": status,
            "error": message, "risk": risk or risk_none()}


async def prepare_reply_comment(work_id: str, comment_id: str, reply_text: str) -> dict:
    """Validate an owned-work comment and issue a 10-minute, single-use reply token."""
    if not ID.fullmatch(work_id) or not ID.fullmatch(comment_id):
        return _failure("invalid_id", "work_id and comment_id must be numeric Douyin IDs.")
    text = " ".join(reply_text.strip().splitlines())
    if not text:
        return _failure("empty_reply", "reply_text must not be empty.")
    async with OPERATION_LOCK:
        try:
            async with _open_comment(work_id, comment_id) as (_, owner, comment, _):
                payload = {"work_id": work_id, "comment_id": comment_id, "reply_text": text, "owner": owner}
                token = CONFIRM_STORE.prepare(KIND, payload)
                preview = {key: payload[key] for key in ("work_id", "comment_id", "reply_text")}
                preview["comment"] = {"author": comment["author"], "text": comment["text"]}
                return {"ok": True, "preview": preview, "confirm_token": token,
                        "expires_in_seconds": CONFIRM_STORE.ttl, "risk": risk_none()}
        except PlatformStop as exc:
            return _failure(exc.risk["risk_code"], str(exc), result={
                "browser_open": exc.browser_open, "screenshot": exc.screenshot,
            }, risk=exc.risk)
        except ReplyError as exc:
            return _failure(exc.status, str(exc))
        except Error as exc:
            return _failure("comment_unavailable", type(exc).__name__, risk=risk_unknown())


async def _send_reply(page, row, author: str, text: str) -> None:
    reply = row.locator(COMMENT_MAIN).get_by_role("button", name="回复", exact=True)
    if await reply.count() != 1:
        raise ReplyError("reply_entry_unavailable", "The target comment has no unique Reply button.")
    await reply.scroll_into_view_if_needed(timeout=4000)
    await stop_on_platform_risk(page)
    await human_click(page, reply)
    editor = row.locator('[contenteditable="true"][data-placeholder^="回复"]:visible')
    if not await _wait_for(page, editor.is_visible, 5):
        raise ReplyError("editor_unavailable", "The inline reply editor did not appear.")
    placeholder = (await editor.get_attribute("data-placeholder")) or ""
    if placeholder.strip().rstrip("：:").strip() != f"回复 {author}":
        raise ReplyError("reply_target_changed", "The inline editor shows a different reply recipient.")
    await human_type(editor, text)
    send = editor.locator("xpath=../..").get_by_text("发送", exact=True).and_(page.locator(":visible"))
    if await send.count() != 1:
        raise ReplyError("submit_unavailable", "The inline reply editor has no unique Send button.")
    await send.scroll_into_view_if_needed(timeout=4000)
    await stop_on_platform_risk(page)
    await human_click(page, send)


def _visible_reply(page, row, text: str):
    return row.get_by_text(text, exact=True).and_(page.locator(":visible")).and_(
        page.locator(':not([contenteditable="true"], [contenteditable="true"] *)')
    )


async def _expand_replies(page, row) -> bool:
    expander = row.get_by_text(re.compile(r"^(?:展开|查看)\s*\d+\s*条回复$")).and_(page.locator(":visible"))
    if await expander.count() != 1:
        return False
    await stop_on_platform_risk(page)
    await expander.scroll_into_view_if_needed(timeout=4000)
    await human_click(page, expander)
    return True


async def _verify_reply(page, row, responses: CommentResponses, text: str, owner: str) -> tuple[bool, str | None]:
    async def visible():
        for response in responses.writes:
            message = str(response.get("status_msg") or response.get("message") or "")
            if risk := risk_from_message(message):
                raise PlatformStop(risk)
            if response.get("status_code") not in (None, 0):
                raise ReplyError("reply_rejected", message or "Douyin rejected the reply.")
        if await _visible_reply(page, row, text).count():
            return True
        return False

    if await _wait_for(page, visible, 6):
        return True, responses.matching_reply_id(text, owner)
    if await _expand_replies(page, row) and await _wait_for(page, visible, 4):
        return True, responses.matching_reply_id(text, owner)
    return False, responses.matching_reply_id(text, owner)


async def _read_reply_id(work_id: str, comment_id: str, owner: str | None, text: str) -> str | None:
    async with _open_comment(work_id, comment_id, owner) as (page, verified_owner, comment, responses):
        async def row_ready():
            return await _find_row(page, comment)

        row = await _wait_for(page, row_ready, 5)
        if row is None:
            return None
        await _expand_replies(page, row)

        async def confirmed_id():
            return responses.matching_reply_id(text, verified_owner)

        return await _wait_for(page, confirmed_id, 5)


@audit_write("reply_comment")
async def confirm_reply_comment(confirm_token: str) -> dict:
    """Submit one prepared reply, then verify its text in the target comment thread."""
    async with OPERATION_LOCK:
        try:
            payload = CONFIRM_STORE.consume(confirm_token, KIND)
        except SafetyError as exc:
            return _failure("invalid_token", str(exc))
        work_id, comment_id, text = (payload[key] for key in ("work_id", "comment_id", "reply_text"))
        result = {"work_id": work_id, "comment_id": comment_id, "reply_id": None}
        submitted = False
        describe_operation(summary=text, target_id=comment_id, work_id=work_id)
        try:
            async with _open_comment(work_id, comment_id, payload["owner"]) as (page, owner, comment, responses):
                async def row_ready():
                    return await _find_row(page, comment)

                row = await _wait_for(page, row_ready, 5)
                if row is None:
                    return _failure("comment_row_unavailable", "The target comment row was not found.", result=result)
                if responses.matching_reply_id(text, owner) or await _visible_reply(page, row, text).count():
                    return _failure("already_exists", "An identical reply is already present in the thread.", result=result)
                await _send_reply(page, row, comment["author"], text)
                submitted = True
                visible, reply_id = await _verify_reply(page, row, responses, text, owner)
                result["reply_id"] = reply_id
                if not visible:
                    return _failure("unconfirmed", "The reply could not be verified in the comment thread. Check manually before sending again.",
                                    result=result, risk=risk_unknown())
            if result["reply_id"] is None:
                try:
                    result["reply_id"] = await _read_reply_id(work_id, comment_id, payload["owner"], text)
                except (Error, ReplyError):
                    pass  # The original thread already displayed the reply.
            return {**result, "ok": True, "success": True, "status": "replied",
                    "readback": "comment_thread", "risk": risk_none()}
        except PlatformStop as exc:
            return _failure(exc.risk["risk_code"], str(exc), result={
                **result, "browser_open": exc.browser_open, "screenshot": exc.screenshot, "submitted": submitted,
            }, risk=exc.risk)
        except ReplyError as exc:
            return _failure(exc.status, str(exc), result=result)
        except Error as exc:
            return _failure("unconfirmed", f"Browser action returned {type(exc).__name__}. Check the comment thread before sending again.",
                            result=result, risk=risk_unknown())
