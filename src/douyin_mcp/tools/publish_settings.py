"""Validation and form controls for the three independent publish settings."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from playwright.async_api import Locator

from ..browser import browser_action
from ..safety import SafetyError
from .human import human_click


BEIJING_TZ = timezone(timedelta(hours=8), "Asia/Shanghai")
PUBLISH_TIME_FORMAT = "%Y-%m-%d %H:%M"
VISIBILITY_LABELS = {"private": "仅自己可见", "friends": "好友可见", "public": "公开"}


def validate_publish_at(value: str | None) -> datetime | None:
    if value is None:
        return None
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}", value):
        raise SafetyError("publish_at must use Beijing time in YYYY-MM-DD HH:MM format")
    try:
        target = datetime.strptime(value, PUBLISH_TIME_FORMAT).replace(tzinfo=BEIJING_TZ)
    except ValueError as exc:
        raise SafetyError("publish_at must be a valid date and time") from exc
    delta = target - datetime.now(BEIJING_TZ)
    if not timedelta(hours=2) <= delta <= timedelta(days=14):
        raise SafetyError("publish_at must be between 2 hours and 14 days from now (Beijing time)")
    return target


async def select_option(page, scope, name: str):
    option = scope.locator("label").filter(has_text=re.compile(rf"^\s*{re.escape(name)}\s*$"))
    if await option.count() != 1 or not await option.is_visible():
        raise SafetyError(f"Publish setting {name} is not uniquely visible")
    if await option.get_attribute("data-checked") != "true":
        await option.evaluate("e => e.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'})")
        await option.scroll_into_view_if_needed(timeout=8000)
        await page.wait_for_timeout(400)
        await human_click(page, option)
    if await option.get_attribute("data-checked") != "true":
        raise SafetyError(f"Publish setting {name} could not be verified")
    return option


@dataclass
class AppliedPublishSettings:
    options: list[tuple[str, Locator]]
    schedule_input: Locator | None = None
    publish_at: str | None = None

    async def verify(self) -> None:
        for name, option in self.options:
            if not await option.is_visible() or await option.get_attribute("data-checked") != "true":
                raise SafetyError(f"Publish setting {name} could not be verified")
        if self.schedule_input is not None:
            validate_publish_at(self.publish_at)
            if not await self.schedule_input.is_visible() or await self.schedule_input.input_value() != self.publish_at:
                raise SafetyError("The scheduled publish time could not be verified")


async def apply_publish_settings(page, payload: dict) -> AppliedPublishSettings:
    target = validate_publish_at(payload.get("publish_at"))
    section_title = page.get_by_text("发布设置", exact=True).and_(page.locator(":visible"))
    await section_title.wait_for(timeout=10000)
    section = section_title.locator("xpath=..")
    names = [VISIBILITY_LABELS[payload["visibility"]]]
    if payload.get("allow_download") is not None:
        names.append("允许" if payload["allow_download"] else "不允许")
    names.append("定时发布" if target else "立即发布")
    settings = AppliedPublishSettings(options=[])
    for name in names:
        settings.options.append((name, await select_option(page, section, name)))

    if target:
        field = section.get_by_placeholder("日期和时间", exact=True)
        await field.wait_for(timeout=6000)
        value = target.strftime(PUBLISH_TIME_FORMAT)
        await browser_action(field.fill, value, timeout=5000)
        await browser_action(field.press, "Tab", timeout=5000)
        settings.schedule_input, settings.publish_at = field, value
    await settings.verify()
    return settings
