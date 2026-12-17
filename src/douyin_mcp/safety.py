"""Safety primitives: media path confinement and one-time confirm tokens.

Write operations are two-step: prepare_* validates input and issues a
single-use, short-lived token bound to the exact payload; confirm_* must
present that token. Nothing is published without an explicit confirm.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import time
from pathlib import Path

TOKEN_TTL_SECONDS = 600  # 10 minutes to review and confirm


class SafetyError(ValueError):
    pass


def resolve_media_file(media_dir: Path, user_path: str) -> Path:
    """Resolve user_path and require it to live inside media_dir.

    Rejects absolute paths outside the media dir, ``..`` traversal and
    symlinks that escape the media dir.
    """
    base = media_dir.resolve()
    candidate = Path(user_path)
    if not candidate.is_absolute():
        candidate = base / candidate
    resolved = candidate.resolve()
    if resolved != base and base not in resolved.parents:
        raise SafetyError(f"media file must be inside {base}: {user_path!r}")
    if not resolved.is_file():
        raise SafetyError(f"media file not found: {user_path!r}")
    return resolved


def _payload_digest(kind: str, payload: dict) -> str:
    blob = json.dumps({"kind": kind, "payload": payload}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class ConfirmStore:
    """In-memory store of pending publish preparations."""

    def __init__(self, ttl: int = TOKEN_TTL_SECONDS):
        self.ttl = ttl
        self._pending: dict[str, dict] = {}

    def prepare(self, kind: str, payload: dict) -> str:
        token = secrets.token_urlsafe(24)
        self._pending[token] = {
            "kind": kind,
            "payload": payload,
            "digest": _payload_digest(kind, payload),
            "expires_at": time.time() + self.ttl,
        }
        return token

    def consume(self, token: str, kind: str) -> dict:
        _, payload = self.consume_one_of(token, (kind,))
        return payload

    def consume_one_of(self, token: str, kinds: tuple[str, ...]) -> tuple[str, dict]:
        """Consume a token and return its validated kind and payload."""
        entry = self._pending.pop(token, None)  # single use, even on failure
        if entry is None:
            raise SafetyError("invalid or already-used confirm token")
        if entry["expires_at"] < time.time():
            raise SafetyError("confirm token expired; run prepare again")
        kind = entry["kind"]
        payload = entry["payload"]
        if kind not in kinds:
            raise SafetyError(f"confirm token was issued for {kind}, not {', '.join(kinds)}")
        if entry["digest"] != _payload_digest(kind, payload):
            raise SafetyError("pending payload was tampered with")
        return kind, payload

    def pending_count(self) -> int:
        now = time.time()
        self._pending = {k: v for k, v in self._pending.items() if v["expires_at"] > now}
        return len(self._pending)


CONFIRM_STORE = ConfirmStore()

# Serializes destructive / account-level operations with publishing:
# confirm_* holds it for the whole publish flow, and delete_cookies
# must hold it too so a logout can never land mid-publish.
OPERATION_LOCK = asyncio.Lock()
