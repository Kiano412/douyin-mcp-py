"""Cover-upload robustness: response parsing, validation, dialog policy."""
import asyncio
import struct
from types import SimpleNamespace

import pytest

from douyin_mcp.tools.cover import (
    maybe_open_cover_editor,
    CoverResponseCapture,
    decide_cover_action,
    handle_cover_dialog,
    is_cover_request,
    parse_cover_response,
    sanitize_excerpt,
    validate_cover_image,
)

# --- response parsing -------------------------------------------------------


def test_parse_business_success():
    r = parse_cover_response(200, '{"code": 0, "message": "success", "data": {}}')
    assert r["ok"] is True and r["code"] == 0


def test_parse_http200_with_business_error():
    # The exact failure mode seen locally: HTTP 200, cover still failed.
    r = parse_cover_response(
        200, '{"status_code": 40001, "status_msg": "image format not supported"}'
    )
    assert r["ok"] is False
    assert r["code"] == 40001
    assert "format" in r["message"]
    assert "40001" in r["body_excerpt"]


def test_parse_nested_code_and_http_error():
    assert parse_cover_response(200, '{"data": {"err_no": 7}}')["ok"] is False
    assert parse_cover_response(500, "boom")["ok"] is False
    assert parse_cover_response(200, "not json")["ok"] is True  # no code to contradict


def test_sanitize_redacts_and_truncates():
    body = '{"token": "abc123", "cookie": "sessionid=xyz", "data": "' + "x" * 900 + '"}'
    out = sanitize_excerpt(body)
    assert "abc123" not in out and "xyz" not in out
    assert "<redacted>" in out and "truncated" in out and len(out) < 600


def test_is_cover_request():
    assert is_cover_request("https://creator.douyin.com/x/ApplyImageUpload?a=1")
    assert is_cover_request("https://x/CommitImageUpload")
    assert is_cover_request("https://x/api/cover/upload")
    assert not is_cover_request("https://x/api/publish")


def test_capture_records_failure_excerpt():
    class FakeResponse:
        url = "https://creator.douyin.com/CommitImageUpload?token=secret"
        status = 200

        async def text(self):
            return '{"code": 1234, "message": "cover rejected"}'

    capture = CoverResponseCapture()
    asyncio.run(capture._on_response(FakeResponse()))
    summary = capture.summary()
    assert summary["failures"][0]["code"] == 1234
    assert "cover rejected" in summary["failures"][0]["body_excerpt"]
    assert "secret" not in summary["requests"][0]["url"]  # query stripped


# --- cover validation -------------------------------------------------------


def _png(width, height):
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + b"\x00" * 4


def _jpeg(width, height):
    sof = b"\xff\xc0" + struct.pack(">H", 17) + b"\x08" + struct.pack(">HH", height, width)
    return b"\xff\xd8\xff\xe0" + struct.pack(">H", 16) + b"\x00" * 14 + sof + b"\xff\xd9"


def test_validate_png_ok(tmp_path):
    p = tmp_path / "cover.png"
    p.write_bytes(_png(1080, 1440))  # 3:4
    r = validate_cover_image(p)
    assert r["ok"] and r["format"] == "png" and (r["width"], r["height"]) == (1080, 1440)
    assert r["warnings"] == []


def test_validate_jpeg_ratio_warning(tmp_path):
    p = tmp_path / "cover.jpg"
    p.write_bytes(_jpeg(1920, 1080))  # 16:9
    r = validate_cover_image(p)
    assert r["ok"] and any("ratio" in w for w in r["warnings"])


def test_validate_webp_hard_error(tmp_path):
    p = tmp_path / "cover.webp"
    p.write_bytes(b"RIFF" + b"\x00" * 4 + b"WEBP" + b"\x00" * 20)
    r = validate_cover_image(p)
    assert r["ok"] is False and "jpg or png" in r["errors"][0]


def test_validate_format_by_magic_not_extension(tmp_path):
    p = tmp_path / "cover.jpg"  # actually webp bytes
    p.write_bytes(b"RIFF" + b"\x00" * 4 + b"WEBP" + b"\x00" * 20)
    assert validate_cover_image(p)["ok"] is False


# --- decision logic ---------------------------------------------------------


@pytest.mark.parametrize(
    "state,attempt,policy,expected",
    [
        ("no_dialog", 0, "fallback", "proceed"),
        ("success", 0, "abort", "proceed"),
        ("uploading", 0, "fallback", "wait"),
        ("failed", 0, "fallback", "retry"),
        ("failed", 1, "fallback", "close_default"),
        ("failed", 1, "abort", "abort"),
        ("timeout", 1, "fallback", "close_default"),
        ("timeout", 0, "abort", "retry"),
    ],
)
def test_decide_cover_action(state, attempt, policy, expected):
    assert decide_cover_action(state, attempt, max_retries=1, policy=policy) == expected


# --- dialog handling with a mock page ---------------------------------------


class FakeLocator:
    def __init__(self, page, kind, key):
        self.page, self.kind, self.key = page, kind, key

    @property
    def first(self):
        return self

    def nth(self, i):
        return self if i == 0 else FakeLocator(self.page, "none", "")

    def and_(self, other):
        return self

    def filter(self, *, has):
        return FakeLocator(self.page, "dialog", has.key)

    def get_by_role(self, role, name=None, exact=False):
        key = name if self.kind == "dialog" and self.page._present("dialog", self.key) else ""
        return FakeLocator(self.page, "scoped role" if key else "none", key)

    async def count(self):
        return 1 if self.page._present(self.kind, self.key) else 0

    async def is_visible(self):
        return self.page._present(self.kind, self.key)

    async def scroll_into_view_if_needed(self, timeout=None):
        pass

    async def wait_for(self, *, state, timeout=None):
        assert state == "hidden"
        assert not await self.is_visible()

    async def bounding_box(self):
        return {"x": 0, "y": 0, "width": 10, "height": 10}

    async def click(self, *, timeout=None):
        self.page.clicked.append(self.key)
        self.page.on_click(self.key)

    async def set_input_files(self, path):
        self.page.uploaded.append(path)
        self.page.on_upload()


class FakePage:
    """Scriptable page: `texts` = visible texts; hooks mutate state."""

    def __init__(self, texts=(), selectors=()):
        self.texts = set(texts)
        self.selectors = set(selectors)
        self.clicked, self.uploaded = [], []
        self.keyboard = SimpleNamespace(press=self._press)
        self.url = "https://creator.douyin.com/fake"
        self.mouse = SimpleNamespace(wheel=self._wheel)

    async def _press(self, key):
        self.clicked.append(f"key:{key}")
        if key == "Escape":
            pass  # closes popups only, page texts remain
        else:
            self.texts.clear()

    def _present(self, kind, key):
        if kind == "text":
            return any(key in t for t in self.texts)
        if kind == "role":
            return any(key in t for t in self.texts)
        if kind in {"dialog", "scoped role"}:
            return key in self.texts
        return key in self.selectors

    def locator(self, selector):
        return FakeLocator(self, "css", selector)

    def get_by_text(self, text, exact=False):
        return FakeLocator(self, "text", text)

    def get_by_role(self, role, name=None, exact=False):
        return FakeLocator(self, "role", name)

    async def wait_for_timeout(self, ms):
        pass

    async def _wheel(self, x, y):
        pass

    def on_click(self, key):
        pass

    def on_upload(self):
        pass


def _config(policy="fallback", timeout_ms=200, retries=1):
    return SimpleNamespace(
        cover_policy=policy,
        cover_wait_timeout_ms=timeout_ms,
        cover_poll_interval_ms=10,
        cover_max_retries=retries,
    )


def test_dialog_no_dialog_proceeds():
    result = asyncio.run(handle_cover_dialog(FakePage(), None, _config()))
    assert result["ok_to_publish"] and result["state"] == "no_dialog"


def test_edit_cover_link_is_not_a_dialog():
    result = asyncio.run(handle_cover_dialog(FakePage(texts={"编辑封面"}), None, _config()))
    assert result["ok_to_publish"] and result["state"] == "no_dialog"


def test_dialog_failure_retry_then_success():
    page = FakePage(texts={"编辑封面", "封面上传失败，请稍后重试"},
                    selectors={"[role='dialog'] input[type='file']"})

    def on_upload():
        page.texts = {"编辑封面", "封面上传成功"}

    page.on_upload = on_upload
    result = asyncio.run(handle_cover_dialog(page, "/tmp/cover.jpg", _config()))
    assert result["ok_to_publish"] and result["attempts"] == 1
    assert page.uploaded == ["/tmp/cover.jpg"]


def test_dialog_failure_fallback_closes():
    page = FakePage(texts={"编辑封面", "封面上传失败", "取消"})

    def on_click(key):
        if key == "取消":
            page.texts.clear()

    page.on_click = on_click
    result = asyncio.run(handle_cover_dialog(page, None, _config(retries=0)))
    assert result["action"] == "close_default" and result["ok_to_publish"]


def test_dialog_failure_abort_policy():
    page = FakePage(texts={"编辑封面", "封面上传失败"})
    result = asyncio.run(
        handle_cover_dialog(page, None, _config(policy="abort", retries=0))
    )
    assert result["action"] == "abort" and not result["ok_to_publish"]


def test_dialog_uploading_timeout_bounded():
    page = FakePage(texts={"编辑封面", "取消"}, selectors={"[class*='modalOverlay']:has-text('编辑封面')"})

    def on_click(key):
        if key == "取消":
            page.texts.clear()
            page.selectors.clear()

    page.on_click = on_click
    result = asyncio.run(
        handle_cover_dialog(page, None, _config(timeout_ms=50, retries=0))
    )
    assert result["state"] == "timeout" and result["action"] == "close_default"


# --- merged visibility + cover prepare --------------------------------------


def test_image_text_uses_default_cover_and_video_accepts_explicit_cover(tmp_path, monkeypatch):
    from douyin_mcp.config import CONFIG
    from douyin_mcp.safety import SafetyError
    from douyin_mcp.tools import publish

    (tmp_path / "a.png").write_bytes(_png(1080, 1440))
    (tmp_path / "cover.png").write_bytes(_png(1080, 1440))
    (tmp_path / "test.mp4").touch()
    monkeypatch.setattr(CONFIG, "media_dir", tmp_path)

    image = asyncio.run(publish.prepare_publish_image_text("标题", ["a.png"]))
    assert image["preview"]["cover"] is None
    result = asyncio.run(publish.prepare_publish_video("标题", "test.mp4", cover="cover.png"))
    assert result["preview"]["visibility"] == "private"
    assert result["preview"]["cover"].endswith("cover.png")
    assert result["cover_check"]["ok"] is True
    assert result["confirm_token"]

    with pytest.raises(SafetyError, match="图文使用平台默认封面"):
        asyncio.run(
            publish.prepare_publish_image_text(
                "标题", ["a.png"], cover="cover.png"
            )
        )


def test_maybe_open_cover_editor_full_flow():
    """编辑封面 -> 上传封面 -> file -> 确定裁剪 -> 确定封面设置 -> form."""
    page = FakePage(texts={"编辑封面"})

    def on_click(key):
        if key == "编辑封面":
            page.texts = {"上传封面"}
            page.selectors.add("div[class*='cover-upload'] input[type='file']")
        elif key == "确定裁剪":
            page.texts = {"确定封面设置"}
        elif key == "确定封面设置":
            page.texts = {"编辑封面"}

    def on_upload():
        page.texts = {"确定裁剪"}

    page.on_click = on_click
    page.on_upload = on_upload
    assert asyncio.run(maybe_open_cover_editor(page, "cover.jpg")) is True
    assert page.uploaded == ["cover.jpg"]


def test_video_cover_returns_to_form_after_optional_horizontal_prompt(monkeypatch):
    from douyin_mcp.tools import cover

    async def immediate(action, *args, **kwargs):
        return await action(*args, **kwargs)

    monkeypatch.setattr(cover, "browser_action", immediate)
    page = FakePage(texts={"编辑封面", "暂存离开"})

    def on_click(key):
        if key == "编辑封面":
            page.texts = {"设置竖封面", "上传封面", "暂存离开"}
            page.selectors.add("div[class*='cover-upload'] input[type='file']")
        elif key == "确定裁剪":
            page.texts = {"设置竖封面", "完成", "暂存离开"}
        elif key == "完成":
            page.texts = {"设置竖封面", "设置横封面获更多流量", "暂不设置", "暂存离开"}
        elif key == "暂不设置":
            page.texts = {"编辑封面", "暂存离开"}

    page.on_click = on_click
    page.on_upload = lambda: page.texts.add("确定裁剪")
    assert asyncio.run(maybe_open_cover_editor(page, "cover.jpg", video=True)) is True
    assert page.uploaded == ["cover.jpg"]
    assert page.clicked[-3:] == ["确定裁剪", "完成", "暂不设置"]
