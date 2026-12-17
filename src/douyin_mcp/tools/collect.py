"""Read-only data collection from the creator center.

Source: the work_list API response the manage page itself makes,
passively intercepted (no forged requests, no signature replay).
Field evidence: probe runs 2026-12-16 (aweme_list items carry desc,
create_time, statistics{play,digg,comment,collect,share}_count,
status{is_private,private_status,in_reviewing,is_prohibited,...},
author{follower_count,following_count,total_favorited,aweme_count}).

Frequency discipline: collect at most 1-2 times per day. Frequent
publishing already triggered phone verification on 2026-12-16;
collection is read-only but still page traffic.
"""
from __future__ import annotations

import csv
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from playwright.async_api import Error

from ..browser import BROWSER, browser_action
from ..config import CONFIG
from ..selectors import CREATOR_MANAGE
from .publish_status import WORK_LIST_PATH
from .work_status import map_work_status

log = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def parse_work(item: dict) -> dict:
    stats = item.get("statistics") or {}
    return {
        "work_id": item.get("aweme_id") or (str(item["item_id"]) if item.get("item_id") else None),
        "title": (item.get("desc") or item.get("item_title") or "").strip(),
        "create_time": item.get("create_time"),
        "aweme_type": item.get("aweme_type"),
        "play_count": stats.get("play_count"),
        "like_count": stats.get("digg_count"),
        "comment_count": stats.get("comment_count"),
        "collect_count": stats.get("collect_count"),
        "share_count": stats.get("share_count"),
        **map_work_status(item),
    }


def parse_overview(payload: dict) -> dict:
    items = payload.get("aweme_list") or []
    author = (items[0].get("author") or {}) if items else {}
    account = {
        "nickname": author.get("nickname"),
        "follower_count": author.get("follower_count"),
        "following_count": author.get("following_count"),
        "total_likes": author.get("total_favorited"),
        "work_count": author.get("aweme_count") or len(items),
    }
    missing = [k for k, v in account.items() if v is None]
    return {"account": account, "missing_fields": missing}


async def _fetch_work_list() -> dict | None:
    page = None
    payloads: list[dict] = []

    async def on_response(response):
        if WORK_LIST_PATH in response.url:
            try:
                payloads.append(await response.json())
            except Exception:
                pass

    try:
        page = await BROWSER.new_page()
        page.on("response", on_response)
        await browser_action(page.goto, CREATOR_MANAGE,
                             wait_until="domcontentloaded", timeout=15000)
        for _ in range(50):
            if payloads:
                break
            await page.wait_for_timeout(200)
        return payloads[-1] if payloads else None
    except Error:
        log.info("Could not load content management for collection")
        return None
    finally:
        if page is not None and not page.is_closed():
            await page.close()


async def list_works(limit: int = 20) -> dict:
    """List own works with metrics and publish/audit/visibility status."""
    limit = max(1, min(limit, 100))
    payload = await _fetch_work_list()
    if payload is None:
        return {"ok": False, "error": "work_list response not captured; "
                "check login state, then retry. Do not retry in a loop."}
    works = [parse_work(i) for i in (payload.get("aweme_list") or [])][:limit]
    return {"ok": True, "collected_at": _now(), "source": "api",
            "count": len(works), "works": works}


async def get_account_overview() -> dict:
    """Account overview from the author block of the work list."""
    payload = await _fetch_work_list()
    if payload is None:
        return {"ok": False, "error": "work_list response not captured; "
                "check login state, then retry."}
    return {"ok": True, "collected_at": _now(), "source": "api",
            **parse_overview(payload)}


def _snapshot_dir() -> Path:
    # CONFIG.data_dir is the runtime data root (gitignored).
    base = Path(CONFIG.media_dir).parent  # data/ root, gitignored
    return base / "snapshots"


def _delta(current: list[dict], previous: list[dict]) -> list[dict]:
    prev = {w["work_id"]: w for w in previous if w.get("work_id")}
    out = []
    for w in current:
        p = prev.get(w.get("work_id"))
        if not p:
            continue
        d = {"work_id": w["work_id"], "title": w["title"]}
        for k in ("play_count", "like_count", "comment_count",
                  "collect_count", "share_count"):
            if isinstance(w.get(k), (int, float)) and isinstance(p.get(k), (int, float)):
                d[k + "_delta"] = w[k] - p[k]
        out.append(d)
    return out


async def collect_snapshot(persist: bool = True, limit: int = 100) -> dict:
    """Own account data in one call: overview + works with metrics
    and status. persist=True also writes JSON snapshot + CSV export
    and reports deltas vs the previous snapshot; persist=False is a
    quick read-only look (replaces list_works/get_account_overview)."""
    payload = await _fetch_work_list()
    if payload is None:
        return {"ok": False, "error": "work_list response not captured; "
                "check login state, then retry."}
    works = [parse_work(i) for i in (payload.get("aweme_list") or [])][:max(1, min(limit, 100))]
    snapshot = {"collected_at": _now(), "source": "api",
                **parse_overview(payload), "works": works}

    if not persist:
        return {"ok": True, "persisted": False, **snapshot}
    snap_dir = _snapshot_dir()
    snap_dir.mkdir(parents=True, exist_ok=True)
    latest = snap_dir / "latest.json"
    previous = []
    if latest.exists():
        try:
            previous = json.loads(latest.read_text(encoding="utf-8")).get("works", [])
        except (ValueError, OSError):
            previous = []
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    snap_path = snap_dir / f"snapshot-{stamp}.json"
    snap_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=1),
                         encoding="utf-8")
    latest.write_text(json.dumps(snapshot, ensure_ascii=False, indent=1),
                      encoding="utf-8")

    export_dir = snap_dir.parent / "exports"
    export_dir.mkdir(parents=True, exist_ok=True)
    csv_path = export_dir / f"works-{stamp}.csv"
    fields = ["work_id", "title", "create_time", "play_count", "like_count",
              "comment_count", "collect_count", "share_count",
              "publish_status", "audit_status", "visibility"]
    with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(works)

    return {"ok": True, "collected_at": snapshot["collected_at"],
            "count": len(works), "snapshot": str(snap_path),
            "csv": str(csv_path), "delta": _delta(works, previous)}
