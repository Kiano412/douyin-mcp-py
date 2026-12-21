"""Track a single submitted form while its browser remains open."""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from secrets import token_urlsafe

from playwright.async_api import Error, Page

from ..browser import BROWSER, browser_action
from ..config import CONFIG
from ..selectors import CREATOR_MANAGE
from .risk import risk_none, risk_unknown, risk_verification
from .work_status import find_work_matches, map_work_status

log = logging.getLogger(__name__)

VERIFICATION_TEXT = re.compile(r"接收短信验证码|使用原设备扫码|为确保是本人操作")
REVIEW_TEXT = re.compile(r"审核中|待审核|审核通过|已发布|审核未通过|审核不通过|发布失败|私密")


WORK_LIST_PATH = "/janus/douyin/creator/pc/work_list"

_manage_page: Page | None = None


async def _shared_manage_page() -> Page:
    """Reuse one content-management page across status polls.

    Opening/closing a page per poll (up to 60) churned the browser and
    raised TargetClosedError mid-publish (2026-12-17). Reload instead.
    """
    global _manage_page
    if _manage_page is None or _manage_page.is_closed():
        _manage_page = await BROWSER.new_page()
    return _manage_page


async def management_status(title: str, description: str = "", *, report_risk: bool = False) -> dict | None:
    """Count title matches in content management and read their status.

    Primary source: the work_list API response the page itself makes
    (passively intercepted; no forged requests). Its status object
    carries is_private/private_status/in_reviewing/is_prohibited, which
    map to publish/audit/visibility. DOM label scraping is the fallback
    when the API response is not seen. Public works often show no DOM
    label, which is why label-only checks returned "listed".
    Returns {"count", "label", "work_status"} or None if unreadable.
    """
    page = None
    payloads: list[dict] = []

    async def on_response(response):
        if WORK_LIST_PATH in response.url:
            try:
                payloads.append(await response.json())
            except Exception:
                pass

    try:
        page = await _shared_manage_page()
        page.on("response", on_response)
        await browser_action(page.goto, CREATOR_MANAGE, wait_until="domcontentloaded", timeout=10000)
        for _ in range(25):
            if report_risk:
                challenge = page.get_by_text(VERIFICATION_TEXT).and_(page.locator(":visible"))
                if await challenge.count():
                    return {"risk": risk_verification()}
            if payloads:
                break
            await page.wait_for_timeout(200)
        if payloads:
            matches = find_work_matches(payloads[-1], title, description)
            work_status = map_work_status(matches[0]) if matches else None
            return {"count": len(matches), "label": "", "work_status": work_status}
        cards = page.locator("article[class*='creator-work-card']")
        ready = cards.or_(page.get_by_text("没有更多作品", exact=True))
        await ready.first.wait_for(state="visible", timeout=5000)
        # Image-text rows join the title and description with a period.
        # Video rows use a space and can truncate the description.
        description_prefix = " ".join(description.split())[:16]
        video_suffix = rf"|\s+{re.escape(description_prefix)}" if description_prefix else ""
        title_pattern = re.compile(rf"^{re.escape(title)}(?:$|[。\n]{video_suffix})")
        matches = cards.get_by_text(title_pattern).and_(page.locator(":visible"))
        count = await matches.count()
        if count == 0:
            return {"count": 0, "label": "", "work_status": None}
        label = await matches.first.evaluate(
            """(element, pattern) => {
                const status = new RegExp(pattern);
                const row = element.closest('article');
                if (!row) return '';
                const labels = row.innerText.split('\\n').map(line => line.trim())
                    .filter(line => line.match(status)?.[0] === line);
                return labels.find(label => label !== '私密') || labels[0] || '';
            }""",
            REVIEW_TEXT.pattern,
            timeout=3000,
        )
        return {"count": count, "label": label, "work_status": None}
    except Error:
        log.info("Could not read content management for publication verification")
        return None
    finally:
        if page is not None and not page.is_closed():
            try:
                page.remove_listener("response", on_response)
            except Exception:
                pass


@dataclass
class PublishAttempt:
    page: Page
    title: str
    before: dict | None
    publish_id: str
    description: str = ""
    # Wall-clock submission time (for reporting) and a monotonic stamp
    # (for pending-TTL expiry; immune to clock changes).
    submitted_at: float = field(default_factory=time.time)
    created_at: float = field(default_factory=time.monotonic)
    publish_at: str | None = None

    def age_seconds(self) -> float:
        return time.monotonic() - self.created_at

    @classmethod
    async def create(cls, page: Page, title: str, description: str = "") -> PublishAttempt:
        return cls(page, title, await management_status(title, description), token_urlsafe(16), description)

    async def status(self) -> dict:
        result = {"ok": False, "publish_id": self.publish_id, "title": self.title}
        is_open = not self.page.is_closed()
        if is_open:
            for frame in self.page.frames:
                try:
                    challenge = frame.get_by_text(VERIFICATION_TEXT).and_(frame.locator(":visible"))
                    if await challenge.count():
                        return {
                            **result, "status": "verification_required",
                            "risk": risk_verification(),
                            "browser_open": not CONFIG.headless,
                            "message": (
                                "Complete verification in the open browser, then call check_publish_status."
                                if not CONFIG.headless else
                                "Manual verification requires a visible browser (DOUYIN_HEADLESS=0). "
                                "This verification page cannot be used in headless mode."
                            ),
                        }
                except Error:
                    continue  # A verification iframe may detach while the user completes it.

        published_notice = False
        try:
            if not self.page.is_closed():
                visible = self.page.locator(":visible")
                success_text = re.compile(r"^(?:定时)?发布成功$") if self.publish_at else "发布成功"
                published_notice = bool(await self.page.get_by_text(success_text, exact=True).and_(visible).count())
                if await self.page.get_by_text("发布失败", exact=True).and_(visible).count():
                    return {**result, "status": "failed", "message": "Douyin displayed 发布失败."}
        except Error:
            pass  # The browser may close during the verification handoff.

        # An existing post with this title is not proof that this submission
        # succeeded; a count that grew by exactly one since submission is.
        # (Previously only 0 -> 1 counted, so reposting an existing title
        # stayed unconfirmed forever and blocked every later publish.)
        after = await management_status(self.title, self.description)
        if (
            self.before is not None
            and after
            and after["count"] == self.before["count"] + 1
        ):
            work_status = after.get("work_status")
            if work_status:
                if work_status["audit_status"] == "pending":
                    return {**result, "status": "under_review", **work_status}
                if work_status["audit_status"] == "rejected":
                    return {**result, "status": "failed", **work_status}
                return {**result, "ok": True, "status": "published", "risk": risk_none(), **work_status}
            label = after["label"]
            if label in {"审核中", "待审核"}:
                return {**result, "status": "under_review", "management_status": label}
            if label in {"审核未通过", "审核不通过", "发布失败"}:
                return {**result, "status": "failed", "management_status": label}
            if label in {"已发布", "审核通过", "私密"} or published_notice:
                return {**result, "ok": True, "status": "published", "management_status": label or None}
            return {**result, "status": "listed", "message": "New work found in content management. Its final status is not shown."}
        if published_notice:
            return {**result, "ok": True, "status": "published", "message": "Douyin displayed 发布成功."}
        return {**result, "status": "unconfirmed", "risk": risk_unknown(),
                "message": "No publication result was confirmed. Check content management before any new submission."}
