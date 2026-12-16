"""Status mapping tests, using probe evidence from 2026-12-16 (8 works)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from douyin_mcp.tools.work_status import find_work_matches, map_work_status

PRIVATE = {"status": {"in_reviewing": False, "is_delete": False,
                      "is_private": True, "is_prohibited": False,
                      "private_status": 1, "reviewed": False,
                      "self_see": True}, "status_value": 141}
PUBLIC = {"status": {"in_reviewing": False, "is_delete": False,
                     "is_private": False, "is_prohibited": False,
                     "private_status": 0, "reviewed": False,
                     "self_see": False}, "status_value": 102}


def test_private_work():
    assert map_work_status(PRIVATE) == {
        "publish_status": "published",
        "audit_status": "approved",
        "visibility": "private",
    }


def test_public_work():
    assert map_work_status(PUBLIC) == {
        "publish_status": "published",
        "audit_status": "approved",
        "visibility": "public",
    }


def test_under_review_and_rejected():
    item = {"status": {**PUBLIC["status"], "in_reviewing": True}}
    assert map_work_status(item)["audit_status"] == "pending"
    item = {"status": {**PUBLIC["status"], "is_prohibited": True}}
    assert map_work_status(item)["audit_status"] == "rejected"


def test_unknown_visibility_not_guessed():
    item = {"status": {**PUBLIC["status"], "private_status": 2}}
    assert map_work_status(item)["visibility"] == "unknown"


def test_find_matches_by_title():
    payload = {"aweme_list": [
        {"desc": "赤虾科技介绍。客户每天都在问问题", **PRIVATE},
        {"desc": "别的作品", **PUBLIC},
    ]}
    matches = find_work_matches(payload, "赤虾科技介绍")
    assert len(matches) == 1
    assert map_work_status(matches[0])["visibility"] == "private"
