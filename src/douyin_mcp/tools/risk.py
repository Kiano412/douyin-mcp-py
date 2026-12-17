"""Platform risk-signal reporting.

MCP perceives and executes; the Agent understands and notifies; the
user decides. No risk levels, no scoring, no publish quotas, no
operating policy here -- only structured facts about what the
platform showed.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum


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
