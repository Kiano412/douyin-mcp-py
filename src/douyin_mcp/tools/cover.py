"""Cover-image upload robustness for the creator-center publish flow.

Why this exists: Douyin's cover editor can show "封面上传失败，请稍后重试"
while every network request returns HTTP 200 (ApplyImageUpload /
CommitImageUpload). HTTP 200 does NOT mean business success — Douyin APIs
commonly return 200 with an error code in the JSON body. This module:

1. Captures cover-related responses (status + truncated, redacted body)
   so failures are diagnosable from the returned dict / logs.
2. Handles the cover-editor dialog with a bounded strategy:
   wait for success -> retry once -> close & use default cover, or abort
   (configurable). Never retries forever.
3. Pre-validates cover images at prepare time (format/size/ratio).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import struct
import time
from pathlib import Path

from playwright.async_api import Error

from .. import selectors as sel
from ..browser import browser_action

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 1. Response capture + business-error parsing
# ---------------------------------------------------------------------------

COVER_URL_KEYWORDS = (
    "applyimageupload",
    "commitimageupload",
    "cover",
    "imageupload",
    "image_upload",
    "uploadimage",
    "upload_image",
)

_BODY_EXCERPT_LIMIT = 500
_SENSITIVE_RE = re.compile(
    r"(?i)(cookie|token|authorization|session|secret|password|sign|signature)"
    r"(\"?\s*[:=]\s*\"?)([^\s\"',;&}]+)"
)

# JSON keys Douyin/ByteDance APIs use for the business status code.
_CODE_KEYS = ("code", "status_code", "err_no", "errno", "error_code", "ret", "status")
_MESSAGE_KEYS = ("message", "msg", "err_msg", "error_msg", "status_msg", "description")
_SUCCESS_CODES = {0, "0", 200, "200", "success", "ok", True}


def is_cover_request(url: str) -> bool:
    lowered = (url or "").lower()
    return any(k in lowered for k in COVER_URL_KEYWORDS)


def sanitize_excerpt(text: str, limit: int = _BODY_EXCERPT_LIMIT) -> str:
    """Truncate a response body and redact anything credential-looking."""
    cleaned = _SENSITIVE_RE.sub(r"\1\2<redacted>", text or "")
    cleaned = cleaned.strip()
    if len(cleaned) > limit:
        cleaned = cleaned[:limit] + f"...<truncated {len(cleaned) - limit} chars>"
    return cleaned


def _find_first(obj, keys):
    if isinstance(obj, dict):
        for key in keys:
            if key in obj and obj[key] not in (None, ""):
                return obj[key]
        for value in obj.values():
            found = _find_first(value, keys)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _find_first(item, keys)
            if found is not None:
                return found
    return None


def parse_cover_response(status: int, body_text: str) -> dict:
    """Judge business success from HTTP status AND the JSON body.

    Returns {ok, status, code, message, body_excerpt}. ``ok`` is False when
    the HTTP status is not 2xx, or when the body carries a non-success
    business code even though HTTP said 200.
    """
    excerpt = sanitize_excerpt(body_text)
    code = None
    message = None
    parsed = None
    try:
        parsed = json.loads(body_text) if body_text else None
    except (ValueError, TypeError):
        parsed = None
    if parsed is not None:
        code = _find_first(parsed, _CODE_KEYS)
        message = _find_first(parsed, _MESSAGE_KEYS)
    if not (200 <= status < 300):
        ok = False
    elif code is not None:
        ok = code in _SUCCESS_CODES
    else:
        ok = True  # 2xx and no business code to contradict it
    return {
        "ok": ok,
        "status": status,
        "code": code,
        "message": str(message)[:200] if message is not None else None,
        "body_excerpt": excerpt,
    }


class CoverResponseCapture:
    """Attach to a Playwright page; records cover-related responses."""

    def __init__(self, max_records: int = 20):
        self.records: list[dict] = []
        self.max_records = max_records

    def attach(self, page) -> None:
        page.on("response", self._on_response)

    async def _on_response(self, response) -> None:
        try:
            url = response.url
            if not is_cover_request(url):
                return
            try:
                body = await response.text()
            except Exception:
                body = ""
            record = {"url": url.split("?")[0], **parse_cover_response(response.status, body)}
            self.records.append(record)
            del self.records[: -self.max_records]
            if not record["ok"]:
                log.warning(
                    "cover request business failure: %s HTTP %s code=%s msg=%s body=%s",
                    record["url"], record["status"], record["code"],
                    record["message"], record["body_excerpt"],
                )
            else:
                log.info("cover request ok: %s HTTP %s", record["url"], record["status"])
        except Exception:
            log.exception("cover response capture failed")

    @property
    def failures(self) -> list[dict]:
        return [r for r in self.records if not r["ok"]]

    def summary(self) -> dict:
        return {
            "requests": [
                {k: r[k] for k in ("url", "status", "ok", "code", "message")}
                for r in self.records
            ],
            "failures": self.failures,  # includes body_excerpt for diagnosis
        }


# ---------------------------------------------------------------------------
# 2. Cover image pre-validation (prepare stage)
# ---------------------------------------------------------------------------

COVER_OK_FORMATS = {"jpeg", "png"}
COVER_MAX_SIZE_BYTES = 10 * 1024 * 1024  # warn above this
COVER_MIN_SHORT_SIDE = 720  # warn below this
COVER_RATIOS = ((3, 4), (4, 3))  # common Douyin cover ratios
_RATIO_TOLERANCE = 0.06


def _sniff_format(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data.startswith(b"BM"):
        return "bmp"
    return "unknown"


def _png_dimensions(data: bytes) -> tuple[int, int] | None:
    if len(data) >= 24 and data[12:16] == b"IHDR":
        width, height = struct.unpack(">II", data[16:24])
        return width, height
    return None


def _jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xC0, 0xC1, 0xC2):  # SOF0/1/2
            height, width = struct.unpack(">HH", data[i + 5 : i + 9])
            return width, height
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        length = struct.unpack(">H", data[i + 2 : i + 4])[0]
        i += 2 + length
    return None


def validate_cover_image(path: str | Path) -> dict:
    """Validate a cover image. Format problems are hard errors; size and
    ratio problems are warnings (Douyin may still accept the image)."""
    p = Path(path)
    result: dict = {
        "path": str(p), "ok": True, "format": None, "width": None,
        "height": None, "size_bytes": None, "errors": [], "warnings": [],
    }
    try:
        data = p.read_bytes()
    except OSError as exc:
        result["ok"] = False
        result["errors"].append(f"cannot read cover image: {exc}")
        return result
    result["size_bytes"] = len(data)
    fmt = _sniff_format(data)
    result["format"] = fmt
    if fmt not in COVER_OK_FORMATS:
        result["ok"] = False
        result["errors"].append(
            f"cover format {fmt!r} is likely rejected by Douyin's cover "
            "upload; convert the cover to jpg or png first"
        )
        return result
    dims = _png_dimensions(data) if fmt == "png" else _jpeg_dimensions(data)
    if dims:
        result["width"], result["height"] = dims
        ratio = dims[0] / dims[1] if dims[1] else 0
        if not any(abs(ratio - w / h) <= _RATIO_TOLERANCE for w, h in COVER_RATIOS):
            result["warnings"].append(
                f"cover ratio {dims[0]}x{dims[1]} is not near 3:4 or 4:3; "
                "Douyin may crop it"
            )
        if min(dims) < COVER_MIN_SHORT_SIDE:
            result["warnings"].append(
                f"cover short side {min(dims)}px < {COVER_MIN_SHORT_SIDE}px; may look blurry"
            )
    else:
        result["warnings"].append("could not read cover dimensions")
    if len(data) > COVER_MAX_SIZE_BYTES:
        result["warnings"].append(
            f"cover is {len(data) / 1024 / 1024:.1f}MB > 10MB; upload may fail, compress it"
        )
    return result


# ---------------------------------------------------------------------------
# 3. Cover-editor dialog handling (bounded state machine)
# ---------------------------------------------------------------------------

# Dialog states: no_dialog / uploading / success / failed / timeout
# Actions: proceed / wait / retry / close_default / abort
def decide_cover_action(
    state: str, attempt: int, max_retries: int, policy: str,
    explicit_cover: bool = False,
) -> str:
    """Pure decision logic, unit-testable without a browser.

    An explicitly prepared cover is never silently dropped: once retries
    are exhausted, failure/timeout aborts the publish regardless of the
    fallback policy (which only applies to Douyin's implicit cover).
    """
    if state in ("no_dialog", "success"):
        return "proceed"
    if state == "uploading":
        return "wait"
    # failed / timeout
    if attempt < max_retries:
        return "retry"
    return "abort" if explicit_cover or policy == "abort" else "close_default"


async def _any_visible(page, selectors: list[str]) -> bool:
    for selector in selectors:
        try:
            el = page.locator(selector).first
            if await el.count() > 0 and await el.is_visible():
                return True
        except Exception:
            continue
    return False


async def _any_text_visible(page, texts: list[str]) -> bool:
    for text in texts:
        try:
            el = page.get_by_text(text, exact=False).first
            if await el.count() > 0 and await el.is_visible():
                return True
        except Exception:
            continue
    return False


async def _click_first_text(page, texts: list[str]) -> bool:
    for text in texts:
        for make in (
            lambda: page.get_by_role("button", name=text, exact=True),
            # e.g. "编辑封面" is clickable text, not a button role
            lambda: page.get_by_text(text, exact=True),
        ):
            try:
                loc = make()
                # Try every match: a hidden/background same-text element
                # (e.g. 确定 behind the crop dialog) must not shadow
                # the visible one.
                for i in range(min(await loc.count(), 8)):
                    el = loc.nth(i)
                    if not await el.is_visible():
                        continue
                    try:
                        await el.scroll_into_view_if_needed(timeout=3000)
                    except Exception:
                        pass
                    try:
                        await browser_action(el.click, timeout=3500)
                        return True
                    except Exception as exc:
                        log.warning("click %s candidate %s failed: %s",
                                    text, i, type(exc).__name__)
                        continue
            except Exception:
                continue
    return False


async def _dialog_state(page) -> str:
    if await _any_text_visible(page, sel.COVER_FAILURE_TEXTS):
        return "failed"
    dialog = await _any_visible(page, sel.COVER_DIALOG_SELECTORS)
    if not dialog:
        # The normal form also has an "编辑封面" link. Only treat that
        # text as a dialog when it occurs inside a visible modal overlay.
        dialog = await _any_visible(page, ["[class*='modalOverlay']:has-text('编辑封面')"])
    if not dialog:
        return "no_dialog"
    if await _any_text_visible(page, sel.COVER_SUCCESS_TEXTS):
        return "success"
    return "uploading"


async def _wait(page, ms: int) -> None:
    try:
        await page.wait_for_timeout(ms)
    except Exception:
        await asyncio.sleep(ms / 1000)


async def _retry_cover_upload(page, cover_path: str | None) -> bool:
    """One retry: re-select the cover file if we have one, else click a
    retry/re-upload button if the dialog offers one."""
    if cover_path:
        # Never feed the cover file when no cover dialog is present: the
        # only file inputs then belong to the post itself, and setting
        # files on one would replace the post's media with the cover.
        if await _dialog_state(page) == "no_dialog":
            return False
        for selector in sel.COVER_FILE_INPUT_SELECTORS:
            try:
                el = page.locator(selector).first
                if await el.count() > 0:
                    await browser_action(el.set_input_files, cover_path)
                    return True
            except Exception:
                continue
    return await _click_first_text(page, sel.COVER_RETRY_BUTTON_TEXTS)


async def _close_dialog_default(page) -> bool:
    if await _click_first_text(page, sel.COVER_CLOSE_BUTTON_TEXTS):
        return True
    try:
        await browser_action(page.keyboard.press, "Escape")
        return True
    except Exception:
        return False


async def handle_cover_dialog(
    page, cover_path: str | None, config, explicit_cover: bool = False
) -> dict:
    """Detect and resolve the cover-editor dialog before publishing.

    Bounded: poll until success/failure/timeout, retry at most
    ``config.cover_max_retries`` times, then fall back to closing the
    dialog (default cover) or abort, per ``config.cover_policy``.
    With ``explicit_cover=True`` the fallback is disabled: if the cover
    the user prepared cannot be confirmed applied, publishing aborts
    with an explicit error instead of silently using the default cover.
    Returns {state, action, attempts, ok_to_publish, detail}.
    """
    attempt = 0
    while True:
        deadline = time.monotonic() + config.cover_wait_timeout_ms / 1000
        state = await _dialog_state(page)
        while state == "uploading" and time.monotonic() < deadline:
            await _wait(page, config.cover_poll_interval_ms)
            state = await _dialog_state(page)
        if state == "uploading":
            state = "timeout"
        action = decide_cover_action(
            state, attempt, config.cover_max_retries, config.cover_policy,
            explicit_cover=explicit_cover,
        )
        log.info("cover dialog state=%s attempt=%d action=%s", state, attempt, action)
        if action == "proceed":
            if state == "success":
                await _click_first_text(page, sel.COVER_CONFIRM_BUTTON_TEXTS)
            return {"state": state, "action": action, "attempts": attempt,
                    "ok_to_publish": True, "detail": "cover ok or no dialog"}
        if action == "retry":
            attempt += 1
            if await _retry_cover_upload(page, cover_path):
                continue
            # Could not even trigger a retry: fall through to policy.
            # An explicit cover that cannot even be re-fed aborts.
            action = (
                "abort"
                if explicit_cover or config.cover_policy == "abort"
                else "close_default"
            )
        if action == "close_default":
            closed = await _close_dialog_default(page)
            await _wait(page, 1000)
            still_open = await _dialog_state(page) not in ("no_dialog",)
            return {"state": state, "action": action, "attempts": attempt,
                    "ok_to_publish": closed and not still_open,
                    "detail": "closed cover dialog, using default cover"
                    if closed and not still_open else "could not close cover dialog"}
        # abort
        return {"state": state, "action": "abort", "attempts": attempt,
                "ok_to_publish": False,
                "detail": (
                    "explicit cover could not be confirmed applied; "
                    "nothing published (fix the cover or prepare without one)"
                    if explicit_cover
                    else "cover upload failed and policy=abort; nothing published"
                )}


async def maybe_open_cover_editor(page, cover_path: str, *, video: bool = False) -> bool:
    """Drive the cover editor page end to end (verified 2026-12-17):

    编辑封面 -> 上传封面 -> 选择文件 -> 裁剪封面 -> 确定裁剪
    -> 确定封面设置 -> 返回发布表单

    Returns True only after the flow returns to the publish form.
    False means the cover was NOT confirmed applied and the caller
    must abort rather than publish with the default cover.
    """
    # Close any topic suggestion popup first: it covers the entry.
    try:
        await page.keyboard.press("Escape")
        neutral = page.get_by_text("基础信息", exact=True).first
        if await neutral.count():
            await neutral.click()
        await _wait(page, 600)
    except Exception:
        pass
    if not await _click_first_text(page, sel.COVER_OPEN_BUTTON_TEXTS):
        # Entry may sit below the fold or appear on image hover.
        try:
            await page.mouse.wheel(0, 600)
            await _wait(page, 800)
        except Exception:
            pass
        if not await _click_first_text(page, sel.COVER_OPEN_BUTTON_TEXTS):
            try:
                loc = page.get_by_text("编辑封面", exact=True)
                log.warning("cover open diagnostics: count=%s url=%s",
                            await loc.count(), page.url)
                for i in range(min(await loc.count(), 5)):
                    el = loc.nth(i)
                    log.warning("  candidate %s visible=%s box=%s", i,
                                await el.is_visible(),
                                await el.bounding_box())
            except Exception as exc:
                log.warning("cover open diagnostics failed: %s", exc)
            log.warning("cover flow failed at step: open editor")
            return False
    await _wait(page, 1500)
    # Upload tab (may already be active)
    await _click_first_text(page, ["上传封面"])
    await _wait(page, 800)
    # A failed or incomplete editor transition must not replace the post's media.
    fed = False
    for selector in sel.COVER_FILE_INPUT_SELECTORS:
        try:
            el = page.locator(selector).first
            if await el.count() > 0:
                await browser_action(el.set_input_files, cover_path)
                fed = True
                break
        except Exception:
            continue
    if not fed:
        # Dump what the editor page actually shows so the next fix
        # is based on evidence, not guessing.
        try:
            inputs = await page.locator("input[type='file']").count()
            texts = await page.evaluate(
                "() => [...document.querySelectorAll('button,a,span,div')]"
                ".filter(e => e.children.length === 0 && e.offsetParent)"
                ".map(e => e.textContent.trim()).filter(t => t && t.length < 20)"
                ".slice(0, 60)")
            log.warning("cover feed-file diagnostics: file_inputs=%s "
                        "url=%s visible_texts=%s", inputs, page.url, texts)
        except Exception as exc:
            log.warning("cover diagnostics failed: %s", exc)
        log.warning("cover flow failed at step: feed file")
        return False
    if video:
        visible = page.locator(":visible")
        video_editor = page.get_by_text("设置竖封面", exact=True).and_(visible)
        horizontal_prompt = page.get_by_role("dialog").filter(
            has=page.get_by_text("设置横封面获更多流量", exact=True)
        ).and_(visible)

    # Confirm steps vary (确定裁剪 / 确定封面设置 / plain 确定 on the
    # 设置封面 page, verified by screenshot 2026-12-17): click the
    # first matching confirm, repeat until back on the publish form.
    async def returned_to_form():
        if video:
            return (
                not await video_editor.count()
                and not await horizontal_prompt.count()
                and await _any_text_visible(page, ["暂存离开"])
                and not await _any_text_visible(page, sel.COVER_FAILURE_TEXTS)
            )
        return await _any_text_visible(page, ["编辑封面"]) and not await _any_text_visible(
            page, ["设置封面", "裁剪封面", *sel.COVER_FAILURE_TEXTS]
        )

    for confirmation in range(3):
        if confirmation and await returned_to_form():
            return True
        deadline = time.monotonic() + 10
        clicked = False
        while time.monotonic() < deadline:
            if confirmation and await returned_to_form():
                return True
            if video and await horizontal_prompt.count():
                # Saving the vertical cover can offer an additional,
                # optional horizontal cover. The prepared file is vertical.
                skip = horizontal_prompt.get_by_role("button", name="暂不设置", exact=True)
                if await skip.count() != 1:
                    log.warning("cover flow failed at step: optional horizontal cover")
                    return False
                try:
                    await browser_action(skip.click, timeout=5000)
                    await video_editor.wait_for(state="hidden", timeout=15000)
                except Error as exc:
                    log.warning("cover flow failed at step: close video cover editor (%s)", type(exc).__name__)
                    return False
                log.info("Video cover saved after declining optional horizontal cover")
                return await returned_to_form()
            if await _click_first_text(page, ["确定裁剪", "完成裁剪", "确定封面设置", "确定", "完成"]):
                clicked = True
                break
            await _wait(page, 500)
        if not clicked:
            if confirmation and await returned_to_form():
                return True
            log.warning("cover flow failed at step: confirm")
            return False
        await _wait(page, 1500)
    # Back on the publish form: 编辑封面 entry visible again.
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if await returned_to_form():
            return True
        await _wait(page, 500)
    log.warning("cover flow failed at step: return to form")
    return False
