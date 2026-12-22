"""Platform risk-signal reporting.

MCP perceives and executes; the Agent understands and notifies; the
user decides. No risk levels, no scoring, no publish quotas, no
operating policy here -- only structured facts about what the
platform showed.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from enum import Enum

from playwright.async_api import Error

VERIFICATION_PROMPT = re.compile(
    r"点击两个形状相同的物体|拖动滑块|接收短信验证码|使用原设备扫码|为确保是本人操作|"
    r"请完成(?:本人|安全)?验证|^(?:本人验证|安全验证|人机验证)$"
)
BLOCKED_PROMPT = re.compile(r"(?:操作|提交|评论|发送)(?:过于|太)?频繁|检测到(?:账号|帐号|操作)异常|^(?:账号异常|帐号异常|操作受限)$")

class RiskCode(str, Enum):
    NONE = "none"
    VERIFICATION_REQUIRED = "verification_required"
    UNKNOWN_RISK = "unknown_risk"


@dataclass
class RiskInfo:
    risk_code: RiskCode
    platform_message: str | None = None
    requires_human_action: bool | None = None
    operation_blocked: bool | None = None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["risk_code"] = self.risk_code.value
        return d


def risk_none() -> dict:
    return RiskInfo(RiskCode.NONE, None, False, False).to_dict()


def risk_verification(platform_message: str | None = None) -> dict:
    return RiskInfo(
        RiskCode.VERIFICATION_REQUIRED,
        platform_message or "请完成本人安全验证",
        True,
        True,
    ).to_dict()


def risk_unknown(platform_message: str | None = None) -> dict:
    return RiskInfo(RiskCode.UNKNOWN_RISK, platform_message, None, None).to_dict()


def risk_from_message(message: str) -> dict | None:
    if VERIFICATION_PROMPT.search(message):
        return risk_verification(message)
    if BLOCKED_PROMPT.search(message):
        return {**risk_unknown(message), "operation_blocked": True}
    return None


async def visible_platform_risk(page) -> dict | None:
    for frame in getattr(page, "frames", ()):
        for pattern in (VERIFICATION_PROMPT, BLOCKED_PROMPT):
            try:
                match = frame.get_by_text(pattern).and_(frame.locator(":visible")).first
                if await match.is_visible():
                    message = (await match.inner_text(timeout=1200)).strip()
                    if risk := risk_from_message(message):
                        return risk
            except Error:
                continue
    return None


class PlatformStop(Exception):
    def __init__(self, risk: dict):
        super().__init__(risk["platform_message"])
        self.risk = risk
        self.browser_open = False
        self.screenshot: str | None = None


async def stop_on_platform_risk(page) -> None:
    if risk := await visible_platform_risk(page):
        raise PlatformStop(risk)
