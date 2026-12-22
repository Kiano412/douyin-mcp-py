"""Append-only audit records for confirmed write operations."""
from __future__ import annotations

import asyncio
import json
import logging
from contextvars import ContextVar
from datetime import datetime
from functools import wraps
from threading import Lock

from .config import CONFIG

log = logging.getLogger(__name__)
_current: ContextVar[dict | None] = ContextVar("write_operation", default=None)
_append_lock = Lock()


def describe_operation(*, summary: str = "", target_id: str | None = None,
                       work_id: str | None = None, kind: str | None = None) -> None:
    record = _current.get()
    if record is None:
        return
    record.update(summary=" ".join(summary.split())[:180], target_id=target_id, work_id=work_id)
    if kind is not None:
        record["kind"] = kind


def append_operation(operation: str, details: dict, result: dict) -> None:
    previous = result.get("previous") or result.get("expired_pending") or {}
    risk = result.get("risk") or previous.get("risk") or {}
    record = {
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "mode": CONFIG.confirm_mode,
        "operation": operation,
        "summary": "",
        "target_id": None,
        **details,
        "result": {"ok": bool(result.get("ok")), "status": result.get("status") or ("ok" if result.get("ok") else "failed")},
        "risk": {"risk_code": risk.get("risk_code", "none"), "platform_message": risk.get("platform_message")},
    }
    if record["target_id"] is None:
        record["target_id"] = result.get("work_id") or result.get("publish_id") or previous.get("publish_id")
    path = CONFIG.media_dir.parent / "operation-log.jsonl"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        with _append_lock, path.open("a", encoding="utf-8", newline="\n") as output:
            output.write(line)
    except OSError:
        log.exception("Could not append the Douyin operation audit record")


def audit_write(operation: str):
    def decorate(function):
        @wraps(function)
        async def audited(*args, **kwargs):
            details: dict = {}
            marker = _current.set(details)
            outcome = {"ok": False, "status": "error"}
            try:
                outcome = await function(*args, **kwargs)
                return outcome
            except asyncio.CancelledError:
                outcome["status"] = "cancelled"
                raise
            except Exception as exc:
                outcome["status"] = type(exc).__name__
                raise
            finally:
                _current.reset(marker)
                append_operation(operation, details, outcome)
        return audited
    return decorate
