"""Video transcript extraction for content analysis.

Two sources:
- Own works: official douyin-open-cli `video text` (server-side ASR).
  Verified 2026-12-16: other people's public videos return
  err_no=28001007 "只能查自己的视频".
- Competitor/hot videos (optional): local Whisper ASR on a media file
  the user provides. Whisper is an optional dependency; without it
  this path reports how to enable it instead of failing.

Transcripts land in data/transcripts/<video_id>.md with a metadata
header, ready for AI analysis of topic/hook/structure/claims.
Analysis itself is not done here.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from opencc import OpenCC

from ..config import CONFIG
from ..safety import resolve_media_file

log = logging.getLogger(__name__)

CLI = "douyin-open-cli"


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _transcript_dir() -> Path:
    d = Path(CONFIG.media_dir).parent / "transcripts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _run_cli(args: list[str]) -> dict:
    if not shutil.which(CLI):
        return {"ok": False, "error": "douyin-open-cli not installed; "
                "install it and run `douyin-open-cli auth login` first."}
    try:
        proc = subprocess.run([CLI, *args], capture_output=True, text=True,
                              timeout=60)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "douyin-open-cli timed out"}
    try:
        return json.loads(proc.stdout)
    except ValueError:
        return {"ok": False, "error": f"unparsable CLI output: {proc.stdout[:200]}"}


def _save(video_id: str, text: str, meta: dict) -> Path:
    path = _transcript_dir() / f"{video_id}.md"
    header = "\n".join(f"{k}: {v}" for k, v in meta.items() if v is not None)
    path.write_text(f"---\n{header}\nextracted_at: {_now()}\n---\n\n{text}\n",
                    encoding="utf-8")
    return path


def _cli_data(result: dict) -> dict:
    outer = result.get("data") or {}
    if not isinstance(outer, dict):
        return {}
    nested = outer.get("data")
    return nested if isinstance(nested, dict) else outer


async def extract_transcript(video_id: str) -> dict:
    """Look up an existing transcript for an owned work via the official CLI.

    In local testing, the public video without audio and the photo work
    returned ``item_id not available``, and the private video also failed.
    A public video with speech was unavailable for the probe. Use
    ``transcribe_media`` when the original media file is available locally.
    """
    result = _run_cli(["video", "text", "--video-id", str(video_id)])
    data = _cli_data(result)
    if not result.get("ok"):
        outer = result.get("data") or {}
        if not isinstance(outer, dict):
            outer = {}
        error = data.get("err_msg") or outer.get("err_msg") or result.get("error")
        response = {"ok": False, "video_id": video_id, "error": error}
        if log_id := data.get("log_id") or outer.get("log_id") or result.get("log_id"):
            response["log_id"] = log_id
        if isinstance(error, str) and "item_id not available" in error:
            response["status"] = "unavailable"
            response["hint"] = "The creator API did not make this video's transcript available."
        return response
    text = (data.get("high_quality_text") or data.get("text") or "").strip()
    if not text:
        return {"ok": False, "video_id": video_id,
                "status": "no_transcript",
                "error": "no transcript available (no speech or not generated)"}
    path = _save(str(video_id), text, {"video_id": video_id, "source": "cli"})
    return {"ok": True, "video_id": video_id, "path": str(path),
            "chars": len(text), "text": text}


async def collect_favorites(limit: int = 20) -> dict:
    """List favorited videos (selection pool for competitor analysis)."""
    limit = max(1, min(limit, 30))
    result = _run_cli(["user", "favorites", "--count", str(limit)])
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error") or "favorites failed"}
    data = _cli_data(result)
    details = {}
    for it in data.get("Items") or []:
        info = it.get("ItemInfo") or {}
        base = info.get("BaseInfo") or {}
        stats = info.get("StatisticsInfo") or {}
        if not base.get("Id"):
            continue
        details[str(base["Id"])] = {
            "desc": base.get("Desc"),
            "like_count": stats.get("DiggCountI64"),
            "comment_count": stats.get("CommentCountI64"),
            "collect_count": stats.get("CollectCount"),
            "share_count": stats.get("ShareCountI64"),
        }
    ids = dict.fromkeys(str(work_id) for work_id in data.get("ItemIds") or [] if work_id)
    ids.update(dict.fromkeys(details))
    empty = dict.fromkeys(("desc", "like_count", "comment_count", "collect_count", "share_count"))
    videos = []
    for video_id in list(ids)[:limit]:
        fields = details.get(video_id, empty)
        missing = [key for key, value in fields.items() if value is None or value == ""]
        videos.append({"video_id": video_id, **fields, "missing_fields": missing})
    return {"ok": True, "count": len(videos), "videos": videos}


async def transcribe_media(media_file: str, model: str = "small") -> dict:
    """Transcribe a local media file with Whisper (optional dependency).

    Pass a path inside the media directory, or the absolute audio_path
    returned by capture_video_audio. Saves timestamped spoken text in
    Simplified Chinese under data/transcripts/. For recorded Douyin audio,
    returns the originating work_id and video_url alongside the text.
    """
    if importlib.util.find_spec("whisper") is None:
        return {"ok": False, "error": "Whisper not installed (optional). "
                "Enable with: pip install openai-whisper, then retry. "
                "First run downloads the model."}
    requested = Path(media_file)
    origin = {}
    if (requested.is_absolute() and requested.parent.resolve() == CONFIG.audio_dir.resolve()
            and re.fullmatch(r"[0-9]{1,22}\.webm", requested.name)):
        path = resolve_media_file(CONFIG.audio_dir, media_file)
        origin = {"work_id": requested.stem, "video_url": f"https://www.douyin.com/video/{requested.stem}"}
    else:
        path = resolve_media_file(CONFIG.media_dir, media_file)
    # Torch can block during import on Windows while MCP reads its own stdin.
    worker = Path(__file__).with_name("_whisper_worker.py")
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-X", "utf8", str(worker), str(path), model,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        output, errors = await process.communicate()
    except asyncio.CancelledError:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await process.wait()
        raise
    if process.returncode != 0:
        failure = errors.decode("utf-8", errors="replace").strip().splitlines()
        return {"ok": False, "error": failure[-1] if failure else "Whisper worker failed"}
    try:
        result = json.loads(output)
    except ValueError:
        return {"ok": False, "error": "Whisper worker returned invalid JSON"}
    lines = []
    for seg in result.get("segments", []):
        start = int(seg.get("start", 0))
        lines.append(f"[{start // 60:02d}:{start % 60:02d}] {seg['text'].strip()}")
    text = "\n".join(lines) or (result.get("text") or "").strip()
    text = OpenCC("t2s").convert(text)
    video_id = Path(media_file).stem
    saved = _save(video_id, text,
                  {"video_id": video_id, "source": f"whisper-{model}", "language": "zh-Hans", **origin})
    return {"ok": True, "path": str(saved), "chars": len(text), "text": text, "language": "zh-Hans", **origin}


async def list_transcripts() -> dict:
    """List locally saved transcripts."""
    files = sorted(_transcript_dir().glob("*.md"))
    return {"ok": True, "count": len(files),
            "transcripts": [str(f) for f in files]}
