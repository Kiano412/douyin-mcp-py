"""Human-like interaction pacing: typing, mouse paths, scrolling.

Replaces teleport-style automation (instant fill, coordinate jump +
click, single wheel burst) with processes that have duration and
variance. Parameters are randomized per call, never fixed.
"""
from __future__ import annotations

import asyncio
import math
import random

from ..safety import SafetyError


async def _place_caret_at_end(locator) -> None:
    await locator.press("Control+End")
    at_end = await locator.evaluate(r"""editor => {
        const selection = editor.ownerDocument.getSelection();
        const range = editor.ownerDocument.createRange();
        const atEnd = () => {
            if (!selection.isCollapsed || !editor.contains(selection.focusNode)) return false;
            range.selectNodeContents(editor);
            range.setStart(selection.focusNode, selection.focusOffset);
            return !range.toString().replace(/[\s\u200b\ufeff]/g, '');
        };
        if (atEnd()) return true;

        // The rich-text editor keeps a zero-width editable leaf after the last item.
        const endMarkers = editor.querySelectorAll('[data-enter="true"]');
        const endMarker = endMarkers[endMarkers.length - 1];
        if (endMarker) {
            selection.collapse(endMarker, 0);
        } else {
            range.selectNodeContents(editor);
            range.collapse(false);
            selection.removeAllRanges();
            selection.addRange(range);
        }
        return atEnd();
    }""")
    if not at_end:
        raise SafetyError("Could not place the editor caret at the end of the description")


async def human_type(locator, text: str, *, append: bool = False) -> None:
    """Type character by character, 40-120ms apart, longer at punctuation."""
    await locator.click()
    if append:
        await _place_caret_at_end(locator)
    for ch in text:
        await locator.press_sequentially(ch, delay=0)
        pause = random.uniform(0.04, 0.12)
        if ch in "，。！？、；：,.!?;:":
            pause += random.uniform(0.08, 0.25)
        await asyncio.sleep(pause)


async def human_click(page, locator) -> None:
    """Move along a bezier path with slight overshoot, then click."""
    box = await locator.bounding_box()
    if not box:
        await locator.click()
        return
    tx = box["x"] + box["width"] * random.uniform(0.3, 0.7)
    ty = box["y"] + box["height"] * random.uniform(0.3, 0.7)
    # Start from a plausible previous position offset from target.
    sx = tx + random.uniform(-260, 260)
    sy = ty + random.uniform(-180, 180)
    cx = (sx + tx) / 2 + random.uniform(-90, 90)
    cy = (sy + ty) / 2 + random.uniform(-70, 70)
    steps = random.randint(14, 22)
    for i in range(1, steps + 1):
        t = i / steps
        ease = 1 - (1 - t) ** 3  # fast start, slow arrival
        x = (1 - ease) ** 2 * sx + 2 * (1 - ease) * ease * cx + ease ** 2 * tx
        y = (1 - ease) ** 2 * sy + 2 * (1 - ease) * ease * cy + ease ** 2 * ty
        await page.mouse.move(x, y)
        await asyncio.sleep(random.uniform(0.012, 0.03))
    await asyncio.sleep(random.uniform(0.08, 0.22))
    await page.mouse.click(tx, ty)


async def human_scroll(page, total: int | None = None) -> None:
    """Scroll in small steps: accelerate, cruise, decelerate."""
    total = total or random.randint(600, 1200)
    chunks = random.randint(6, 10)
    weights = [math.sin(math.pi * (i + 0.5) / chunks) for i in range(chunks)]
    scale = total / sum(weights)
    for w in weights:
        await page.mouse.wheel(0, int(w * scale))
        await asyncio.sleep(random.uniform(0.06, 0.18))
    if random.random() < 0.3:  # pause as if reading
        await asyncio.sleep(random.uniform(0.6, 1.6))
