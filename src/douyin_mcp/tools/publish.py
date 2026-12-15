"""Two-step publishing: prepare (validate + preview + token) -> confirm.

confirm_* is the only code path that touches the creator-center upload
page, and it requires the single-use token issued by prepare_*.
"""
from __future__ import annotations

import logging
import time

from .. import selectors as sel
from ..browser import BROWSER, goto
from ..config import CONFIG
from ..safety import CONFIRM_STORE, SafetyError, resolve_media_file
from .cover import (
    CoverResponseCapture,
    handle_cover_dialog,
    maybe_open_cover_editor,
    validate_cover_image,
)

log = logging.getLogger(__name__)

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_EXTS = {".mp4", ".mov", ".webm"}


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


def _prepare_cover(cover: str | None, implicit_candidate: str | None) -> tuple[str | None, dict | None]:
    """Validate the cover at prepare time.

    An explicit cover with an unsupported format (e.g. webp) is a hard
    error here, not a mysterious upload failure later. Without an explicit
    cover, the first image is the likely cover candidate: validate it and
    surface warnings (not hard errors) in the preview.
    """
    if cover:
        resolved = resolve_media_file(CONFIG.media_dir, cover)
        check = validate_cover_image(resolved)
        if not check["ok"]:
            raise SafetyError("; ".join(check["errors"]))
        return str(resolved), check
    if implicit_candidate:
        return None, validate_cover_image(implicit_candidate)
    return None, None


async def prepare_publish_image_text(
    title: str,
    images: list[str],
    description: str = "",
    tags: list[str] | None = None,
    cover: str | None = None,
    visibility: str = "default",
) -> dict:
    """Validate an image-text post and return a preview + confirm token.

    Does NOT publish anything. Review the preview, then call
    confirm_publish_image_text with the token within 10 minutes.
    Optional ``cover`` is a media-dir-relative cover image (jpg/png).
    ``visibility`` is "default" (page default) or "private" (仅自己可见).
    """
    if visibility not in {"default", "private"}:
        raise SafetyError("visibility must be 'default' or 'private'")
    files = _validate_files(images, IMAGE_EXTS, "image")
    cover_path, cover_check = _prepare_cover(cover, files[0])
    payload = {
        "title": title.strip(),
        "description": description.strip(),
        "tags": tags or [],
        "images": files,
        "cover": cover_path,
        "visibility": visibility,
    }
    if not payload["title"]:
        raise SafetyError("title must not be empty")
    token = CONFIRM_STORE.prepare("image_text", payload)
    return {
        "preview": payload,
        "cover_check": cover_check,
        "confirm_token": token,
        "expires_in_seconds": CONFIRM_STORE.ttl,
        "next_step": "Review, then call confirm_publish_image_text(confirm_token).",
    }


async def prepare_publish_video(
    title: str,
    video: str,
    description: str = "",
    tags: list[str] | None = None,
    cover: str | None = None,
) -> dict:
    """Validate a video post and return a preview + confirm token.

    Optional ``cover`` is a media-dir-relative cover image (jpg/png).
    """
    files = _validate_files([video], VIDEO_EXTS, "video")
    cover_path, cover_check = _prepare_cover(cover, None)
    payload = {
        "title": title.strip(),
        "description": description.strip(),
        "tags": tags or [],
        "video": files[0],
        "cover": cover_path,
    }
    if not payload["title"]:
        raise SafetyError("title must not be empty")
    token = CONFIRM_STORE.prepare("video", payload)
    return {
        "preview": payload,
        "cover_check": cover_check,
        "confirm_token": token,
        "expires_in_seconds": CONFIRM_STORE.ttl,
        "next_step": "Review, then call confirm_publish_video(confirm_token).",
    }


async def _fill_first(page, selectors: list[str], text: str) -> bool:
    for selector in selectors:
        try:
            el = page.locator(selector).first
            if await el.count() > 0 and await el.is_visible():
                await el.click()
                await el.fill(text)
                return True
        except Exception:
            continue
    return False


def _screenshot(page, name: str):
    CONFIG.ensure_dirs()
    return CONFIG.screenshot_dir / f"{name}-{int(time.time())}.png"


async def _do_publish(payload: dict, files: list[str], image_text: bool = False) -> dict:
    page = await BROWSER.new_page()
    # Capture cover-upload responses from the start: HTTP 200 with a
    # business error code in the body is exactly how cover failures hide.
    capture = CoverResponseCapture()
    capture.attach(page)
    cover_result: dict | None = None

    def finish(result: dict) -> dict:
        result["cover"] = {"dialog": cover_result, "responses": capture.summary()}
        if capture.failures:
            result["cover_warning"] = (
                "cover request(s) returned business errors; see "
                "cover.responses.failures[].body_excerpt"
            )
        return result

    try:
        await goto(page, sel.CREATOR_UPLOAD)
        await page.wait_for_timeout(3000)
        if any(k in page.url for k in ("login", "passport")):
            return finish({
                "ok": False,
                "error": "not logged in on creator surface; run get_login_qrcode first",
                "url": page.url,
            })
        if image_text:
            await page.get_by_text("发布图文", exact=True).first.click()
            upload = page.locator("input[type='file'][accept*='image']").first
        else:
            upload = page.locator(sel.UPLOAD_INPUT_SELECTOR).first
        if await upload.count() == 0:
            shot = _screenshot(page, "upload")
            await page.screenshot(path=str(shot))
            return finish({
                "ok": False,
                "error": "upload input not found (layout changed?)",
                "url": page.url,
                "screenshot": str(shot),
            })
        await upload.set_input_files(files)
        # Wait for upload/processing UI to settle; large videos take a while.
        await page.wait_for_timeout(8000)
        title_text = payload["title"]
        desc_text = payload["description"]
        if payload["tags"]:
            desc_text = (desc_text + " " + " ".join(f"#{t}" for t in payload["tags"])).strip()
        filled_title = await _fill_first(page, sel.TITLE_INPUT_SELECTORS, title_text)
        filled_desc = True
        if desc_text:
            filled_desc = await _fill_first(page, sel.DESC_INPUT_SELECTORS, desc_text)
        if not filled_title:
            shot = _screenshot(page, "publish-form")
            await page.screenshot(path=str(shot))
            return finish({
                "ok": False,
                "error": "title field not found; nothing was published",
                "screenshot": str(shot),
            })
        if not filled_desc:
            return finish({"ok": False, "error": "description field not found; nothing was published"})
        if payload.get("visibility") == "private":
            option = page.locator("label").filter(has_text="仅自己可见").first
            if await option.count() == 0 or not await option.is_visible():
                return finish({"ok": False, "error": "private visibility option not found; nothing was published"})
            await option.click()
            if await option.get_attribute("data-checked") != "true":
                return finish({"ok": False, "error": "private visibility could not be verified; nothing was published"})
        # Cover handling before publishing: an explicit cover gets fed to
        # the editor if an entry exists; an auto-opened dialog (the
        # "封面上传失败" case) is waited on / retried once / closed or
        # aborted per DOUYIN_COVER_POLICY. Never loops forever.
        cover_path = payload.get("cover")
        if cover_path:
            await maybe_open_cover_editor(page, cover_path)
        cover_result = await handle_cover_dialog(page, cover_path, CONFIG)
        if not cover_result["ok_to_publish"]:
            shot = _screenshot(page, "cover-failed")
            await page.screenshot(path=str(shot))
            return finish({
                "ok": False,
                "error": f"cover handling stopped publish: {cover_result['detail']}",
                "screenshot": str(shot),
            })
        # Click publish. Schedule keeps page defaults in v1.
        for text in sel.PUBLISH_BUTTON_TEXTS:
            btn = page.get_by_role("button", name=text, exact=True).first
            try:
                if await btn.count() > 0 and await btn.is_visible():
                    await btn.click()
                    await page.wait_for_timeout(5000)
                    return finish({
                        "ok": True,
                        "message": "publish clicked; verify in creator center / app",
                        "url": page.url,
                        "filled_description": filled_desc,
                    })
            except Exception:
                continue
        shot = _screenshot(page, "publish-btn")
        await page.screenshot(path=str(shot))
        return finish({
            "ok": False,
            "error": "publish button not found; form was filled but NOT submitted",
            "screenshot": str(shot),
        })
    finally:
        await page.close()


async def confirm_publish_image_text(confirm_token: str) -> dict:
    """Actually publish the prepared image-text post. Requires the token."""
    payload = CONFIRM_STORE.consume(confirm_token, "image_text")
    return await _do_publish(payload, payload["images"], image_text=True)


async def confirm_publish_video(confirm_token: str) -> dict:
    """Actually publish the prepared video post. Requires the token."""
    payload = CONFIRM_STORE.consume(confirm_token, "video")
    return await _do_publish(payload, [payload["video"]])
