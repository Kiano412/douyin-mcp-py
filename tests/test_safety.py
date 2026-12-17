import pytest

from douyin_mcp.safety import ConfirmStore, SafetyError, resolve_media_file


@pytest.fixture()
def media_dir(tmp_path):
    (tmp_path / "ok.jpg").write_bytes(b"x")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "nested.mp4").write_bytes(b"x")
    outside = tmp_path.parent / "outside.jpg"
    outside.write_bytes(b"x")
    return tmp_path


def test_resolve_inside(media_dir):
    assert resolve_media_file(media_dir, "ok.jpg").name == "ok.jpg"
    assert resolve_media_file(media_dir, "sub/nested.mp4").name == "nested.mp4"
    assert resolve_media_file(media_dir, str(media_dir / "ok.jpg")).name == "ok.jpg"


def test_traversal_rejected(media_dir):
    with pytest.raises(SafetyError):
        resolve_media_file(media_dir, "../outside.jpg")
    with pytest.raises(SafetyError):
        resolve_media_file(media_dir, "sub/../../outside.jpg")
    with pytest.raises(SafetyError):
        resolve_media_file(media_dir, "/etc/passwd")


def test_symlink_escape_rejected(media_dir):
    link = media_dir / "link.jpg"
    try:
        link.symlink_to(media_dir.parent / "outside.jpg")
    except OSError:
        pytest.skip("no symlink permission (Windows without developer mode)")
    with pytest.raises(SafetyError):
        resolve_media_file(media_dir, "link.jpg")


def test_missing_file_rejected(media_dir):
    with pytest.raises(SafetyError):
        resolve_media_file(media_dir, "nope.jpg")


def test_confirm_token_roundtrip():
    store = ConfirmStore()
    token = store.prepare("video", {"title": "t"})
    assert store.consume(token, "video") == {"title": "t"}
    # single use
    with pytest.raises(SafetyError):
        store.consume(token, "video")


def test_confirm_token_kind_mismatch():
    store = ConfirmStore()
    token = store.prepare("video", {"title": "t"})
    with pytest.raises(SafetyError):
        store.consume(token, "image_text")


def test_confirm_token_expired():
    store = ConfirmStore(ttl=-1)
    token = store.prepare("video", {"title": "t"})
    with pytest.raises(SafetyError):
        store.consume(token, "video")


def test_confirm_token_unknown():
    store = ConfirmStore()
    with pytest.raises(SafetyError):
        store.consume("not-a-token", "video")
