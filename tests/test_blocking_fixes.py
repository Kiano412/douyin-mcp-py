"""Regression tests for the four code-review blocking issues.

1. Image-text/video visibility defaults to private (never unset/public).
2. An explicit cover that cannot be applied aborts; cover files are only
   fed into dialog-scoped inputs, never the post's own upload box.
3. delete_cookies is two-step, shares the publish lock, and refuses
   while a submission is pending.
4. A pending submission expires after a TTL and can be force-cleared,
   so it cannot block publishing forever.
"""
import asyncio
import struct
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from douyin_mcp import selectors as sel
from douyin_mcp.safety import ConfirmStore, SafetyError
from douyin_mcp.tools import login, publish
from douyin_mcp.tools.cover import decide_cover_action, handle_cover_dialog, maybe_open_cover_editor
from douyin_mcp.tools.publish_status import PublishAttempt


def _png(width=1080, height=1440):
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + b"\x00" * 4


@pytest.fixture()
def media(tmp_path, monkeypatch):
    (tmp_path / "a.png").write_bytes(_png())
    (tmp_path / "v.mp4").write_bytes(b"\x00" * 16)
    monkeypatch.setattr(publish.CONFIG, "media_dir", tmp_path)
    return tmp_path


# --- 1. visibility defaults to private --------------------------------------


def test_image_text_visibility_defaults_private(media):
    result = asyncio.run(publish.prepare_publish_image_text("标题", ["a.png"]))
    assert result["preview"]["visibility"] == "private"


def test_video_visibility_defaults_private(media):
    result = asyncio.run(publish.prepare_publish_video("标题", "v.mp4"))
    assert result["preview"]["visibility"] == "private"


def test_visibility_public_must_be_explicit(media):
    result = asyncio.run(
        publish.prepare_publish_image_text("标题", ["a.png"], visibility="public")
    )
    assert result["preview"]["visibility"] == "public"


def test_visibility_default_option_rejected(media):
    # "default" (unset) used to mean "account default", i.e. usually public.
    with pytest.raises(SafetyError):
        asyncio.run(
            publish.prepare_publish_image_text("标题", ["a.png"], visibility="default")
        )
    with pytest.raises(SafetyError):
        asyncio.run(publish.prepare_publish_video("标题", "v.mp4", visibility="default"))


# --- 2. explicit cover -------------------------------------------------------


def test_cover_selectors_are_dialog_scoped_only():
    assert "input[type='file'][accept*='image']" not in sel.COVER_FILE_INPUT_SELECTORS
    for selector in sel.COVER_FILE_INPUT_SELECTORS:
        assert "dialog" in selector or "modal" in selector or "cover" in selector


def test_decide_explicit_cover_never_falls_back():
    assert decide_cover_action("failed", 1, 1, "fallback", explicit_cover=True) == "abort"
    assert decide_cover_action("timeout", 1, 1, "fallback", explicit_cover=True) == "abort"
    # Implicit cover keeps the configured fallback behaviour.
    assert decide_cover_action("failed", 1, 1, "fallback") == "close_default"


class _FakeLocator:
    def __init__(self, page, kind, key):
        self.page, self.kind, self.key = page, kind, key

    @property
    def first(self):
        return self

    def nth(self, index):
        assert index == 0
        return self

    async def scroll_into_view_if_needed(self, *, timeout):
        pass

    async def count(self):
        return 1 if self.page._present(self.kind, self.key) else 0

    async def is_visible(self):
        return self.page._present(self.kind, self.key)

    async def click(self, *, timeout=None):
        self.page.clicked.append(self.key)

    async def set_input_files(self, path):
        self.page.uploaded.append((self.key, path))


class _FakePage:
    def __init__(self, texts=(), selectors=()):
        self.texts = set(texts)
        self.selectors = set(selectors)
        self.clicked, self.uploaded = [], []
        self.keyboard = SimpleNamespace(press=self._press)

    async def _press(self, key):
        if key == "Escape":
            self.texts.discard("话题联想")

    def _present(self, kind, key):
        if kind in ("text", "role"):
            return any(key in t for t in self.texts)
        return key in self.selectors

    def locator(self, selector):
        return _FakeLocator(self, "css", selector)

    def get_by_text(self, text, exact=False):
        return _FakeLocator(self, "text", text)

    def get_by_role(self, role, name=None, exact=False):
        return _FakeLocator(self, "role", name)

    async def wait_for_timeout(self, ms):
        pass


def _cover_config(policy="fallback", retries=0):
    return SimpleNamespace(
        cover_policy=policy,
        cover_wait_timeout_ms=200,
        cover_poll_interval_ms=10,
        cover_max_retries=retries,
    )


def test_explicit_cover_failure_aborts_instead_of_default():
    page = _FakePage(texts={"编辑封面", "封面上传失败", "取消"})
    result = asyncio.run(
        handle_cover_dialog(page, "/tmp/cover.jpg", _cover_config(), explicit_cover=True)
    )
    assert result["action"] == "abort" and not result["ok_to_publish"]
    assert "explicit cover" in result["detail"]


def test_maybe_open_cover_editor_no_dialog_feeds_nothing():
    # Only the post's own image upload box exists; the cover file must
    # not be set on it, and the caller learns the cover was not applied.
    page = _FakePage(selectors={"input[type='file'][accept*='image']"})
    fed = asyncio.run(maybe_open_cover_editor(page, "/tmp/cover.jpg"))
    assert fed is False
    assert page.uploaded == []


def test_maybe_open_cover_editor_requires_crop_confirmation():
    page = _FakePage(texts={"编辑封面"}, selectors={"[role='dialog'] input[type='file']"})
    fed = asyncio.run(maybe_open_cover_editor(page, "/tmp/cover.jpg"))
    # An uploaded file alone does not complete the cover flow.
    assert fed is False
    assert page.uploaded == [("[role='dialog'] input[type='file']", "/tmp/cover.jpg")]


# --- 3. delete_cookies two-step + lock + pending guard -----------------------


def test_delete_cookies_requires_token(monkeypatch):
    wipe = AsyncMock()
    monkeypatch.setattr(login.BROWSER, "wipe_profile", wipe)

    async def check():
        refused = await login.delete_cookies()
        assert refused["ok"] is False and refused["status"] == "confirmation_required"
        bad = await login.delete_cookies("not-a-token")
        assert bad["ok"] is False and bad["status"] == "invalid_token"
        wipe.assert_not_awaited()

        prepared = await login.prepare_delete_cookies()
        done = await login.delete_cookies(prepared["confirm_token"])
        assert done["ok"] is True
        wipe.assert_awaited_once()
        # Token is single-use.
        again = await login.delete_cookies(prepared["confirm_token"])
        assert again["ok"] is False

    asyncio.run(check())


def test_delete_cookies_refuses_while_publish_pending(monkeypatch):
    wipe = AsyncMock()
    monkeypatch.setattr(login.BROWSER, "wipe_profile", wipe)
    page = AsyncMock()
    page.is_closed = lambda: False
    attempt = PublishAttempt(page, "Test post", (0, ""), "pending-id")
    monkeypatch.setattr(publish, "_pending_publish", attempt)

    async def check():
        prepared = await login.prepare_delete_cookies()
        refused = await login.delete_cookies(prepared["confirm_token"])
        assert refused["ok"] is False and refused["status"] == "pending_publish"
        wipe.assert_not_awaited()

    asyncio.run(check())


def test_delete_cookies_shares_publish_lock():
    from douyin_mcp.safety import OPERATION_LOCK

    assert publish._publish_lock is OPERATION_LOCK


# --- 4. pending TTL / force_clear / same-title matching ----------------------


def _pending_attempt(age_seconds=0):
    page = AsyncMock()
    page.is_closed = lambda: False
    attempt = PublishAttempt(page, "Test post", {"count": 1, "label": "", "work_status": None}, "pending-id")
    attempt.created_at = time.monotonic() - age_seconds
    return page, attempt


def test_pending_expires_after_ttl(monkeypatch):
    page, attempt = _pending_attempt(age_seconds=publish.PENDING_PUBLISH_TTL_SECONDS + 1)
    monkeypatch.setattr(publish, "_pending_publish", attempt)

    async def check():
        result = await publish.check_publish_status("pending-id")
        assert result["status"] == "pending_expired"
        assert "duplicate" in result["message"]
        page.close.assert_awaited_once()
        assert publish._pending_publish is None
        # Publishing is unblocked afterwards.
        assert (await publish.check_publish_status("pending-id"))["status"] == "no_pending_publish"

    asyncio.run(check())


def test_expired_pending_does_not_consume_confirm_token(monkeypatch, media):
    _, attempt = _pending_attempt(age_seconds=publish.PENDING_PUBLISH_TTL_SECONDS + 1)
    monkeypatch.setattr(publish, "_pending_publish", attempt)
    submit = AsyncMock(return_value={"ok": True, "status": "published"})
    monkeypatch.setattr(publish, "_do_publish", submit)

    async def check():
        prepared = await publish.prepare_publish_image_text("标题", ["a.png"])
        first = await publish.confirm_publish(prepared["confirm_token"])
        assert first["status"] == "previous_submission_expired"
        submit.assert_not_called()
        # Same token still works on the next confirm.
        second = await publish.confirm_publish(prepared["confirm_token"])
        assert second["ok"] is True
        submit.assert_awaited_once()

    asyncio.run(check())


@pytest.mark.parametrize(
    ("prepare", "args", "kind"),
    [
        (publish.prepare_publish_image_text, (["a.png"],), "image_text"),
        (publish.prepare_publish_video, ("v.mp4",), "video"),
        (publish.prepare_publish_article, ("正文" * 50, "a.png"), "article"),
    ],
)
def test_confirm_publish_dispatches_using_the_prepared_token(monkeypatch, media, prepare, args, kind):
    submit = AsyncMock(return_value={"ok": True, "status": "published"})
    monkeypatch.setattr(publish, "_do_publish", submit)
    monkeypatch.setattr(publish, "CONFIRM_STORE", ConfirmStore())

    async def check():
        prepared = await prepare("标题", *args)
        token = prepared["confirm_token"]
        assert "confirm_publish(confirm_token)" in prepared["next_step"]
        assert await publish.confirm_publish(token) == {"ok": True, "status": "published"}
        with pytest.raises(SafetyError, match="already-used"):
            await publish.confirm_publish(token)
        submit.assert_awaited_once_with(prepared["preview"], kind)

    asyncio.run(check())


@pytest.mark.parametrize("kind", ["delete_cookies", "set_visibility"])
def test_confirm_publish_rejects_tokens_for_other_operations(monkeypatch, kind):
    submit = AsyncMock()
    store = ConfirmStore()
    monkeypatch.setattr(publish, "_do_publish", submit)
    monkeypatch.setattr(publish, "CONFIRM_STORE", store)

    token = store.prepare(kind, {})
    with pytest.raises(SafetyError, match=f"issued for {kind}"):
        asyncio.run(publish.confirm_publish(token))
    submit.assert_not_awaited()


def test_force_clear_pending(monkeypatch):
    page, attempt = _pending_attempt()
    monkeypatch.setattr(publish, "_pending_publish", attempt)

    async def check():
        result = await publish.check_publish_status("pending-id", force_clear=True)
        assert result["status"] == "force_cleared"
        assert "WARNING" in result["message"]
        page.close.assert_awaited_once()
        assert publish._pending_publish is None

    asyncio.run(check())


def test_same_title_count_increment_confirms(monkeypatch):
    # Reposting an existing title: before=1, after=2 must confirm, not
    # stay unconfirmed forever (the original pending deadlock).
    from douyin_mcp.tools import publish_status

    page = MagicMock()
    page.is_closed = lambda: False
    page.frames = []
    page.get_by_text.return_value.and_.return_value.count = AsyncMock(return_value=0)
    attempt = PublishAttempt(page, "Test post", {"count": 1, "label": "", "work_status": None}, "pending-id")
    monkeypatch.setattr(
        publish_status, "management_status", AsyncMock(return_value={"count": 2, "label": "", "work_status": {"publish_status": "published", "audit_status": "approved", "visibility": "private"}})
    )
    result = asyncio.run(attempt.status())
    assert result["ok"] is True and result["status"] == "published"
