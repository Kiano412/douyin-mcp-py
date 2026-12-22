"""Runtime configuration, all overridable via environment variables.

No secrets are stored in files: the HTTP bearer token is read from the
environment only, and login state lives in the Playwright profile dir.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ConfirmMode = Literal["manual", "auto"]
log = logging.getLogger(__name__)


def parse_confirm_mode(value: str | None) -> ConfirmMode:
    if value == "auto":
        return "auto"
    if value != "manual":
        reason = "unset" if value is None else "invalid"
        log.warning("DOUYIN_CONFIRM_MODE is %s; using manual confirmation.", reason)
    return "manual"


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Config:
    confirm_mode: ConfirmMode = field(default_factory=lambda: parse_confirm_mode(os.environ.get("DOUYIN_CONFIRM_MODE")))
    # Browser
    headless: bool = field(default_factory=lambda: _env_bool("DOUYIN_HEADLESS", False))
    # Set DOUYIN_BROWSER_CHANNEL=chrome to drive the locally installed Chrome.
    channel: str | None = field(
        default_factory=lambda: os.environ.get("DOUYIN_BROWSER_CHANNEL") or None
    )
    # Headed but polite: keep the browser window from stealing OS focus
    # during automation. Login / verification pages may still come to
    # the front on purpose. Set DOUYIN_AVOID_FOCUS_STEAL=0 to disable.
    avoid_focus_steal: bool = field(
        default_factory=lambda: _env_bool("DOUYIN_AVOID_FOCUS_STEAL", True)
    )
    audio_capture: bool = field(default_factory=lambda: _env_bool("DOUYIN_AUDIO_CAPTURE", True))
    profile_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get("DOUYIN_PROFILE_DIR", PROJECT_ROOT / "data" / "browser-profile")
        )
    )
    media_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get("DOUYIN_MEDIA_DIR", PROJECT_ROOT / "data" / "media")
        )
    )
    screenshot_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get("DOUYIN_SCREENSHOT_DIR", PROJECT_ROOT / "data" / "screenshots")
        )
    )
    # Timeouts (ms) for page navigation / element waits.
    nav_timeout_ms: int = field(
        default_factory=lambda: int(os.environ.get("DOUYIN_NAV_TIMEOUT_MS", "30000"))
    )
    # Cover-upload strategy.
    # policy: "fallback" = on cover failure close dialog & publish with the
    # default cover; "abort" = stop and publish nothing.
    cover_policy: str = field(
        default_factory=lambda: (
            os.environ.get("DOUYIN_COVER_POLICY", "fallback").strip().lower()
            if os.environ.get("DOUYIN_COVER_POLICY", "fallback").strip().lower()
            in {"fallback", "abort"}
            else "fallback"
        )
    )
    cover_wait_timeout_ms: int = field(
        default_factory=lambda: int(os.environ.get("DOUYIN_COVER_WAIT_TIMEOUT_MS", "30000"))
    )
    cover_poll_interval_ms: int = field(
        default_factory=lambda: int(os.environ.get("DOUYIN_COVER_POLL_INTERVAL_MS", "500"))
    )
    # Bounded retries for a failed cover upload (clamped 0..2, never infinite).
    cover_max_retries: int = field(
        default_factory=lambda: max(
            0, min(2, int(os.environ.get("DOUYIN_COVER_MAX_RETRIES", "1")))
        )
    )
    # HTTP transport (only used with --http). Token must come from env.
    http_host: str = "127.0.0.1"  # never bind publicly
    http_port: int = field(
        default_factory=lambda: int(os.environ.get("DOUYIN_HTTP_PORT", "18070"))
    )

    @property
    def http_token(self) -> str | None:
        return os.environ.get("DOUYIN_MCP_TOKEN") or None

    @property
    def audio_dir(self) -> Path:
        return self.media_dir.parent / "audio"

    def ensure_dirs(self) -> None:
        for d in (self.profile_dir, self.media_dir, self.screenshot_dir):
            d.mkdir(parents=True, exist_ok=True)
            try:
                d.chmod(0o700)
            except OSError:
                pass


CONFIG = Config()
