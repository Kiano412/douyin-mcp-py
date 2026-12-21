"""Record the audio of one authorized Douyin work in the signed-in browser."""
from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import os
import re
import shutil
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from playwright.async_api import Error, TimeoutError as PlaywrightTimeout

from ..browser import BROWSER, bring_page_to_front, browser_action
from ..config import CONFIG
from ..safety import OPERATION_LOCK
from .risk import risk_none, risk_unknown, risk_verification

log = logging.getLogger(__name__)
EXTENSION = Path(__file__).resolve().parents[1] / "tab_capture"
MAX_VIDEO_SECONDS = 900
CANONICAL_HOST = "www.douyin.com"
VIDEO_PATH = re.compile(r"/video/([0-9]{1,22})/?")
SHORT_PATH = re.compile(r"/[A-Za-z0-9_-]{1,64}/?")
VERIFY_TEXT = re.compile(r"点击两个形状相同的物体|拖动滑块|接收短信验证码|使用原设备扫码|为确保是本人操作|请完成安全验证|本人验证|人机验证|请完成验证")
RISK_TEXT = re.compile(r"账号异常|访问过于频繁|操作过于频繁|请求过于频繁")
LOGIN_TEXT = re.compile(r"登录后即可观看|登录后观看视频|登录后继续观看|请先登录后观看")

SELECT_PLAYER = """() => {
    const candidates = Array.from(document.querySelectorAll('video')).map(video => {
        const box = video.getBoundingClientRect();
        const css = getComputedStyle(video);
        const area = Math.max(0, Math.min(box.right, innerWidth) - Math.max(0, box.left)) *
                     Math.max(0, Math.min(box.bottom, innerHeight) - Math.max(0, box.top));
        return {video, area: css.visibility === 'visible' && css.display !== 'none' ? area : 0};
    }).filter(({video, area}) => area >= 6400 && video.readyState >= 1)
      .sort((left, right) => right.area - left.area);
    if (!candidates.length || candidates[1]?.area === candidates[0].area) return null;
    return candidates[0].video;
}"""

MONITOR_PLAYER = """video => {
    const source = video.currentSrc;
    let ended = false;
    video.addEventListener('ended', () => { ended = true; }, {once: true});
    return () => ({current: video.currentTime, duration: video.duration,
        ended: ended || video.ended, error: Boolean(video.error),
        samePlayer: video.isConnected && source === video.currentSrc,
        otherAudio: Array.from(document.querySelectorAll('video, audio')).some(other =>
            other !== video && !other.paused && !other.muted && other.volume > 0 && other.readyState >= 2)});
}"""


class CaptureError(RuntimeError):
    def __init__(self, code: str, message: str, risk: dict | None = None):
        super().__init__(message)
        self.code = code
        self.risk = risk
        self.screenshot: str | None = None
        self.browser_open = False


def _target(url: str) -> tuple[str, str | None]:
    try:
        parsed = urlsplit(url.strip())
        host = parsed.netloc.lower()
    except ValueError as exc:
        raise CaptureError("invalid_url", "Provide a Douyin HTTPS video link.") from exc
    if parsed.scheme == "https":
        if host in {CANONICAL_HOST, "douyin.com", "m.douyin.com", "www.iesdouyin.com"}:
            if host == "www.iesdouyin.com":
                match = re.fullmatch(r"/share/video/([0-9]{1,22})/?", parsed.path)
            else:
                match = VIDEO_PATH.fullmatch(parsed.path)
            if match:
                work_id = match[1]
                return f"https://{CANONICAL_HOST}/video/{work_id}", work_id
        if host == "v.douyin.com" and SHORT_PATH.fullmatch(parsed.path):
            return f"https://v.douyin.com{parsed.path}", None
    raise CaptureError("invalid_url", "Provide a Douyin HTTPS video or video share link.")


async def _resolve_short_link(context, url: str) -> tuple[str, str]:
    for _ in range(4):
        response = await context.request.get(url, max_redirects=0, timeout=5000)
        try:
            if response.status in {403, 429}:
                message = f"Douyin rejected the share-link request (HTTP {response.status})."
                raise CaptureError("unknown_risk", message, risk_unknown(message))
            location = response.headers.get("location") if response.status in {301, 302, 303, 307, 308} else None
        finally:
            await response.dispose()
        if not location:
            break
        url, work_id = _target(urljoin(url, location))
        if work_id:
            return url, work_id
    raise CaptureError("invalid_url", "The share link did not resolve to a Douyin video.")


async def _visible_message(page, pattern: re.Pattern) -> str | None:
    for frame in page.frames:
        try:
            matches = frame.get_by_text(pattern).and_(frame.locator(":visible"))
            if await matches.count():
                return (await matches.first.inner_text(timeout=750))[:250]
        except Error:
            continue
    return None


async def _watch_risk(page) -> CaptureError:
    while not page.is_closed():
        if message := await _visible_message(page, VERIFY_TEXT):
            return CaptureError("verification_required", message, risk_verification(message))
        if message := await _visible_message(page, RISK_TEXT):
            return CaptureError("unknown_risk", message, risk_unknown(message))
        await asyncio.sleep(.35)
    return CaptureError("playback_failed", "The video tab was closed.")


def _check_target(page_url: str, work_id: str) -> None:
    try:
        _, actual = _target(page_url)
    except CaptureError:
        actual = None
    if actual != work_id or urlsplit(page_url).netloc.lower() != CANONICAL_HOST:
        raise CaptureError("wrong_work", "The player left the requested work.")


async def _find_player(page, url: str, work_id: str):
    response = await browser_action(page.goto, url, wait_until="domcontentloaded", timeout=20_000)
    if response and response.status in {403, 429}:
        message = f"Douyin rejected the video request (HTTP {response.status})."
        raise CaptureError("unknown_risk", message, risk_unknown(message))
    if response and response.status >= 400:
        raise CaptureError("playback_failed", f"The video page returned HTTP {response.status}.")
    if urlsplit(page.url).path.startswith("/login"):
        raise CaptureError("login_required", "Log into the Douyin web player before recording this work.")
    _check_target(page.url, work_id)
    try:
        player = (await page.wait_for_function(SELECT_PLAYER, timeout=15_000)).as_element()
    except PlaywrightTimeout as exc:
        if await _visible_message(page, LOGIN_TEXT):
            raise CaptureError("login_required", "Log into the Douyin web player before recording this work.") from exc
        raise CaptureError("playback_failed", "Could not locate a visible, playable video for this work.") from exc
    if player is None:
        raise CaptureError("playback_failed", "The video player was unavailable.")
    duration = await player.evaluate("video => Number.isFinite(video.duration) ? video.duration : null")
    if duration is None or not 0 < duration <= MAX_VIDEO_SECONDS:
        raise CaptureError("unsupported_duration", f"A finite video of up to {MAX_VIDEO_SECONDS} seconds is required.")
    await player.evaluate("""video => {
        video.pause();
        video.currentTime = 0;
        video.muted = false;
        if (video.volume === 0) video.volume = 1;
        video.playbackRate = 1;
    }""")
    await page.wait_for_function("video => video.isConnected && video.paused && !video.seeking && video.currentTime < .15",
                                 arg=player, timeout=5000)
    return player, duration


def _at_end(state: dict, peak: float, duration: float) -> bool:
    near_end = peak >= duration - min(.60, duration * .12)
    return near_end and (state["ended"] or state["current"] < min(.6, duration * .20))


async def _play_to_end(page, player, work_id: str, duration: float) -> None:
    monitor = await player.evaluate_handle(MONITOR_PLAYER)
    await player.evaluate("video => video.play()")
    began = last_movement = time.monotonic()
    previous = peak = 0.0
    while time.monotonic() - began < duration + 20:
        _check_target(page.url, work_id)
        state = await monitor.evaluate("read => read()")
        if not state["samePlayer"] or state["error"]:
            raise CaptureError("playback_failed", "The player stopped or changed before the end of the work.")
        if state["otherAudio"]:
            raise CaptureError("playback_failed", "A second media player was playing in the target tab.")
        current = state["current"]
        peak = max(peak, current)
        if _at_end(state, peak, duration):
            await player.evaluate("video => video.pause()")
            return
        if abs(current - previous) > .02:
            last_movement = time.monotonic()
        if time.monotonic() - last_movement > 8:
            raise CaptureError("playback_failed", "Video playback stopped advancing.")
        previous = current
        await asyncio.sleep(.12)
    raise CaptureError("capture_timeout", "The video did not finish in time.")


async def _trigger(cdp, page, extension_id: str) -> None:
    targets = (await cdp.send("Target.getTargets", {"filter": [{"type": "tab"}]}))["targetInfos"]
    matching = [item["targetId"] for item in targets if item["url"] == page.url]
    if len(matching) == 1:
        target_id = matching[0]
    else:
        tab = await page.context.new_cdp_session(page)
        try:
            target_id = (await tab.send("Target.getTargetInfo"))["targetInfo"]["targetId"]
        finally:
            await tab.detach()
    await cdp.send("Extensions.triggerAction", {"id": extension_id, "targetId": target_id})


async def _record(page, url: str, work_id: str) -> tuple[bytes, float]:
    player, duration = await _find_player(page, url, work_id)
    browser = page.context.browser
    if browser is None:
        raise CaptureError("browser_unsupported", "The browser does not expose the local extension interface.")
    cdp = await browser.new_browser_cdp_session()
    extension_id = worker = None
    extension_files = tempfile.TemporaryDirectory(prefix="douyin-tab-capture-")
    try:
        shutil.copytree(EXTENSION, extension_files.name, dirs_exist_ok=True)
        try:
            extension_id = (await cdp.send("Extensions.loadUnpacked", {"path": extension_files.name}))["id"]
        except Error as exc:
            log.info("Could not load the packaged audio extension: %s", exc)
            raise CaptureError("browser_unsupported", "Update the managed Chromium browser to use tab audio capture.") from exc
        worker_url = f"chrome-extension://{extension_id}/worker.js"
        worker = next((item for item in page.context.service_workers if item.url == worker_url), None)
        if worker is None:
            try:
                worker = await page.context.wait_for_event("serviceworker", predicate=lambda item: item.url == worker_url,
                                                           timeout=8000)
            except PlaywrightTimeout as exc:
                raise CaptureError("browser_unsupported", "Chromium did not start the tab capture extension.") from exc
        _check_target(page.url, work_id)
        await worker.evaluate("id => recorder.arm(id)", work_id)
        await _trigger(cdp, page, extension_id)
        async with asyncio.timeout(10):
            while True:
                state = await worker.evaluate("recorder.status()")
                if state["phase"] == "recording":
                    break
                if state["phase"] == "error":
                    log.info("Tab audio extension reported: %s", state.get("error"))
                    raise CaptureError("capture_failed", "Chrome could not start recording this tab.")
                await asyncio.sleep(.12)
        if await player.evaluate("video => video.currentTime >= .15 || !video.paused"):
            raise CaptureError("playback_failed", "The video resumed before recording was ready.")
        await _play_to_end(page, player, work_id, duration)
        return base64.b64decode(await worker.evaluate("recorder.stop()"), validate=True), duration
    finally:
        if worker is not None:
            with suppress(Error, TimeoutError):
                await asyncio.wait_for(worker.evaluate("recorder.close()"), 3)
        if extension_id is not None:
            with suppress(Error, TimeoutError):
                await asyncio.wait_for(cdp.send("Extensions.uninstall", {"id": extension_id}), 3)
        with suppress(Error):
            await cdp.detach()
        extension_files.cleanup()


async def _record_checked(url: str, work_id: str) -> tuple[bytes, float]:
    page = await BROWSER.new_page()
    record = asyncio.create_task(_record(page, url, work_id))
    guard = asyncio.create_task(_watch_risk(page))
    verification = None
    try:
        completed, _ = await asyncio.wait((record, guard), return_when=asyncio.FIRST_COMPLETED)
        if guard in completed:
            record.cancel()
            raise guard.result()
        return record.result()
    except CaptureError as failure:
        if failure.code == "verification_required":
            verification = failure
        if failure.risk and not page.is_closed():
            screenshot = CONFIG.screenshot_dir / f"audio-verification-{work_id}-{time.time_ns()}.png"
            with suppress(Error, OSError):
                await page.screenshot(path=str(screenshot), timeout=3000)
                failure.screenshot = str(screenshot)
        raise
    finally:
        for task in (record, guard):
            if not task.done() and not task.cancelling():
                task.cancel()
        await asyncio.gather(record, guard, return_exceptions=True)
        if not page.is_closed():
            if verification is not None:
                with suppress(Error):
                    await bring_page_to_front(page, "manual recording verification")
                verification.browser_open = not page.is_closed()
            else:
                with suppress(Error):
                    await page.close()


async def _decoded_audio(path: Path, ffmpeg: str) -> tuple[float, bool]:
    process = await asyncio.create_subprocess_exec(
        ffmpeg, "-nostdin", "-v", "error", "-i", str(path), "-map", "0:a:0", "-ac", "2", "-ar", "16000",
        "-f", "s16le", "pipe:1", stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        pcm, errors = await asyncio.wait_for(process.communicate(), 90)
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()
    if process.returncode:
        if b"matches no streams" in errors:
            return 0.0, False
        raise CaptureError("invalid_audio", "FFmpeg could not decode the recording.")
    return round(len(pcm) / 64000, 3), bool(pcm and any(pcm))


async def _save_checked(work_id: str, blob: bytes, expected: float, ffmpeg: str) -> tuple[Path | None, float]:
    directory = CONFIG.audio_dir.resolve()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=directory, suffix=".webm", delete=False) as file:
        temporary = Path(file.name)
    try:
        temporary.write_bytes(blob)
        duration, signal = await _decoded_audio(temporary, ffmpeg)
        if not signal:
            return None, duration
        if not expected - .4 <= duration <= expected + 2.5:
            raise CaptureError("incomplete_audio", "The recording length does not match one playback of the video.")
        path = directory / f"{work_id}.webm"
        temporary.replace(path)
        return path, duration
    finally:
        temporary.unlink(missing_ok=True)


async def capture_video_audio(video_url: str) -> dict:
    """Record one specific Douyin video that the user owns or explicitly authorized.

    Pass a direct Douyin video URL or a Douyin video share URL. This uses
    the signed-in local browser and its tab audio recording permission.
    Call only with the user's authorization for that link. On success,
    pass the returned audio_path to transcribe_media if the user wants text.
    """
    result = {"ok": False, "work_id": None, "audio_path": None, "duration": None, "has_audio": False,
              "error_code": None, "risk": risk_none()}
    try:
        url, work_id = _target(video_url)
        result["work_id"] = work_id
        if not CONFIG.audio_capture or CONFIG.headless:
            raise CaptureError("browser_unsupported", "Audio capture requires an enabled, headed Chromium browser.")
        search_path = os.pathsep.join((str(Path(sys.executable).parent), os.environ.get("PATH", "")))
        if not (ffmpeg := shutil.which("ffmpeg", path=search_path)):
            raise CaptureError("ffmpeg_missing", "Install FFmpeg and add it to PATH to validate the recorded audio.")
        async with OPERATION_LOCK, asyncio.timeout(MAX_VIDEO_SECONDS + 110):
            if work_id is None:
                url, work_id = await _resolve_short_link(await BROWSER.context(), url)
                result["work_id"] = work_id
            blob, expected = await _record_checked(url, work_id)
            path, duration = await _save_checked(work_id, blob, expected, ffmpeg)
            if path is None:
                return {**result, "duration": duration, "error_code": "no_audio",
                        "error": "The recording contained no decoded audio signal."}
            return {**result, "ok": True, "audio_path": str(path), "duration": duration, "has_audio": True}
    except CaptureError as exc:
        result.update(error_code=exc.code, error=str(exc), risk=exc.risk or result["risk"])
        if exc.code == "verification_required":
            result.update(status=exc.code, browser_open=exc.browser_open)
        if exc.screenshot:
            result["screenshot"] = exc.screenshot
    except (PlaywrightTimeout, TimeoutError):
        result.update(error_code="capture_timeout", error="The operation timed out while capturing audio.")
    except (Error, OSError, binascii.Error) as exc:
        log.warning("Audio capture failed: %s", type(exc).__name__)
        result.update(error_code="capture_failed", error="The browser or local audio writer could not complete recording.")
    return result
