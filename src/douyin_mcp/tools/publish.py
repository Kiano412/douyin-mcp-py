"""Two-step publishing: prepare (validate + preview + token) -> confirm.

confirm_* is the only code path that touches the creator-center upload
page, and it requires the single-use token issued by prepare_*.
"""
from __future__ import annotations

import logging
import pathlib
import re
import time

from playwright.async_api import Error, Locator

from .. import selectors as sel
from ..browser import BROWSER, browser_action, goto, bring_page_to_front
from ..config import CONFIG
from ..operation_log import append_operation, audit_write, describe_operation
from ..safety import CONFIRM_STORE, OPERATION_LOCK, SafetyError, resolve_media_file
from .cover import (
    CoverResponseCapture,
    handle_cover_dialog,
    maybe_open_cover_editor,
    validate_cover_image,
)
from .human import human_click, human_type
from .publish_settings import VISIBILITY_LABELS, apply_publish_settings, validate_publish_at
from .publish_status import PublishAttempt, management_status
from .risk import PlatformStop, risk_none, risk_unknown, stop_on_platform_risk, visible_platform_risk

log = logging.getLogger(__name__)

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_EXTS = {".mp4", ".mov", ".webm"}
PUBLISH_KINDS = ("image_text", "video", "article")
# Shared with delete_cookies (see safety.OPERATION_LOCK): a logout can
# never land while a publish flow is running.
_publish_lock = OPERATION_LOCK
_pending_publish: PublishAttempt | None = None
# A pending (unconfirmed / awaiting verification) submission blocks new
# publishes, but only for this long. After the TTL it is cleared so one
# stuck submission cannot block publishing forever; the caller is told
# to verify in content management before resubmitting (duplicate risk).
PENDING_PUBLISH_TTL_SECONDS = 30 * 60


def _validate_files(paths: list[str], allowed_exts: set[str], kind: str) -> list[str]:
    if not paths:
        raise SafetyError(f"{kind} needs at least one media file")
    resolved = []
    for p in paths:
        f = resolve_media_file(CONFIG.media_dir, p)
        if f.suffix.lower() not in allowed_exts:
            raise SafetyError(f"unsupported {kind} file type: {f.name}")
        resolved.append(str(f))
    return resolved


def _prepare_cover(cover: str | None) -> tuple[str | None, dict | None]:
    """Validate a video or article cover at prepare time."""
    if cover:
        resolved = resolve_media_file(CONFIG.media_dir, cover)
        check = validate_cover_image(resolved)
        if not check["ok"]:
            raise SafetyError("; ".join(check["errors"]))
        return str(resolved), check
    return None, None


def _validate_visibility(visibility: str) -> None:
    # No "default"/unset option: leaving visibility unset publishes with
    # the account default (usually public), which is exactly the accident
    # the private-by-default rule exists to prevent.
    if visibility not in VISIBILITY_LABELS:
        raise SafetyError(
            "visibility must be 'private', 'friends', or 'public'"
        )


async def prepare_publish_image_text(
    title: str,
    images: list[str],
    description: str = "",
    tags: list[str] | None = None,
    cover: str | None = None,
    visibility: str = "private",
    allow_download: bool | None = None,
    publish_at: str | None = None,
) -> dict:
    """Validate an image-text post and return a preview + confirm token.

    Does NOT publish anything. Review the preview, then call
    confirm_publish with the token within 10 minutes.
    Douyin uses the uploaded images for the cover. Omit ``cover`` for image-text.
    ``visibility`` defaults to private. ``allow_download=None`` uses the platform default.
    ``publish_at=None`` publishes immediately; otherwise use Beijing time, YYYY-MM-DD HH:MM.
    """
    _validate_visibility(visibility)
    validate_publish_at(publish_at)
    if cover is not None:
        raise SafetyError("图文使用平台默认封面，请去掉 cover 参数")
    files = _validate_files(images, IMAGE_EXTS, "image")
    payload = {
        "title": title.strip(),
        "description": description.strip(),
        "tags": tags or [],
        "images": files,
        "cover": None,
        "visibility": visibility,
        "allow_download": allow_download,
        "publish_at": publish_at,
    }
    if not payload["title"]:
        raise SafetyError("title must not be empty")
    token = CONFIRM_STORE.prepare("image_text", payload)
    return {
        "preview": payload,
        "cover_check": None,
        "confirm_token": token,
        "expires_in_seconds": CONFIRM_STORE.ttl,
        "next_step": "Review, then call confirm_publish(confirm_token).",
    }


async def prepare_publish_video(
    title: str,
    video: str,
    description: str = "",
    tags: list[str] | None = None,
    cover: str | None = None,
    visibility: str = "private",
    allow_download: bool | None = None,
    publish_at: str | None = None,
) -> dict:
    """Validate a video post and return a preview + confirm token.

    Optional ``cover`` is a media-dir-relative cover image (jpg/png);
    if it cannot be applied at publish time, publishing aborts instead
    of silently using the default cover.
    ``visibility`` defaults to private. ``allow_download=None`` uses the platform default.
    ``publish_at=None`` publishes immediately; otherwise use Beijing time, YYYY-MM-DD HH:MM.
    """
    _validate_visibility(visibility)
    validate_publish_at(publish_at)
    files = _validate_files([video], VIDEO_EXTS, "video")
    cover_path, cover_check = _prepare_cover(cover)
    payload = {
        "title": title.strip(),
        "description": description.strip(),
        "tags": tags or [],
        "video": files[0],
        "cover": cover_path,
        "visibility": visibility,
        "allow_download": allow_download,
        "publish_at": publish_at,
    }
    if not payload["title"]:
        raise SafetyError("title must not be empty")
    token = CONFIRM_STORE.prepare("video", payload)
    return {
        "preview": payload,
        "cover_check": cover_check,
        "confirm_token": token,
        "expires_in_seconds": CONFIRM_STORE.ttl,
        "next_step": "Review, then call confirm_publish(confirm_token).",
    }


async def prepare_publish_article(
    title: str, body: str, cover: str, summary: str = "", visibility: str = "private"
) -> dict:
    """Preview a plain-text article with its required cover. Defaults to 仅自己可见."""
    _validate_visibility(visibility)
    title, body, summary = title.strip(), body.strip(), summary.strip()
    if not title or len(title) > 30:
        raise SafetyError("article title must contain 1 to 30 characters")
    if not 100 <= len(body) <= 20000:
        raise SafetyError("文章正文须为 100–20,000 字")
    if len(summary) > 30:
        raise SafetyError("article summary must contain at most 30 characters")
    if not cover.strip():
        raise SafetyError("article requires a JPG or PNG cover in the media directory")
    cover_path, cover_check = _prepare_cover(cover)
    payload = {"title": title, "body": body, "summary": summary, "cover": cover_path,
               "visibility": visibility}
    return {
        "preview": payload,
        "cover_check": cover_check,
        "confirm_token": CONFIRM_STORE.prepare("article", payload),
        "expires_in_seconds": CONFIRM_STORE.ttl,
        "next_step": "Review, then call confirm_publish(confirm_token).",
    }


async def _fill_first(page, selectors: list[str], text: str) -> bool:
    for selector in selectors:
        try:
            el = page.locator(selector).first
            if await el.count() > 0 and await el.is_visible():
                await human_type(el, text)
                # Typing #话题 opens a suggestion popup that can cover
                # the cover area (verified 2026-12-17); close it and
                # blur before moving on.
                try:
                    await page.keyboard.press("Escape")
                    await page.wait_for_timeout(400)
                    # Escape alone does not close the topic popup
                    # (probe 2026-12-17); click a safe neutral label.
                    neutral = page.get_by_text("基础信息", exact=True).first
                    if await neutral.count():
                        await neutral.click()
                    await page.wait_for_timeout(600)
                except Exception:
                    pass
                return True
        except Exception as exc:
            log.warning("fill selector %s failed: %s: %s",
                        selector, type(exc).__name__, exc)
            continue
    log.warning("no fill selector matched among %s", selectors)
    return False


def _screenshot(page, name: str):
    CONFIG.ensure_dirs()
    return CONFIG.screenshot_dir / f"{name}-{int(time.time())}.png"


async def _insert_topic(page, editor, tag: str) -> str:
    mentions = editor.locator('[data-mention="#"]')
    previous_count = await mentions.count()
    await human_type(editor, f" #{tag}", append=True)
    suggestions = page.locator("[class*='mention-suggest-item-container']")
    visible = page.locator(":visible")
    exact = suggestions.get_by_text(re.compile(rf"^#\s*{re.escape(tag)}$", re.I)).and_(visible).first
    try:
        await exact.wait_for(state="visible", timeout=3000)
        choice, match_type = exact, "exact"
    except Error:
        choice = suggestions.get_by_text(re.compile(r"^#\s*[^#\n]+$")).and_(visible).first
        match_type = "first suggestion"
        if not await choice.count():
            raise SafetyError(f"No visible topic suggestion for {tag}") from None

    selected = (await choice.inner_text()).strip()
    await browser_action(choice.click, timeout=5000)
    created = mentions.nth(previous_count)
    await created.wait_for(state="visible", timeout=3000)
    inserted_name = re.sub(r"[\s\u200b]+", "", await created.inner_text()).casefold()
    selected_name = re.sub(r"\s+", "", selected).casefold()
    if inserted_name != selected_name:
        raise SafetyError(f"Topic {tag} did not match the selected suggestion {selected}")
    log.info("tag %s: selected %s: %s", tag, match_type, selected)
    return selected


async def _check_topic_layout(editor, description: str, selected_topics: list[str]) -> None:
    def normalized(text: str) -> str:
        return " ".join(re.sub(r"[\u200b\ufeff]", "", text).split())

    expected = normalized(" ".join([description, *selected_topics]))
    actual = normalized(await editor.inner_text())
    mentions = await editor.locator('[data-mention="#"]').all_inner_texts()
    if actual != expected or [normalized(tag) for tag in mentions] != [normalized(tag) for tag in selected_topics]:
        raise SafetyError("Description and structured topics are not in the expected order")


async def _fill_article(page, payload: dict) -> dict:
    """Fill the article and require its cover editor to finish before submission."""
    await browser_action(page.get_by_text("发布文章", exact=True).click)
    await browser_action(page.get_by_role("button", name="我要发文", exact=True).click)
    await human_type(page.get_by_placeholder("请输入文章标题", exact=False), payload["title"])
    if payload["summary"]:
        await human_type(page.get_by_placeholder("添加内容摘要", exact=False), payload["summary"])
    editor = page.get_by_role("textbox").and_(page.locator("[contenteditable='true']"))
    await browser_action(editor.fill, payload["body"])

    async with page.expect_file_chooser(timeout=10000) as chooser:
        await browser_action(page.get_by_text("点击上传封面图", exact=True).click, timeout=8000)
    await browser_action((await chooser.value).set_files, payload["cover"])
    dialog = page.locator("[class*='modalOverlay']:has-text('编辑封面')")
    complete = dialog.get_by_role("button", name="完成", exact=True)
    for attempt in range(CONFIG.cover_max_retries + 1):
        await browser_action(complete.click, timeout=10000)
        try:
            await dialog.wait_for(state="hidden", timeout=CONFIG.cover_wait_timeout_ms)
            return {"ok_to_publish": True, "detail": "article cover editor completed", "attempts": attempt + 1}
        except Error:
            if page.is_closed():
                raise
    return {"ok_to_publish": False, "detail": "article cover editor did not complete",
            "attempts": CONFIG.cover_max_retries + 1}


async def _do_publish(payload: dict, kind: str) -> dict:
    global _pending_publish
    page = await BROWSER.new_page()
    # Capture cover-upload responses from the start: HTTP 200 with a
    # business error code in the body is exactly how cover failures hide.
    capture = CoverResponseCapture()
    capture.attach(page)
    cover_result: dict | None = None
    keep_page = False

    def finish(result: dict) -> dict:
        result.setdefault("risk", risk_unknown())
        result["cover"] = {"dialog": cover_result, "responses": capture.summary()}
        if capture.failures:
            result["cover_warning"] = (
                "cover request(s) returned business errors; see "
                "cover.responses.failures[].body_excerpt"
            )
        return result

    try:
        if kind != "article":
            validate_publish_at(payload.get("publish_at"))
        await goto(page, sel.CREATOR_UPLOAD)
        await page.wait_for_timeout(3000)
        await stop_on_platform_risk(page)
        if any(k in page.url for k in ("login", "passport")):
            return finish({
                "ok": False,
                "error": "not logged in on creator surface; run get_login_qrcode first",
                "url": page.url,
            })
        title_text = payload["title"]
        desc_text = ""
        selected_topics: list[str] = []
        editor = None
        if kind == "article":
            cover_result = await _fill_article(page, payload)
        else:
            if kind == "image_text":
                await browser_action(page.get_by_text("发布图文", exact=True).first.click)
                upload = page.locator("input[type='file'][accept*='image']").first
                files = payload["images"]
            else:
                upload = page.locator("input[type='file'][accept*='video']").first
                files = [payload["video"]]
            if not await upload.count():
                return finish({"ok": False, "error": "media upload input not found", "url": page.url})
            await browser_action(upload.set_input_files, files)
            await page.locator(", ".join(sel.TITLE_INPUT_SELECTORS)).and_(page.locator(":visible")).first.wait_for()
            await page.wait_for_timeout(8000)
            await stop_on_platform_risk(page)
            if not await _fill_first(page, sel.TITLE_INPUT_SELECTORS, title_text):
                return finish({"ok": False, "error": "title field not found; nothing was published"})
            desc_text = " ".join([payload["description"], *(f"#{tag}" for tag in payload["tags"])]).strip()
            if payload["description"] and not await _fill_first(page, sel.DESC_INPUT_SELECTORS, payload["description"]):
                return finish({"ok": False, "error": "description field not found; nothing was published"})
            # Each #tag must be confirmed via its suggestion entry or
            # only the first becomes a structured topic (2026-12-17).
            for tag in payload["tags"]:
                await stop_on_platform_risk(page)
                editor = page.locator(", ".join(sel.DESC_INPUT_SELECTORS)).and_(page.locator(":visible")).first
                try:
                    selected_topics.append(await _insert_topic(page, editor, tag))
                    await _check_topic_layout(editor, payload["description"], selected_topics)
                except (Error, SafetyError) as exc:
                    log.warning("Topic %s could not be confirmed: %s", tag, exc)
                    shot = _screenshot(page, "topic-not-applied")
                    await page.screenshot(path=str(shot))
                    return finish({"ok": False, "error": f"Topic {tag} could not be confirmed",
                                   "screenshot": str(shot)})
                await page.keyboard.press("Escape")
                neutral = page.get_by_text("基础信息", exact=True).first
                if await neutral.count():
                    await neutral.click()
                await page.wait_for_timeout(400)
            cover_path = payload.get("cover") if kind == "video" else None
            await stop_on_platform_risk(page)
            if kind == "image_text":
                cover_result = {"ok_to_publish": True, "detail": "using platform default image cover"}
            elif cover_path and not await maybe_open_cover_editor(page, cover_path, video=True):
                # Explicit cover was never fed into the cover editor.
                # Abort with a clear error; do not silently publish with
                # the default cover.
                shot = _screenshot(page, "cover-not-applied")
                await page.screenshot(path=str(shot))
                return finish({
                    "ok": False,
                    "error": (
                        "explicit cover could not be applied: cover editor "
                        "did not open or accept the file; nothing was published"
                    ),
                    "screenshot": str(shot),
                })
            else:
                cover_result = await handle_cover_dialog(
                    page, cover_path, CONFIG, explicit_cover=bool(cover_path)
                )
        await stop_on_platform_risk(page)
        if not cover_result["ok_to_publish"]:
            shot = _screenshot(page, "cover-failed")
            await page.screenshot(path=str(shot))
            return finish({
                "ok": False,
                "error": f"cover handling stopped publish: {cover_result['detail']}",
                "screenshot": str(shot),
            })
        option = None
        settings = None
        visibility_label = VISIBILITY_LABELS.get(payload.get("visibility"))
        if kind != "article":
            try:
                settings = await apply_publish_settings(page, payload)
            except (Error, SafetyError) as exc:
                shot = _screenshot(page, "publish-settings")
                await page.screenshot(path=str(shot))
                return finish({"ok": False, "error": str(exc), "screenshot": str(shot)})
        elif visibility_label:
            option = page.locator("label").filter(has_text=re.compile(rf"^\s*{visibility_label}\s*$")).first
            if not await option.is_visible():
                return finish({"ok": False, "error": f"visibility option {visibility_label} not found; nothing was published"})
            if await option.get_attribute("data-checked") != "true":
                await option.scroll_into_view_if_needed(timeout=8000)
                await human_click(page, option)

        # Select exactly one visible submit button. A click error is ambiguous,
        # so inspect the result instead of trying a second button.
        for text in sel.PUBLISH_BUTTON_TEXTS:
            candidates = page.get_by_role("button", name=text, exact=True).and_(page.locator(":visible"))
            count = await candidates.count()
            if not count:
                continue
            if count != 1:
                return finish({"ok": False, "error": "publish button is ambiguous; nothing was submitted"})
            button = candidates.first
            # Video upload/transcode can keep publish disabled well past
            # form render (probe 2026-12-17: form 5s, enabled 9.5s for a
            # tiny file). Poll instead of clicking a disabled button.
            media_mb = sum(
                pathlib.Path(f).stat().st_size for f in
                ([payload["video"]] if kind == "video" else payload.get("images", []))
                if pathlib.Path(f).exists()
            ) / 1e6
            # Slow networks: budget ~20s per MB, floor 2min, cap 15min.
            enabled_budget = int(min(900, max(120, media_mb * 20)))
            for _ in range(enabled_budget // 2):
                await stop_on_platform_risk(page)
                if await button.is_enabled():
                    break
                await page.wait_for_timeout(2000)
            else:
                return finish({"ok": False, "error": "publish button stayed disabled (upload not finished?); nothing was published"})
            # No bring_to_front here: routine publishing must not
            # steal OS focus. Only verification surfaces the window.
            attempt = await PublishAttempt.create(page, title_text, desc_text)
            attempt.publish_at = payload.get("publish_at")
            if option is not None and await option.get_attribute("data-checked") != "true":
                return finish({"ok": False, "error": f"visibility {visibility_label} could not be verified; nothing was published"})
            if settings is not None:
                try:
                    await settings.verify()
                except (Error, SafetyError) as exc:
                    return finish({"ok": False, "error": str(exc)})
            if editor is not None:
                try:
                    await _check_topic_layout(editor, payload["description"], selected_topics)
                except (Error, SafetyError) as exc:
                    log.warning("Topic layout could not be confirmed before publish: %s", exc)
                    shot = _screenshot(page, "topic-layout-invalid")
                    await page.screenshot(path=str(shot))
                    return finish({"ok": False, "error": "Topics are not grouped after the description", "screenshot": str(shot)})
            try:
                position = await _ready_publish_button(button)
            except (Error, SafetyError) as exc:
                log.info("Publish button could not be reached: %s", exc)
                shot = _screenshot(page, "publish-button-blocked")
                await page.screenshot(path=str(shot))
                return finish({"ok": False, "error": "publish button is blocked; nothing was submitted",
                               "screenshot": str(shot)})
            await stop_on_platform_risk(page)
            _pending_publish = attempt
            try:
                await browser_action(button.click, position=position, timeout=10000)
                await page.wait_for_timeout(3000)
            except Error as exc:
                log.info("Publish click or resulting navigation could not be confirmed: %s", exc)
            # A slow confirmation remains available through check_publish_status.
            # Returning its ID promptly avoids an MCP host timing out mid-submit.
            result = await _publish_status(attempt)
            return finish({**result, "filled_description": True})
        shot = _screenshot(page, "publish-btn")
        await page.screenshot(path=str(shot))
        return finish({
            "ok": False,
            "error": "publish button not found; form was filled but NOT submitted",
            "screenshot": str(shot),
        })
    except PlatformStop as exc:
        keep_page = exc.risk["risk_code"] == "verification_required" and not CONFIG.headless
        if keep_page and not page.is_closed():
            try:
                await bring_page_to_front(page, "manual pre-submit verification")
            except Error:
                pass
        return finish({"ok": False, "status": exc.risk["risk_code"], "risk": exc.risk,
                       "browser_open": keep_page and not page.is_closed(), "submitted": False})
    except Error as exc:
        log.info("Publication browser action failed: %s", exc)
        if risk := await visible_platform_risk(page):
            return finish({"ok": False, "status": risk["risk_code"], "risk": risk})
        return finish({"ok": False, "error": "could not finish the publication form", "url": page.url})
    finally:
        if not keep_page and (_pending_publish is None or _pending_publish.page is not page) and not page.is_closed():
            await page.close()


async def _ready_publish_button(button: Locator) -> dict:
    # In a narrow window the sidebar can clip the button's center.
    # Pick a point actually owned by the button and use normal hit testing.
    position = await button.evaluate("""el => {
        el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
        const rect = el.getBoundingClientRect();
        const y = rect.height / 2;
        for (const fraction of [0.5, 0.75, 0.9, 0.25, 0.1]) {
            const x = rect.width * fraction;
            if (el.contains(document.elementFromPoint(rect.left + x, rect.top + y))) {
                return {x: x - el.clientLeft, y: y - el.clientTop};
            }
        }
        return null;
    }""")
    if position is None:
        raise SafetyError("The entire publish button is obstructed")
    await button.click(position=position, trial=True, timeout=5000)
    return position


async def _clear_pending(attempt: PublishAttempt) -> None:
    """Drop the pending submission and close its page. Lock must be held."""
    global _pending_publish
    if _pending_publish is attempt:
        _pending_publish = None
    if not attempt.page.is_closed():
        try:
            await attempt.page.close()
        except Error:
            pass


async def _expire_pending_if_needed() -> dict | None:
    """Clear a pending submission older than the TTL. Lock must be held.

    Returns an explanatory result dict when one was expired, else None.
    Expiry only unblocks future publishes; it does NOT prove the
    submission failed, so the message warns about duplicate risk.
    """
    attempt = _pending_publish
    if attempt is None or attempt.age_seconds() < PENDING_PUBLISH_TTL_SECONDS:
        return None
    await _clear_pending(attempt)
    log.warning(
        "pending publish %s expired after %.0fs and was cleared",
        attempt.publish_id, attempt.age_seconds(),
    )
    return {
        "ok": False,
        "status": "pending_expired",
        "publish_id": attempt.publish_id,
        "title": attempt.title,
        "submitted_at": attempt.submitted_at,
        "message": (
            "The earlier submission stayed unconfirmed past the "
            f"{PENDING_PUBLISH_TTL_SECONDS // 60}-minute pending TTL and was "
            "cleared so publishing is no longer blocked. It may still have "
            "been published: check content management for this title before "
            "submitting anything similar, to avoid a duplicate post."
        ),
    }


async def _publish_status(attempt: PublishAttempt) -> dict:
    global _pending_publish
    result = await attempt.status()
    if attempt.publish_at is not None:
        result["publish_at"] = attempt.publish_at
        if result["ok"] and result["status"] == "published":
            result.update(status="scheduled", publish_status="scheduled")
    if result["status"] in {"verification_required", "unconfirmed"} and not CONFIG.headless:
        if not attempt.page.is_closed():
            try:
                if result["status"] == "verification_required":
                    await bring_page_to_front(attempt.page, "manual verification")
                remaining = max(
                    0, int(PENDING_PUBLISH_TTL_SECONDS - attempt.age_seconds())
                )
                return {
                    **result,
                    "browser_open": True,
                    "pending_expires_in_seconds": remaining,
                    "hint": (
                        "Resolve verification, then re-check. If this stays "
                        "unconfirmed, it auto-clears at the pending TTL, or "
                        "call check_publish_status(publish_id, force_clear=True) "
                        "after verifying in content management."
                    ),
                }
            except Error:
                if not attempt.page.is_closed():
                    raise
    if not attempt.page.is_closed():
        await attempt.page.close()
    _pending_publish = None
    result.pop("publish_id", None)
    return result


async def check_publish_status(publish_id: str | None = None, force_clear: bool = False,
                               title: str | None = None) -> dict:
    """Check the existing submission after the user completes verification. Never resubmits.

    Pass ``title`` instead of ``publish_id`` to read a uniquely matching work
    from Creator Center, including works published by a previous session.
    With ``force_clear=True`` the pending submission is abandoned instead
    of checked: its page is closed and later publishes are unblocked.
    WARNING: force-clearing does not undo anything — the submission may
    already have been published. Only force-clear after checking content
    management yourself, and do not blindly resubmit the same post.
    """
    async with _publish_lock:
        if title is not None:
            title = title.strip()
            if not title or publish_id is not None or force_clear:
                return {"ok": False, "status": "invalid_lookup",
                        "error": "Title lookup requires a title by itself; omit publish_id and force_clear."}
            match = await management_status(title, report_risk=True)
            if match is None:
                return {"ok": False, "status": "unknown_risk", "title": title,
                        "risk": risk_unknown("Could not read Creator Center work management.")}
            if "risk" in match:
                return {"ok": False, "status": match["risk"]["risk_code"],
                        "title": title, "risk": match["risk"]}
            if match["count"] != 1:
                return {"ok": False, "status": "ambiguous_title" if match["count"] else "not_found",
                        "title": title, "matches": match["count"], "risk": risk_none()}
            if match.get("work_status") is None:
                return {"ok": False, "status": "unknown_risk", "title": title,
                        "risk": risk_unknown("Creator Center did not return the work's full status.")}
            status = match["work_status"]
            return {"ok": True, "status": status["publish_status"], "title": title,
                    **status, "risk": risk_none()}
        if not publish_id:
            return {"ok": False, "status": "invalid_lookup", "error": "Pass publish_id or title."}
        expired = await _expire_pending_if_needed()
        if expired is not None and expired["publish_id"] == publish_id:
            return expired
        if _pending_publish is None or _pending_publish.publish_id != publish_id:
            return {"ok": False, "status": "no_pending_publish",
                    "message": "No matching submission in this server process. Check content management before resubmitting."}
        if force_clear:
            attempt = _pending_publish
            await _clear_pending(attempt)
            log.warning("pending publish %s force-cleared by caller", publish_id)
            append_operation("clear_pending_publish", {"target_id": publish_id, "summary": attempt.title[:180]},
                             {"ok": True, "status": "force_cleared"})
            return {
                "ok": False,
                "status": "force_cleared",
                "publish_id": publish_id,
                "title": attempt.title,
                "submitted_at": attempt.submitted_at,
                "message": (
                    "Pending submission abandoned and publishing unblocked. "
                    "WARNING: it may already have been published — verify in "
                    "content management before submitting anything similar, "
                    "to avoid a duplicate post."
                ),
            }
        return await _publish_status(_pending_publish)


@audit_write("publish")
async def confirm_publish(confirm_token: str) -> dict:
    """Publish a reviewed image-text post, video, or article using its one-time token.

    The token determines the content type and all publish settings. If a
    publish_id is returned for an unresolved submission, check its status.
    """
    async with _publish_lock:
        expired = await _expire_pending_if_needed()
        if expired is not None:
            # Do not consume the token: report the expiry first so the
            # caller can verify in content management, then confirm again.
            return {**expired, "status": "previous_submission_expired",
                    "previous": expired}
        if _pending_publish is not None:
            existing = await _publish_status(_pending_publish)
            return {"ok": False, "status": "previous_submission", "previous": existing,
                    "message": "An earlier submission was checked. Review its result before confirming a new post."}
        kind, payload = CONFIRM_STORE.consume_one_of(confirm_token, PUBLISH_KINDS)
        summary = f"[{payload.get('visibility', '')}] {payload.get('title', '')} {payload.get('description') or payload.get('body') or ''}"
        describe_operation(summary=summary, kind=kind)
        return await _do_publish(payload, kind)
