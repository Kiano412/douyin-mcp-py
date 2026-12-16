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

import json
import logging
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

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


async def extract_transcript(video_id: str) -> dict:
    """Extract transcript of one of the account's own videos via CLI."""
    result = _run_cli(["video", "text", "--video-id", str(video_id)])
    if not result.get("ok"):
        err = (result.get("data") or {}).get("err_msg") or result.get("error")
        return {"ok": False, "video_id": video_id, "error": err,
                "hint": "CLI only extracts own videos; for competitor "
                        "videos use transcribe_media with local Whisper."}
    data = result.get("data") or {}
    text = (data.get("high_quality_text") or data.get("text") or "").strip()
    if not text:
        return {"ok": False, "video_id": video_id,
                "error": "no transcript available (no speech or not generated)"}
    path = _save(str(video_id), text, {"video_id": video_id, "source": "cli"})
    return {"ok": True, "video_id": video_id, "path": str(path),
            "chars": len(text), "text": text}


async def collect_favorites(limit: int = 20) -> dict:
    """List favorited videos (selection pool for competitor analysis)."""
    limit = max(1, min(limit, 50))
    result = _run_cli(["user", "favorites", "--count", str(limit)])
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error") or "favorites failed"}
    items = (((result.get("data") or {}).get("data") or {}).get("Items") or [])
    videos = []
    for it in items:
        info = it.get("ItemInfo") or {}
        base = info.get("BaseInfo") or {}
        stats = info.get("StatisticsInfo") or {}
        videos.append({
            "video_id": str(base.get("Id")) if base.get("Id") else None,
            "desc": base.get("Desc"),
            "like_count": stats.get("DiggCountI64"),
            "comment_count": stats.get("CommentCountI64"),
            "collect_count": stats.get("CollectCount"),
            "share_count": stats.get("ShareCountI64"),
        })
    return {"ok": True, "count": len(videos), "videos": videos}


async def transcribe_media(media_file: str, model: str = "small") -> dict:
    """Transcribe a local media file with Whisper (optional dependency).

    media_file is relative to the media dir. Returns timestamped text
    and saves it under data/transcripts/.
    """
    try:
        import whisper  # type: ignore
    except ImportError:
        return {"ok": False, "error": "Whisper not installed (optional). "
                "Enable with: pip install openai-whisper, then retry. "
                "First run downloads the model."}
    path = resolve_media_file(CONFIG.media_dir, media_file)
    result = whisper.load_model(model).transcribe(str(path), language="zh")
    lines = []
    for seg in result.get("segments", []):
        start = int(seg.get("start", 0))
        lines.append(f"[{start // 60:02d}:{start % 60:02d}] {seg['text'].strip()}")
    text = "\n".join(lines) or (result.get("text") or "").strip()
    video_id = Path(media_file).stem
    saved = _save(video_id, text,
                  {"video_id": video_id, "source": f"whisper-{model}"})
    return {"ok": True, "path": str(saved), "chars": len(text), "text": text}


async def list_transcripts() -> dict:
    """List locally saved transcripts."""
    files = sorted(_transcript_dir().glob("*.md"))
    return {"ok": True, "count": len(files),
            "transcripts": [str(f) for f in files]}
