"""Runtime configuration, all overridable via environment variables.

No secrets are stored in files: the HTTP bearer token is read from the
environment only, and login state lives in the Playwright profile dir.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Config:
    # Browser
    headless: bool = field(default_factory=lambda: _env_bool("DOUYIN_HEADLESS", False))
    # Set DOUYIN_BROWSER_CHANNEL=chrome to drive the locally installed Chrome.
    channel: str | None = field(
        default_factory=lambda: os.environ.get("DOUYIN_BROWSER_CHANNEL") or None
    )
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
    # HTTP transport (only used with --http). Token must come from env.
    http_host: str = "127.0.0.1"  # never bind publicly
    http_port: int = field(
        default_factory=lambda: int(os.environ.get("DOUYIN_HTTP_PORT", "18070"))
    )

    @property
    def http_token(self) -> str | None:
        return os.environ.get("DOUYIN_MCP_TOKEN") or None

    def ensure_dirs(self) -> None:
        for d in (self.profile_dir, self.media_dir, self.screenshot_dir):
            d.mkdir(parents=True, exist_ok=True)
            try:
                d.chmod(0o700)
            except OSError:
                pass


CONFIG = Config()
